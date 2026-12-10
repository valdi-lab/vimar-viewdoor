"""Read-only access to the monitor's picture archive; Home Assistant independent.

Listing uses the pinned HTTPS CGI (get.record.session + get.record.message).
Pictures are downloaded over the stream port in "file" mode, a protocol ported
from xaer981/quii-helper (MIT, commit 9e648724, see THIRD_PARTY_NOTICES.md):
protocols/tcp/archive/packets.py and download.py, JPEG part of
media/archive/frames.py. quii-helper verified it on Tantos (video) and on an
Intelbras IDS94B1W (JPEG); on Vimar monitors it is unverified.

Nothing here changes device settings, deletes records or opens a live view.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import hashlib
import hmac
import re
import socket
import struct
import time
from typing import Callable
import xml.etree.ElementTree as ET

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

ARCHIVE_PORT = 34567
USERNAME = "adminapp2"
MAX_PICTURE_BYTES = 4 * 1024 * 1024
MAX_EVENTS = 300
KEEPALIVE_SECONDS = 5.0
_IV = b"0" * 16  # ASCII zeros, as in the vendor app.
_MEDIA_TYPES = {0xA0, 0xA1, 0xA2, 0xA3}
_COMMAND_TYPES = {0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 12, 13, 14, 15, 17, 0xAA, 0xFE}
_PLAY_REPLY_TYPES = {1, 12, 13, 17, 0xAA}
_MAX_MEDIA_PAYLOAD = 5 * 1024 * 1024
_CPACKET_HEADER_LEN = 0x14

_DATE = r"([0-9]{1,4})-([0-9]{1,2})-([0-9]{1,2})-([0-9]{1,2})-([0-9]{1,2})-([0-9]{1,2})"
_FILENAME = re.compile(
    r"([0-9]{1,5})_" + _DATE + "_" + _DATE + r"_(-?[0-9]{1,10})" * 7
    + r"(?:\.[a-z0-9]{1,8})?",
    re.IGNORECASE,
)
_DEVICE_TIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[tT ]([0-9]{2}):([0-9]{2}):([0-9]{2})[zZ]?")


class ArchiveError(Exception):
    """Archive listing or download failed; messages never contain credentials."""


# --- Listing (CGI) -----------------------------------------------------------

@dataclass(frozen=True)
class ArchiveRecord:
    """One archive entry as listed by the monitor. Times are device-local."""

    file_name: str
    file_type: str
    start_time: str
    end_time: str = ""
    occur_type: str = ""
    channel: int = 1
    picture_index: str = ""

    @property
    def start(self) -> datetime | None:
        return parse_device_time(self.start_time)


@dataclass
class ArchiveListing:
    records: list[ArchiveRecord] = field(default_factory=list)
    session_id: str = ""
    pages: int = 0
    rows_per_page: list[int] = field(default_factory=list)
    # Native record/page value of each page. The vendor app reportedly stops
    # when it is 0; not relied on until observed on a multi-page archive.
    page_markers: list[str] = field(default_factory=list)
    complete: bool = False


def is_valid_file_name(name: str) -> bool:
    """Native 20-field archive name: digits, dashes and underscores only (safe in URLs/paths)."""
    return isinstance(name, str) and len(name) <= 512 and _FILENAME.fullmatch(name) is not None


def file_name_day(name: str) -> date | None:
    """Device-local start date encoded in a native archive file name."""
    match = _FILENAME.fullmatch(name) if is_valid_file_name(name) else None
    if match is None:
        return None
    try:
        return date(*(int(part) for part in match.groups()[1:4]))
    except ValueError:
        return None


def parse_device_time(value: str) -> datetime | None:
    """Parse "2026-12-10t15:29:33z" or "2026-12-10 15:29:33" without any timezone."""
    match = _DEVICE_TIME.fullmatch((value or "").strip())
    if match is None:
        return None
    try:
        return datetime(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def build_search_content(first_day: date, last_day: date, file_type: str = "picture",
                         channel: int = 1) -> ET.Element:
    """Search whole calendar days: some firmware ignores the time of day."""
    if file_type not in ("picture", "video", "all"):
        raise ValueError("file_type must be picture, video or all")
    if last_day < first_day:
        raise ValueError("last_day precedes first_day")
    content = ET.Element("content")
    record = ET.SubElement(content, "record")
    for tag, value in (
        ("filetype", file_type), ("occurtype", "all"), ("channel", str(channel)),
        ("starttime", f"{first_day.isoformat()}t00:00:00z"),
        ("endtime", f"{last_day.isoformat()}t23:59:59z"), ("stream", "all"),
    ):
        ET.SubElement(record, tag).text = value
    return content


def build_session_page_content(session_id: str) -> ET.Element:
    content = ET.Element("content")
    ET.SubElement(ET.SubElement(content, "record"), "id").text = session_id
    return content


def _text(node: ET.Element, path: str) -> str:
    return (node.findtext(path) or "").strip()


def parse_records(root: ET.Element) -> list[ArchiveRecord]:
    records = []
    for data in root.findall("./body/content/record/datalist/data"):
        channel = _text(data, "channel")
        records.append(ArchiveRecord(
            file_name=_text(data, "filename"),
            file_type=_text(data, "filetype"),
            start_time=_text(data, "starttime"),
            end_time=_text(data, "endtime"),
            occur_type=_text(data, "occurtype"),
            channel=int(channel) if channel.isdigit() else 1,
            picture_index=_text(data, "idx") or _text(data, "address/idx"),
        ))
    return records


def list_records(cgi: Callable[[str, ET.Element], ET.Element], first_day: date,
                 last_day: date, *, file_type: str = "picture", max_pages: int = 32,
                 first_page_only: bool = False) -> ArchiveListing:
    """Open a fresh search and read its pages (newest first) until an empty one.

    Every CGI request costs the monitor a full TLS handshake (about 0.8 s):
    callers should list on demand, not in a tight loop.
    """
    root = cgi("get.record.session", build_search_content(first_day, last_day, file_type))
    error = root.findtext("./body/error", "missing")
    session_id = _text(root, "./body/content/record/id")
    if error != "0" or not session_id:
        raise ArchiveError(f"The monitor did not open the archive search (error {error})")
    listing = ArchiveListing(session_id=session_id)
    previous: list[str] | None = None
    for _ in range(max_pages):
        root = cgi("get.record.message", build_session_page_content(session_id))
        error = root.findtext("./body/error", "missing")
        if error != "0":
            raise ArchiveError(f"The monitor rejected an archive page (error {error})")
        listing.pages += 1
        rows = parse_records(root)
        listing.rows_per_page.append(len(rows))
        listing.page_markers.append(_text(root, "./body/content/record/page"))
        names = [row.file_name for row in rows]
        if not rows or names == previous:
            listing.complete = True
            break
        previous = names
        listing.records.extend(rows)
        if first_page_only:
            listing.complete = True
            break
    return listing


# --- File-mode packets (ported from quii-helper packets.py) -------------------

@dataclass(frozen=True)
class RecordDescriptor:
    """Native file selector built from the filename and idx; no credentials."""

    file_info: bytes
    start_stamp: int


def _packed_time(values: list[int]) -> int:
    try:
        year, month, day, hour, minute, second = values
        datetime(year, month, day, hour, minute, second)
        if not 2000 <= year <= 2063:
            raise ValueError
    except ValueError:
        raise ArchiveError("Archive record has an invalid device-local time") from None
    return (((year - 2000) << 26) | (month << 22) | (day << 17) | (hour << 12)
            | (minute << 6) | second)


def record_descriptor(record: ArchiveRecord) -> RecordDescriptor:
    """Filename fields are authoritative; CGI filesize is not a byte count."""
    if record.file_type not in ("picture", "video"):
        raise ArchiveError("Only archived pictures or videos can be downloaded")
    name = record.file_name.replace("\n", "")
    match = _FILENAME.fullmatch(name) if len(name) <= 512 else None
    if match is None:
        raise ArchiveError("Unsupported archive filename")
    fields = [int(value) for value in match.groups()]
    if fields[0] > 65535 or any(not -0x80000000 <= v <= 0xFFFFFFFF for v in fields[13:]):
        raise ArchiveError("Archive filename field out of range")
    picture = record.file_type == "picture"
    index = record.picture_index
    if picture and (not re.fullmatch(r"[0-9]{1,10}", index or "") or int(index) > 0xFFFFFFFF):
        raise ArchiveError("Archive picture requires a valid idx")
    stamp = _packed_time(fields[1:7])
    seek_stamp = stamp
    if record.start_time:
        start = _DEVICE_TIME.fullmatch(record.start_time)
        if start is None:
            raise ArchiveError("Unsupported archive start time")
        seek_stamp = _packed_time([int(value) for value in start.groups()])
    info = bytearray(19)
    struct.pack_into("<HI", info, 0, fields[0], stamp)
    info[6] = fields[13] & 255
    struct.pack_into("<I", info, 7, fields[15] & 0xFFFFFFFF)
    info[11:15] = bytes((fields[17] & 255, fields[16] & 255, fields[14] & 255,
                         (fields[18] >> 5) & 1))
    if fields[17]:
        tail = int(index) if picture else 0
    else:
        tail = _packed_time(fields[7:13])
        if tail < stamp:
            raise ArchiveError("Archive end time precedes start time")
    struct.pack_into("<I", info, 15, tail)
    return RecordDescriptor(bytes(info), seek_stamp)


def _aes(key: bytes, data: bytes, *, decrypt: bool = False) -> bytes:
    cipher = Cipher(algorithms.AES(key[:32]), modes.CBC(_IV))
    context = cipher.decryptor() if decrypt else cipher.encryptor()
    return context.update(data) + context.finalize()


def setup_packet() -> bytes:
    """File-mode SendSetup, sent in clear: unlike live view, byte 9 is 1."""
    header = bytearray(32)
    header[0], header[9] = 0xA9, 1
    return bytes(header)


def _header(kind: int, timestamp: int) -> bytearray:
    header = bytearray(32)
    header[0] = kind
    struct.pack_into("<QH", header, 1, timestamp, 32)
    return header


def _seal(header: bytearray, key: bytes, body: bytes = b"") -> bytes:
    """Header and SHA-256 extension are encrypted separately (each from the IV)."""
    total = len(body) + 32
    size = (total + 15) // 16 * 16
    struct.pack_into("<H", header, 9, size)
    extension = (body + hashlib.sha256(bytes(header) + body).digest()).ljust(size, b"\0")
    return _aes(key, bytes(header)) + _aes(key, extension)


def open_packet(descriptor: RecordDescriptor, auth_code: str, key: bytes,
                timestamp: int) -> bytes:
    """Filename Open (0x02) authenticated as adminapp2 with the auth code."""
    body = f"{USERNAME}&&{auth_code}".encode("ascii") + b"\0\0"
    header = _header(2, timestamp)
    struct.pack_into("<H", header, 11, len(body))
    header[13:32] = descriptor.file_info
    return _seal(header, key, body)


def seek_packet(descriptor: RecordDescriptor, key: bytes, timestamp: int) -> bytes:
    header = _header(5, timestamp)
    struct.pack_into("<I", header, 11, descriptor.start_stamp)
    return _seal(header, key)


def playback_mode_packet(key: bytes, timestamp: int) -> bytes:
    """Normal playback mode/speed (1/1)."""
    header = _header(0x15, timestamp)
    header[29:31] = b"\x01\x01"
    return _seal(header, key)


def keepalive_packet(key: bytes, timestamp: int) -> bytes:
    return _seal(_header(0, timestamp), key)


def start_transfer_packet(key: bytes, timestamp: int) -> bytes:
    """0x07, used by firmware that stays silent after a bare Open."""
    return _seal(_header(7, timestamp), key)


# --- Receiving ---------------------------------------------------------------

@dataclass(frozen=True)
class Header:
    raw: bytes
    packet_type: int
    command_size: int
    raw_size: int
    media_size: int

    @property
    def is_media(self) -> bool:
        return self.packet_type in _MEDIA_TYPES

    @property
    def read_size(self) -> int:
        return self.media_size if self.is_media else self.command_size

    @property
    def status(self) -> int:
        return self.raw[11]

    @property
    def media_offset(self) -> int:
        return self.raw[16] | (self.raw[17] << 8)


def decode_header(data: bytes, key: bytes) -> Header:
    raw = _aes(key, data, decrypt=True)
    return Header(raw=raw, packet_type=raw[0],
                  command_size=int.from_bytes(raw[9:11], "little"),
                  raw_size=int.from_bytes(raw[11:13], "little"),
                  media_size=int.from_bytes(raw[11:15], "little"))


def header_problem(header: Header) -> str | None:
    """Describe why a header cannot be read safely, or None if it can."""
    size = header.read_size
    if header.is_media:
        if (not 0 < size <= _MAX_MEDIA_PAYLOAD or header.raw[15] != 0
                or header.command_size % 16 or header.command_size > size
                or header.media_offset > size):
            return "invalid media header"
    elif not 32 <= size <= 4096 or size % 16:
        return "invalid command header"
    return None


def decode_payload(header: Header, data: bytes, key: bytes) -> bytes:
    """Command payloads are fully encrypted and end with a SHA-256 check;
    media payloads only encrypt their leading command part."""
    if not header.is_media:
        plain = _aes(key, data, decrypt=True)
        size = header.raw_size if header.packet_type == 0xFE else 0
        digest = hashlib.sha256(header.raw + plain[:size]).digest()
        if size + 32 > len(plain) or not hmac.compare_digest(plain[size:size + 32], digest):
            raise ArchiveError("Archive command checksum failed")
        return plain
    body = bytearray(data)
    command_part = min(header.command_size, len(data))
    if command_part:
        body[:command_part] = _aes(key, data[:command_part], decrypt=True)
    return bytes(body[min(header.media_offset, len(body)):])


# --- JPEG assembly (CPackets) --------------------------------------------------

class PictureAssembler:
    """Collect the JPEG carried in CPackets (frame type 4, codec 3)."""

    def __init__(self, max_bytes: int = MAX_PICTURE_BYTES) -> None:
        self.max_bytes = max_bytes
        self.jpeg = bytearray()
        self.unexpected: list[tuple[int, int, int]] = []  # (frame_type, codec, length)
        self._header = bytearray()
        self._pending = 0
        self._keep = False

    def feed(self, payload: bytes) -> None:
        offset = 0
        while offset < len(payload):
            if not self._pending:
                take = min(_CPACKET_HEADER_LEN - len(self._header), len(payload) - offset)
                self._header += payload[offset:offset + take]
                offset += take
                if len(self._header) < _CPACKET_HEADER_LEN:
                    return
                head = bytes(self._header)
                self._header.clear()
                if head[:3] != b"\x00\x00\x01" or not 0xE0 <= head[3] <= 0xEA:
                    raise ArchiveError("Archive media is not a CPacket stream")
                length = int.from_bytes(head[4:8], "little")
                frame_type, codec = (head[3] + 0x20) & 0xFF, head[0x0E]
                if length <= 0 or len(self.jpeg) + length > self.max_bytes:
                    raise ArchiveError("Archive picture is empty or too large")
                self._keep = frame_type == 4 and codec == 3
                if not self._keep:
                    self.unexpected.append((frame_type, codec, length))
                self._pending = length
            take = min(self._pending, len(payload) - offset)
            if self._keep:
                self.jpeg += payload[offset:offset + take]
            self._pending -= take
            offset += take

    def complete(self) -> bool:
        return jpeg_complete(bytes(self.jpeg))


def jpeg_complete(data: bytes) -> bool:
    """True once a structural EOI follows a scan (FF D9 inside APP data does not count)."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return False
    offset, scanned = 2, False
    while offset + 1 < len(data):
        if data[offset] != 0xFF:
            return False
        marker = data[offset + 1]
        if marker == 0xFF:
            offset += 1
            continue
        if marker == 0xD9:
            return scanned
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        if offset + 4 > len(data):
            return False
        length = int.from_bytes(data[offset + 2:offset + 4], "big")
        if length < 2:
            return False
        offset += 2 + length
        if marker == 0xDA:  # Entropy-coded data until a real marker.
            scanned = True
            while True:
                offset = data.find(b"\xff", offset)
                if offset < 0 or offset + 1 >= len(data):
                    return False
                following = data[offset + 1]
                if following == 0 or 0xD0 <= following <= 0xD7 or following == 0xFF:
                    offset += 1 if following == 0xFF else 2
                    continue
                break
    return False


