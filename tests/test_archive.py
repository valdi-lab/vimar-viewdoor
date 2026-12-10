"""Archive: byte-identical packets to quii-helper, read-only listing, bounded download."""
import hashlib
import importlib.util
import json
from datetime import date, datetime
from pathlib import Path
import struct
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor'
spec = importlib.util.spec_from_file_location('viewdoor_archive_test', ROOT / 'archive.py')
a = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = a
spec.loader.exec_module(a)

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/quii_archive_packets.json').read_text())
KEY = FIXTURE['key'].encode()
AUTH = FIXTURE['auth_code']
TS = FIXTURE['timestamp']


def record(item):
    return a.ArchiveRecord(file_name=item['file_name'], file_type=item['file_type'],
                           start_time=item['start_time'], picture_index=item['picture_index'])


# --- Packets: identical to quii-helper@9e648724 --------------------------------

def test_fixed_packets_match_quii_helper():
    assert a.setup_packet().hex() == FIXTURE['setup']
    assert a.playback_mode_packet(KEY, TS).hex() == FIXTURE['playback_mode']
    assert a.keepalive_packet(KEY, TS).hex() == FIXTURE['keepalive']
    assert a.start_transfer_packet(KEY, TS).hex() == FIXTURE['start_transfer']


@pytest.mark.parametrize('case', FIXTURE['cases'], ids=lambda c: c['record']['file_name'][:24])
def test_record_packets_match_quii_helper(case):
    descriptor = a.record_descriptor(record(case['record']))
    assert descriptor.file_info.hex() == case['file_info']
    assert descriptor.start_stamp == case['start_stamp']
    assert a.open_packet(descriptor, AUTH, KEY, TS).hex() == case['open']
    assert a.seek_packet(descriptor, KEY, TS).hex() == case['seek']


@pytest.mark.parametrize('changes, message', [
    ({'file_name': 'IMG_0001.jpg'}, 'filename'),
    ({'picture_index': ''}, 'idx'),
    ({'picture_index': '99999999999'}, 'idx'),
    ({'file_name': FIXTURE['cases'][0]['record']['file_name'].replace('2026-12-10-15-29-33_', '2026-02-30-15-29-33_', 1)}, 'time'),
    ({'file_type': 'unknown'}, 'pictures or videos'),
])
def test_descriptor_rejects_bad_records(changes, message):
    item = dict(FIXTURE['cases'][0]['record'], **changes)
    with pytest.raises(a.ArchiveError, match=message):
        a.record_descriptor(record(item))


# --- Listing -----------------------------------------------------------------

def envelope(content='', error='0'):
    return ET.fromstring(f'<envelope><body><error>{error}</error><content>{content}</content></body></envelope>')


def data_row(name, time, idx='0000000000'):
    return (f'<data><filetype>picture</filetype><occurtype>unknown</occurtype><channel>1</channel>'
            f'<starttime>{time}</starttime><endtime>{time}</endtime><filename>{name}</filename>'
            f'<filesize>19</filesize><address><idx>{idx}</idx><idf>0</idf><idb>415</idb></address></data>')


def page(*rows, marker='0'):
    return envelope(f'<record><datalist>{"".join(rows)}</datalist><page>{marker}</page></record>')


SESSION = envelope('<record><id>1</id></record>')
ROW_A = data_row(FIXTURE['cases'][0]['record']['file_name'], '2026-12-10t15:29:33z')
ROW_B = data_row(FIXTURE['cases'][1]['record']['file_name'], '2026-12-10t15:28:41z')


class FakeCgi:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def __call__(self, command, content):
        self.sent.append((command, ET.tostring(content, encoding='unicode')))
        return self.replies.pop(0)


def test_search_content_covers_whole_days():
    content = a.build_search_content(date(2026, 11, 11), date(2026, 12, 10))
    assert content.tag == 'content'
    rec = content.find('record')
    assert [child.tag for child in rec] == ['filetype', 'occurtype', 'channel', 'starttime', 'endtime', 'stream']
    assert rec.findtext('starttime') == '2026-11-11t00:00:00z'
    assert rec.findtext('endtime') == '2026-12-10t23:59:59z'
    assert rec.findtext('filetype') == 'picture'
    with pytest.raises(ValueError):
        a.build_search_content(date(2026, 12, 10), date(2026, 12, 9))


