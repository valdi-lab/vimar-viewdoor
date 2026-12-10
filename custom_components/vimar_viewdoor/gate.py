"""Door/gate release for View Door monitors; Home Assistant independent.

Ported from antnic/ha-vimar-view-door (MIT, see THIRD_PARTY_NOTICES.md), whose
sequence was physically verified on an IDS9457AW. The monitor only energises a
relay while a stream session is open, so one press:

1. reads the stream AES key over the pinned HTTPS CGI (get.device.streamkey);
2. opens TCP 34567 and sends the encrypted 0xaa FastPlay handshake;
3. after a reply, sends the transparent unlock packet (0xfe, command 4);
4. sends the CGI set.device.opendoor while that session is still open.

Every press is a single attempt. Nothing is retried, because after step 3 the
relay may already have fired; acknowledgement is not proof of movement.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import socket
import struct
import threading
import time
from typing import Callable

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_LOGGER = logging.getLogger(__name__)

GATE_PORT = 34567
USERNAME = "adminapp2"
LOCK_PEDESTRIAN = 1
LOCK_DRIVEWAY = 2
DOOR_CHANNEL = 1
SOCKET_TIMEOUT = 5.0
SETTLE_SECONDS = 0.3
COOLDOWN_SECONDS = 5.0
_IV = b"0" * 16  # ASCII zeros, as in the vendor app.


class GateError(Exception):
    """Base class; messages never contain credentials."""


class GateNotSentError(GateError):
    """No unlock packet left this host: safe to press again."""


class GateOutcomeUnknownError(GateError):
    """The unlock packet may have been delivered; the gate may have moved."""


class GateBusyError(GateError):
    """Another press is still in progress."""


class GateCooldownError(GateError):
    """Pressed again too soon after the previous attempt."""


def _encrypt(key: bytes, plaintext: bytes) -> bytes:
    """AES-256-CBC with zero padding to 16 bytes and the vendor's fixed IV."""
    padded = plaintext + b"\x00" * ((16 - len(plaintext) % 16) % 16)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(_IV)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _seal(header: bytearray, body: bytes, key: bytes) -> bytes:
    """Fill the length fields, then append SHA-256(header + body) and encrypt."""
    raw_len = len(body)
    enc_len = raw_len + 32 + (16 - ((raw_len + 32) % 16)) % 16
    struct.pack_into("<H", header, 9, enc_len)
    struct.pack_into("<H", header, 11, raw_len)
    digest = hashlib.sha256(bytes(header) + body).digest()
    return bytes(header) + _encrypt(key, body + digest)


def build_handshake_packet(auth_code: str, key: bytes, channel: int, timestamp: int) -> bytes:
    """0xaa FastPlay handshake carrying "adminapp2&&<auth code>"."""
    body = f"{USERNAME}&&{auth_code}\x00\x00\x00".encode("ascii")
    header = bytearray(32)
    header[0] = 0xAA
    struct.pack_into("<Q", header, 1, timestamp)
    struct.pack_into("<H", header, 13, channel)
    header[15] = 0x01
    header[16] = 0x01
    return _seal(header, body, key)


def build_unlock_packet(auth_code: str, key: bytes, lock_number: int, channel: int,
                        timestamp: int) -> bytes:
    """Transparent 0xfe packet, command 4 (VIDEO_CHANNEL_ORDER_UNLOCK)."""
    body = bytes([lock_number & 0xFF, 0x00, channel & 0xFF, 0x01]) + b"\x00" * 12
    body += auth_code.encode("ascii")
    header = bytearray(32)
    header[0] = 0xFE
    struct.pack_into("<Q", header, 1, timestamp)
    header[13] = 0x04
    return _seal(header, body, key)


def send_unlock(*, connect: Callable[[], socket.socket], open_door_cgi: Callable[[], str],
                auth_code: str, key: bytes, lock_number: int, channel: int, timestamp: int,
                sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Run one unlock sequence. Returns the CGI error code, or None if it failed.

    Raises GateNotSentError before the unlock packet is sent and
    GateOutcomeUnknownError if sending it fails part-way.
    """
    handshake = build_handshake_packet(auth_code, key, channel, timestamp)
    unlock = build_unlock_packet(auth_code, key, lock_number, channel, timestamp)
    try:
        sock = connect()
    except OSError as exc:
        raise GateNotSentError("Could not open the stream port") from exc
    with sock:
        try:
            sock.sendall(handshake)
            reply = sock.recv(1024)
        except OSError as exc:
            raise GateNotSentError("Stream handshake failed") from exc
        if len(reply) < 32:
            raise GateNotSentError(
                f"The monitor rejected the stream handshake (reply of {len(reply)} bytes)")
        try:
            sock.sendall(unlock)
        except OSError as exc:
            raise GateOutcomeUnknownError("Unlock packet interrupted") from exc
        try:
            cgi_result = open_door_cgi()
        except Exception as exc:  # noqa: BLE001 - the relay command is already sent
            _LOGGER.debug("set.device.opendoor failed: %s", type(exc).__name__)
            cgi_result = None
        sleep(SETTLE_SECONDS)
    return cgi_result


class GateOpener:
    """Bind the unlock sequence to a configured monitor (see ViewDoorBackend)."""

    def __init__(self, backend, *, connect=socket.create_connection, clock=time.time,
                 sleep=time.sleep):
        self._backend = backend
        self._connect = connect
        self._clock = clock
        self._sleep = sleep

    def open(self, lock_number: int) -> None:
        if isinstance(lock_number, bool) or lock_number not in (LOCK_PEDESTRIAN, LOCK_DRIVEWAY):
            raise GateNotSentError("Unsupported lock number")
        relay_active = self._backend.relay_active
        try:
            try:
                key = self._backend.request_stream_key()
            except Exception as exc:  # noqa: BLE001 - nothing was sent to a relay
                raise GateNotSentError("Stream key unavailable") from exc
            cgi_result = send_unlock(
                connect=lambda: self._connect((self._backend.host, GATE_PORT), SOCKET_TIMEOUT),
                open_door_cgi=lambda: self._backend.request_open_door(DOOR_CHANNEL, lock_number),
                auth_code=self._backend.auth_code,
                key=key,
                lock_number=lock_number,
                channel=DOOR_CHANNEL,
                timestamp=int(self._clock()),
                sleep=self._sleep,
            )
        except GateError as exc:
            cause = type(exc.__cause__).__name__ if exc.__cause__ else "-"
            _LOGGER.warning("Lock %s: %s (%s; cause: %s; camera relay active: %s)",
                            lock_number, exc, type(exc).__name__, cause, relay_active)
            raise
        _LOGGER.info("Unlock sent for lock %s (camera relay active: %s, CGI result: %s)",
                     lock_number, relay_active, cgi_result)


@dataclass
class GateController:
    """Serialise presses of both outputs and suppress accidental doubles."""

    opener: GateOpener
    cooldown: float = COOLDOWN_SECONDS
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._last_attempt: float | None = None

    def press(self, lock_number: int) -> None:
        if not self._lock.acquire(blocking=False):
            raise GateBusyError("Another opening is in progress")
        try:
            now = self.clock()
            if self._last_attempt is not None and now - self._last_attempt < self.cooldown:
                raise GateCooldownError("Pressed again too soon")
            # Recorded before sending: failed or unknown attempts also count.
            self._last_attempt = now
            self.opener.open(lock_number)
        finally:
            self._lock.release()