# --- Download ------------------------------------------------------------------

@dataclass
class DownloadResult:
    jpeg: bytes | None = None
    reason: str = ""
    open_reply: bool = False  # Whether the monitor answered the Open at all.
    events: list[str] = field(default_factory=list)
    unexpected: list[tuple[int, int, int]] = field(default_factory=list)
    partial: bytes = b""  # JPEG bytes assembled so far, kept for diagnosis on failure.
    raw_media: bytes = b""  # First media payload bytes as received (capped).
    media_packets: int = 0
    media_bytes: int = 0
    # Network-level failure (connect, timeout, socket error), as opposed to the
    # monitor refusing or truncating this particular picture.
    transport_error: bool = False


class _Clock:
    def __init__(self, timeout: float, monotonic: Callable[[], float]) -> None:
        self.monotonic = monotonic
        self.start = monotonic()
        self.deadline = self.start + timeout

    def remaining(self) -> float:
        return self.deadline - self.monotonic()

    def elapsed(self) -> float:
        return self.monotonic() - self.start


def _recv_exact(sock: socket.socket, size: int, clock: _Clock,
                idle: Callable[[], None] | None = None) -> bytes:
    data = bytearray()
    while len(data) < size:
        remaining = clock.remaining()
        if remaining <= 0:
            raise TimeoutError("archive download timed out")
        sock.settimeout(min(1.0, remaining))
        try:
            chunk = sock.recv(size - len(data))
        except TimeoutError:
            if idle is not None:
                idle()
            continue
        if not chunk:
            raise ArchiveError("The monitor closed the archive connection")
        data += chunk
    return bytes(data)


