"""Local-only View Door transport; Home Assistant independent for testing."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import http.client
import ipaddress
from pathlib import Path
import ssl
import threading
import time
import xml.etree.ElementTree as ET

from quii_helper import Camera
from quii_helper.camera.connection.session import CameraConnector
from quii_helper.protocols.tcp.live.session import LanTcpSession

# Close an unused relay this long after the last stream request. The monitor
# serves one live view at a time, so a short value frees it for the app sooner.
RELAY_IDLE_SECONDS = 30
# Treat a running relay as dead when no H.264 access unit arrives for this long,
# e.g. after the monitor hands its single live view to the View Door app.
RELAY_STALL_SECONDS = 30
# With one video at a time, a camera just requested live keeps it this long
# even before its viewer connects to the relay.
LIVE_CLAIM_SECONDS = 10


def _monotonic() -> float:
    return time.monotonic()


class AuthenticationError(Exception):
    """The monitor rejected the device password."""


class CertificateChangedError(Exception):
    """The monitor no longer presents its configured certificate."""


class OtherCameraInUseError(Exception):
    """The other camera is being watched and the monitor serves one video."""


@dataclass(frozen=True)
class DeviceInfo:
    identifier: str
    model: str
    firmware: str
    fingerprint: str
    stream_key: str = field(repr=False)


class ViewDoorConnector(CameraConnector):
    """quii-helper's connector, plus the experimental call observer.

    Since quii-helper 0.9.0 the live-open packet carries the channel and the
    zero-based stream in the same fields as View Door Android V2.2.11
    (CQUIIStreamLive), so no packet override is needed any more.
    """
    call_observer = None

    def create_lan_session(self, *, channel: int | None = None) -> LanTcpSession:
        session = super().create_lan_session(channel=channel)
        if self.call_observer is not None:
            from .calls import observe_session
            observe_session(session, self.call_observer)
        return session


class ViewDoorBackend:
    """Pinned TLS metadata and an on-demand loopback RTSP bridge."""
    def __init__(self, host: str, password: str, *, fingerprint: str = "",
                 channel: int = 1, stream: int = 2, data_dir: Path | None = None):
        self.host = str(ipaddress.ip_address(host))
        if not password or not password.isdigit():
            raise ValueError("Enter the numeric View Door device password")
        if not 1 <= channel <= 255 or stream not in (1, 2):
            raise ValueError("Invalid camera channel or stream")
        self._password = password
        self.fingerprint = fingerprint.lower().replace(":", "")
        self.channel, self.stream = channel, stream
        self.data_dir = data_dir or Path(".")
        self.info: DeviceInfo | None = None
        self._stream = None
        self._last_request = 0.0
        self._progress = (0, 0.0)  # (access units seen, monotonic time of last change)
        self._lock = threading.RLock()
        self.call_observer = None
        # Async callback set by the camera entity and awaited after every relay
        # check, so Home Assistant drops a stream bound to a closed relay URL.
        self.on_relay_check = None
        # ArchiveStore set by async_setup_entry; None if the archive is disabled.
        self.archive = None
        # GateController shared by the gate buttons and locks, set by async_setup_entry.
        self.gate_controller = None
        # Backend of the second camera (own channel and relay), set by
        # async_setup_entry. Archive and gates stay on this one.
        self.second = None
        # The other camera and the lock shared with it, set by share_video().
        self.peer: ViewDoorBackend | None = None
        self._video_lock = None
        self._shut_down = False

    def share_video(self, other: ViewDoorBackend) -> None:
        """Let only one of the two cameras hold a relay at a time."""
        self.peer, other.peer = other, self
        self._video_lock = other._video_lock = threading.Lock()

    @property
    def cameras(self) -> list[ViewDoorBackend]:
        """This backend and, if configured, the second camera's one."""
        return [self] if self.second is None else [self, self.second]

    @property
    def auth_code(self) -> str:
        """Encoded device password (QvEncrypt.EncodeDevicePassword: SHA-256 hex)."""
        return hashlib.sha256(self._password.encode()).hexdigest()

    def cgi_request(self, command: str, content: ET.Element | None = None) -> ET.Element:
        """POST one /tdkcgi command and return the parsed envelope.

        Pins the certificate before sending credentials and rejects password
        errors. Other device error codes are left to the caller.
        """
        # The device uses a private vendor CA. Subsequent connections are
        # authenticated by the exact fingerprint saved during user setup.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection(self.host, 443, timeout=5, context=context)
        try:
            conn.connect()
            fingerprint = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
            if self.fingerprint and fingerprint != self.fingerprint:
                raise CertificateChangedError("The device certificate changed")
            self.fingerprint = fingerprint
            envelope = ET.Element("envelope")
            body = ET.SubElement(envelope, "body")
            ET.SubElement(body, "command").text = command
            body.append(content if content is not None else ET.Element("content"))
            header = ET.SubElement(envelope, "header")
            for tag, value in {
                "security": "username", "username": "adminapp2",
                "password": self.auth_code,
                "passwordencode": "1",
            }.items():
                ET.SubElement(header, tag).text = value
            conn.request("POST", "/tdkcgi", body=ET.tostring(envelope),
                         headers={"Content-Type": "application/xml"})
            response = conn.getresponse()
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("Device response too large")
            if response.status in (401, 403):
                raise AuthenticationError("Device password rejected")
            if response.status != 200:
                raise OSError("Device returned an HTTP error")
            root = ET.fromstring(raw)
            if root.findtext("./body/error", "missing") in ("401", "-3", "-4", "-45"):
                raise AuthenticationError("Device password rejected")
            return root
        finally:
            conn.close()

    def read_status(self) -> ET.Element:
        """Read metadata only. Pin the certificate before sending credentials."""
        root = self.cgi_request("get.device.status")
        if root.findtext("./body/error", "missing") != "0":
            raise OSError("Device rejected the status request")
        return root

    def request_stream_key(self) -> bytes:
        """Fetch the AES key for a stream session (command used by View Door)."""
        content = ET.Element("content", {"class": "com.quvii.qvweb.device.bean.requset.Content"})
        root = self.cgi_request("get.device.streamkey", content)
        if root.findtext("./body/error", "missing") != "0":
            raise OSError("Device rejected the stream key request")
        key = (root.findtext(".//key") or "").strip().encode("ascii")
        if len(key) != 32:
            raise ValueError("The monitor did not supply a 32-byte stream key")
        return key

    def request_open_door(self, channel: int, lock_number: int) -> str:
        """Send set.device.opendoor and return the device error code (not retried)."""
        content = ET.Element(
            "content", {"class": "com.quvii.qvweb.device.bean.requset.DeviceUnlockContent"})
        ET.SubElement(content, "door").text = str(channel)
        ET.SubElement(content, "locknumber").text = str(lock_number)
        ET.SubElement(content, "password").text = self.auth_code
        root = self.cgi_request("set.device.opendoor", content)
        return root.findtext("./body/error", "missing")

    @property
    def relay_active(self) -> bool:
        """Whether a camera relay currently holds a live session (diagnostics)."""
        return any(item._stream is not None for item in self.cameras)

    def initialize(self) -> DeviceInfo:
        with self._lock:
            root = self.read_status()
            prefix = "./body/content/"
            identifier = root.findtext(prefix + "info/mac", "").replace(":", "").lower()
            key = root.findtext(prefix + "key", "")
            if not identifier or len(key.encode()) != 32:
                raise ValueError("This monitor did not supply the expected metadata/key")
            self.info = DeviceInfo(
                identifier=identifier,
                model=root.findtext(prefix + "info/model", "Vimar View Door"),
                firmware=root.findtext(prefix + "info/version", ""),
                fingerprint=self.fingerprint, stream_key=key,
            )
            return self.info

    def create_camera(self) -> Camera:
        if self.info is None:
            self.initialize()
        camera = Camera(
            connection_mode="lan", device_host=self.host,
            auth_code=self._password, stream_key=self.info.stream_key,
            channel=self.channel, stream=self.stream, data_dir=self.data_dir,
        )
        camera.connector = ViewDoorConnector(camera.config)
        camera.connector.call_observer = self.call_observer
        return camera

    def _relay_unusable(self) -> bool:
        """Whether the relay's producer ended, failed or stopped delivering video.

        The producer does not reconnect: when the monitor drops the session it
        either exits (closing its RTSP server) or keeps waiting for packets.
        """
        stream = self._stream
        if stream is None:
            return False
        try:
            stream.wait(timeout=0)  # Re-raises a producer error.
        except Exception:
            return True
        thread = getattr(stream, "_thread", None)  # Private: dependency pinned to 0.9.0.
        if thread is None or not thread.is_alive():
            return True
        count = stream.stats["h264"]["access_units"]
        now = _monotonic()
        last_count, last_change = self._progress
        if count != last_count:
            self._progress = (count, now)
            return False
        return now - last_change > RELAY_STALL_SECONDS

    def live_url(self) -> str | None:
        """URL of the running relay, or None once an unusable relay is closed."""
        with self._lock:
            if self._relay_unusable():
                self.close()
            return self._stream.url if self._stream is not None else None

    def stream_url(self) -> str:
        """Start only on request; never expose the unauthenticated bridge on LAN."""
        if self.peer is None:
            return self._start_relay()
        # Lock order: shared video lock, then one backend lock at a time.
        with self._video_lock:
            self.peer._yield_video()
            return self._start_relay()

    def _yield_video(self) -> None:
        """Close this relay for the other camera, unless somebody is watching."""
        with self._lock:
            if self._stream is None:
                return
            watched = (self._stream.server.client_count > 0
                       or _monotonic() - self._last_request < LIVE_CLAIM_SECONDS)
            if watched and not self._relay_unusable():
                raise OtherCameraInUseError("The other camera is in use")
            self.close()

    def _start_relay(self) -> str:
        with self._lock:
            if self._shut_down:
                raise OSError("The integration is unloaded")
            self._last_request = _monotonic()
            if self._relay_unusable():
                self.close()
            if self._stream is None:
                self.initialize()  # Refresh the key and recheck the pinned certificate.
                self._stream = self.create_camera().serve_rtsp(host="127.0.0.1", port=0)
                self._progress = (0, _monotonic())
            return self._stream.url

    def close_if_idle(self) -> bool:
        """Close an unused or unusable relay; return whether one was closed."""
        with self._lock:
            if self._stream is None:
                return False
            idle = (self._stream.server.client_count == 0
                    and _monotonic() - self._last_request > RELAY_IDLE_SECONDS)
            if idle or self._relay_unusable():
                self.close()
                return True
            return False

    def shutdown(self) -> None:
        """Close the relay for good: a late request must not start an orphan."""
        with self._lock:
            self._shut_down = True
            self.close()

    def close(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