def test_listing_reads_until_empty_page_with_real_fields():
    cgi = FakeCgi(SESSION, page(ROW_A, ROW_B), page())
    listing = a.list_records(cgi, date(2026, 12, 10), date(2026, 12, 10))
    assert listing.complete and listing.pages == 2 and listing.rows_per_page == [2, 0]
    assert listing.page_markers == ['0', '0']
    first = listing.records[0]
    assert first.file_name.startswith('00_2026-12-10-15-29-33')
    assert first.picture_index == '0000000000'  # Read from address/idx.
    assert first.start == datetime(2026, 12, 10, 15, 29, 33)
    assert [command for command, _ in cgi.sent] == ['get.record.session', 'get.record.message', 'get.record.message']
    assert '<id>1</id>' in cgi.sent[1][1]


def test_listing_first_page_only_and_repeated_page_guard():
    cgi = FakeCgi(SESSION, page(ROW_A))
    listing = a.list_records(cgi, date(2026, 12, 10), date(2026, 12, 10), first_page_only=True)
    assert listing.complete and len(cgi.sent) == 2 and len(listing.records) == 1
    cgi = FakeCgi(SESSION, page(ROW_A), page(ROW_A))
    listing = a.list_records(cgi, date(2026, 12, 10), date(2026, 12, 10))
    assert listing.complete and len(listing.records) == 1


def test_listing_page_cap_is_reported_incomplete():
    cgi = FakeCgi(SESSION, page(ROW_A), page(ROW_B))
    listing = a.list_records(cgi, date(2026, 12, 10), date(2026, 12, 10), max_pages=2)
    assert not listing.complete and len(listing.records) == 2


@pytest.mark.parametrize('replies', [
    (envelope('<record><result>9</result></record>', error='-1'),),
    (envelope('<record></record>'),),
    (SESSION, envelope('', error='-2')),
])
def test_listing_errors_raise(replies):
    with pytest.raises(a.ArchiveError):
        a.list_records(FakeCgi(*replies), date(2026, 12, 10), date(2026, 12, 10))


def test_device_time_has_no_timezone_conversion():
    assert a.parse_device_time('2026-12-10t15:29:33z') == datetime(2026, 12, 10, 15, 29, 33)
    assert a.parse_device_time('2026-12-10 14:42:48') == datetime(2026, 12, 10, 14, 42, 48)
    assert a.parse_device_time('2026-02-30t10:00:00z') is None
    assert a.parse_device_time('') is None


# --- Receiving ---------------------------------------------------------------

def monitor_command(kind, status=0, key=KEY):
    header = bytearray(32)
    header[0] = kind
    struct.pack_into('<H', header, 9, 32)
    header[11] = status
    return a._aes(key, bytes(header)) + a._aes(key, hashlib.sha256(bytes(header)).digest())


def monitor_media(payload, key=KEY, kind=0xA0):
    header = bytearray(32)
    header[0] = kind
    struct.pack_into('<I', header, 11, len(payload))
    return a._aes(key, bytes(header)) + payload


def cpacket(data, frame_tag=0xE4, codec=3):
    head = bytearray(20)
    head[0:4] = b'\x00\x00\x01' + bytes([frame_tag])
    struct.pack_into('<I', head, 4, len(data))
    head[0x0E] = codec
    return bytes(head) + data


# Tiny structural JPEG: APP0 holding a fake FF D9, scan with stuffing and a restart marker.
JPEG = (b'\xff\xd8' + b'\xff\xe0\x00\x06AB\xff\xd9' + b'\xff\xdb\x00\x04\x00\x01'
        + b'\xff\xda\x00\x04\x01\x02' + b'\x12\xff\x00\x34\xff\xd0\x56' + b'\xff\xd9')