def download_picture(record: ArchiveRecord, *, key: bytes, auth_code: str,
                     connect: Callable[[], socket.socket], upfront: bool = False,
                     timeout: float = 30.0, wall_clock: Callable[[], float] = time.time,
                     monotonic: Callable[[], float] = time.monotonic) -> DownloadResult:
    """Download one archived JPEG in file mode. Single attempt, no live view.

    upfront=False is quii-helper's "default" flow (Open, then Seek/Playback after
    the Open reply); media arriving before any reply counts as an accepted Open,
    as on the IDS9457AW. upfront=True sends Open/Seek/Playback/0x07 at once, as the
    "pipelined" firmware needs, but still authenticates as adminapp2.
    """
    descriptor = record_descriptor(record)
    result = DownloadResult()
    clock = _Clock(timeout, monotonic)
    picture = PictureAssembler()
    raw_media = bytearray()
    state = {"opened": upfront, "keepalive": monotonic()}

    def log(text: str) -> None:
        if len(result.events) < MAX_EVENTS:
            result.events.append(f"{clock.elapsed():6.2f}s {text}")

    def now() -> int:
        return int(wall_clock())

    try:
        sock = connect()
    except OSError as exc:
        result.reason = f"connection failed ({type(exc).__name__})"
        result.transport_error = True
        return result

    def keepalive() -> None:
        # Also while waiting: the native reader keeps the file session alive.
        if state["opened"] and monotonic() - state["keepalive"] >= KEEPALIVE_SECONDS:
            sock.sendall(keepalive_packet(key, now()))
            state["keepalive"] = monotonic()
            log("keepalive sent")

    def receive(size: int) -> bytes:
        return _recv_exact(sock, size, clock, keepalive)

    try:
        sock.sendall(setup_packet())
        reply = receive(32)
        log(f"setup reply 0x{reply[0]:02x} status {reply[9]} crypto {reply[10:12].hex()}")
        if reply[0] != 0xA9 or reply[9] != 0:
            result.reason = "file mode setup rejected"
            return result
        if reply[10:12] != b"\x02\x01":
            result.reason = "unsupported encryption mode"
            return result
        sock.sendall(open_packet(descriptor, auth_code, key, now()))
        if upfront:
            sock.sendall(seek_packet(descriptor, key, now()))
            sock.sendall(playback_mode_packet(key, now()))
            sock.sendall(start_transfer_packet(key, now()))
        while True:
            keepalive()
            header = decode_header(receive(32), key)
            problem = header_problem(header)
            if not header.is_media or problem or not result.media_packets:
                log((f"media 0x{header.packet_type:02x}" if header.is_media
                     else f"command 0x{header.packet_type:02x} status {header.status}")
                    + f" size {header.read_size}" + (f" ({problem})" if problem else ""))
            if problem:
                result.reason = problem
                return result
            payload = decode_payload(header, receive(header.read_size), key)
            if header.is_media:
                if not state["opened"]:
                    # The IDS9457AW streams the picture right after an accepted
                    # Open, without a command reply: media is the acceptance.
                    log("media before any Open reply: Open treated as accepted")
                    state["opened"] = True
                    result.open_reply = True
                if not result.media_packets:
                    log(f"first media bytes {payload[:24].hex()}")
                result.media_packets += 1
                result.media_bytes += len(payload)
                if len(raw_media) < MAX_PICTURE_BYTES:
                    raw_media += payload[:MAX_PICTURE_BYTES - len(raw_media)]
                picture.feed(payload)
                if picture.complete():
                    result.jpeg = bytes(picture.jpeg)
                    return result
                continue
            kind = header.packet_type
            if kind not in _COMMAND_TYPES:
                continue  # Logged above; unknown replies are not fatal.
            result.open_reply = True
            if not state["opened"]:
                if header.status:
                    result.reason = f"Open rejected with status {header.status}"
                    return result
                state["opened"] = True
                sock.sendall(seek_packet(descriptor, key, now()))
                sock.sendall(playback_mode_packet(key, now()))
            elif kind == 8:
                if picture.complete():
                    result.jpeg = bytes(picture.jpeg)
                else:
                    result.reason = "transfer ended without a complete JPEG"
                return result
            elif kind in {2, 3, 5} | _PLAY_REPLY_TYPES and header.status:
                result.reason = f"command 0x{kind:02x} rejected with status {header.status}"
                return result
    except TimeoutError:
        result.reason = "timed out"
        result.transport_error = True
        return result
    except (ArchiveError, OSError) as exc:
        result.reason = str(exc) if isinstance(exc, ArchiveError) else type(exc).__name__
        result.transport_error = not isinstance(exc, ArchiveError)
        return result
    finally:
        result.unexpected = list(picture.unexpected)
        if result.jpeg is None:
            result.partial = bytes(picture.jpeg)
            result.raw_media = bytes(raw_media)
        if result.media_packets:
            log(f"media received: {result.media_packets} packets, {result.media_bytes} bytes")
        try:
            sock.close()
        except OSError:
            pass