def test_decoding_matches_quii_helper_codec():
    codec = pytest.importorskip('quii_helper.protocols.tcp.codec.message_codec')
    for packet in (monitor_command(2, status=3), monitor_media(cpacket(JPEG))):
        ours = a.decode_header(packet[:32], KEY)
        theirs = codec.decode_tcp_header(packet[:32], crypto_mode=2, key=KEY)
        assert (ours.packet_type, ours.is_media, ours.read_size) == (
            theirs.header.packet_type, theirs.is_media, theirs.read_size)
        assert ours.raw == bytes(theirs.header.raw)
        body = packet[32:32 + ours.read_size]
        assert a.decode_payload(ours, body, KEY) == codec.decode_tcp_payload(theirs, body, crypto_mode=2, key=KEY)


def test_command_checksum_is_enforced():
    packet = bytearray(monitor_command(2))
    packet[-1] ^= 1
    header = a.decode_header(bytes(packet[:32]), KEY)
    with pytest.raises(a.ArchiveError, match='checksum'):
        a.decode_payload(header, bytes(packet[32:]), KEY)


def test_jpeg_completeness_is_structural():
    assert a.jpeg_complete(JPEG)
    assert not a.jpeg_complete(JPEG[:-1])
    assert not a.jpeg_complete(JPEG[:12])  # FF D9 inside APP0 is not the end.
    assert not a.jpeg_complete(b'\xff\xd8\xff\xd9')  # No scan.
    assert not a.jpeg_complete(b'not a jpeg')


def test_picture_assembler_handles_split_packets_and_skips_other_frames():
    stream = cpacket(b'\x00' * 8, frame_tag=0xE3, codec=0) + cpacket(JPEG[:10]) + cpacket(JPEG[10:])
    assembler = a.PictureAssembler()
    for i in range(0, len(stream), 7):
        assembler.feed(stream[i:i + 7])
    assert bytes(assembler.jpeg) == JPEG and assembler.complete()
    assert assembler.unexpected == [(3, 0, 8)]
    with pytest.raises(a.ArchiveError):
        a.PictureAssembler().feed(b'\xff' * 32)


# --- Download against a fake monitor -------------------------------------------

SETUP_OK = bytes([0xA9] + [0] * 9 + [2, 1] + [0] * 20)


class FakeSocket:
    def __init__(self, inbound=b'', chunk=7, stall=False, stall_when_empty=False):
        self.inbound = bytearray(inbound)
        self.chunk = chunk
        self.stall = stall
        self.stall_when_empty = stall_when_empty
        self.sent = bytearray()
        self.closed = False

    def sendall(self, data):
        self.sent += data

    def settimeout(self, value):
        pass

    def recv(self, size):
        if self.stall or (self.stall_when_empty and not self.inbound):
            raise TimeoutError
        data = bytes(self.inbound[:min(size, self.chunk)])
        del self.inbound[:len(data)]
        return data

    def close(self):
        self.closed = True


def sent_types(sent):
    """Decrypt the client's packets: setup in clear, then sealed headers."""
    assert sent[:32] == a.setup_packet()
    types, offset = [], 32
    while offset < len(sent):
        header = a._aes(KEY, bytes(sent[offset:offset + 32]), decrypt=True)
        types.append(header[0])
        offset += 32 + struct.unpack_from('<H', header, 9)[0]
    return types


PICTURE = record(FIXTURE['cases'][0]['record'])


def run(sock, **kwargs):
    ticks = iter(range(10_000))
    return a.download_picture(PICTURE, key=KEY, auth_code=AUTH, connect=lambda: sock,
                              wall_clock=lambda: TS, monotonic=lambda: next(ticks) * 0.01, **kwargs)


def test_default_flow_opens_then_seeks_and_returns_the_jpeg():
    media = cpacket(JPEG[:10]) + cpacket(JPEG[10:])
    sock = FakeSocket(SETUP_OK + monitor_command(2) + monitor_media(media[:15]) + monitor_media(media[15:]))
    result = run(sock)
    assert result.jpeg == JPEG and result.reason == ''
    assert sent_types(sock.sent) == [0x02, 0x05, 0x15]
    assert sock.closed
    assert AUTH.encode() not in bytes(sock.sent)  # Credentials only travel encrypted.
    assert not any(AUTH in event or FIXTURE['key'] in event for event in result.events)
    assert any('first media bytes 000001e4' in event for event in result.events)


def test_media_right_after_open_counts_as_accepted():
    """IDS9457AW, 2026-12-10: one 0xa1 media packet 0.05 s after Open, no command reply."""
    media = cpacket(JPEG)
    sock = FakeSocket(SETUP_OK + monitor_media(media, kind=0xA1), stall_when_empty=True)
    result = run(sock)
    assert result.jpeg == JPEG and result.open_reply
    assert sent_types(sock.sent) == [0x02]  # No Seek/Playback once media flows.
    assert any('Open treated as accepted' in event for event in result.events)


def test_upfront_flow_sends_everything_before_reading():
    sock = FakeSocket(SETUP_OK + monitor_media(cpacket(JPEG)))
    result = run(sock, upfront=True)
    assert result.jpeg == JPEG
    assert sent_types(sock.sent) == [0x02, 0x05, 0x15, 0x07]


def test_transfer_end_without_complete_jpeg_keeps_partial_bytes():
    media = cpacket(JPEG[:10])
    sock = FakeSocket(SETUP_OK + monitor_command(2) + monitor_media(media) + monitor_command(8))
    result = run(sock)
    assert result.jpeg is None and 'without a complete JPEG' in result.reason
    assert result.partial == JPEG[:10] and result.raw_media == media
    assert result.open_reply and result.media_packets == 1 and result.media_bytes == len(media)
    assert result.events[-1].endswith('media received: 1 packets, %d bytes' % len(media))


def test_unexpected_media_is_kept_raw():
    junk = b'\x47' * 40  # Not a CPacket stream (e.g. MPEG-TS sync bytes).
    sock = FakeSocket(SETUP_OK + monitor_command(2) + monitor_media(junk))
    result = run(sock)
    assert result.jpeg is None and 'CPacket' in result.reason
    assert result.raw_media == junk


def test_keepalives_are_sent_while_waiting():
    sock = FakeSocket(SETUP_OK + monitor_command(2), chunk=64, stall_when_empty=True)
    ticks = iter(range(100_000))
    result = a.download_picture(PICTURE, key=KEY, auth_code=AUTH, connect=lambda: sock, timeout=12.0,
                                wall_clock=lambda: TS, monotonic=lambda: next(ticks) * 0.01)
    assert result.reason == 'timed out' and result.open_reply
    types = sent_types(sock.sent)
    assert types[:3] == [0x02, 0x05, 0x15] and types[3:] and set(types[3:]) == {0x00}


def test_silent_open_is_distinguishable_from_a_rejection():
    result = run(FakeSocket(SETUP_OK, stall_when_empty=True), timeout=2.0)
    assert result.reason == 'timed out' and not result.open_reply
    result = run(FakeSocket(SETUP_OK + monitor_command(2, status=5)))
    assert result.open_reply


@pytest.mark.parametrize('inbound, reason', [
    (bytes([0xA9] + [0] * 8 + [1] + [2, 1] + [0] * 20), 'setup rejected'),
    (bytes([0xA9] + [0] * 9 + [1, 1] + [0] * 20), 'encryption'),
    (SETUP_OK + monitor_command(2, status=5), 'Open rejected with status 5'),
    (SETUP_OK + monitor_command(2) + monitor_command(5, status=1), 'command 0x05 rejected'),
    (SETUP_OK, 'closed the archive connection'),
])
def test_failures_are_single_attempt_with_a_reason(inbound, reason):
    sock = FakeSocket(inbound)
    result = run(sock)
    assert result.jpeg is None and reason in result.reason
    assert not result.transport_error  # The monitor answered: a problem with this picture.
    assert sock.closed


def test_silent_monitor_times_out():
    result = run(FakeSocket(stall=True), timeout=2.0)
    assert result.jpeg is None and result.reason == 'timed out' and result.transport_error


def test_connection_failure_is_reported():
    def refuse():
        raise ConnectionRefusedError
    result = a.download_picture(PICTURE, key=KEY, auth_code=AUTH, connect=refuse)
    assert result.reason == 'connection failed (ConnectionRefusedError)' and result.transport_error
