"""Archive store: day listings on demand, one download at a time, disk cache."""
from datetime import date, datetime, timedelta
import importlib.util
import os
from pathlib import Path
import sys
import threading
import types
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor'
# Load archive_store with its relative import, without running the HA package __init__.
PACKAGE = 'viewdoor_archive_pkg'
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package
spec = importlib.util.spec_from_file_location(f'{PACKAGE}.archive_store', ROOT / 'archive_store.py')
s = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = s
spec.loader.exec_module(s)
a = sys.modules[f'{PACKAGE}.archive']

TODAY = date(2026, 12, 10)
NAME_A = '00_2026-12-10-15-29-33_2026-12-10-15-29-33_00_00_27197440_415_01_223_0019'
NAME_B = '00_2026-12-10-15-28-41_2026-12-10-15-28-41_00_00_27131904_414_01_223_0020'
NAME_OLD = '00_2026-11-11-09-00-00_2026-11-11-09-00-00_00_00_27000000_400_01_223_0018'
JPEG = b'\xff\xd8 fake jpeg \xff\xd9'


def row(name, time):
    return (f'<data><filetype>picture</filetype><occurtype>unknown</occurtype><channel>1</channel>'
            f'<starttime>{time}</starttime><endtime>{time}</endtime><filename>{name}</filename>'
            f'<address><idx>0000000000</idx></address></data>')


def envelope(content, error='0'):
    return ET.fromstring(f'<envelope><body><error>{error}</error><content>{content}</content></body></envelope>')


class FakeBackend:
    host = '192.0.2.10'
    auth_code = 'a' * 64

    def __init__(self, days=None):
        self.days = days or {}
        self.commands = []
        self.keys = 0
        self.fail_cgi = False

    def cgi_request(self, command, content):
        self.commands.append(command)
        if self.fail_cgi:
            raise OSError('unreachable')
        if command == 'get.record.session':
            self._day = content.findtext('record/starttime')[:10]
            self._sent = False
            return envelope('<record><id>1</id></record>')
        rows = '' if self._sent else ''.join(row(n, t) for n, t in self.days.get(self._day, []))
        self._sent = True
        return envelope(f'<record><datalist>{rows}</datalist><page>0</page></record>')

    def request_stream_key(self):
        self.keys += 1
        return f'{self.keys:032d}'.encode()


class FakeDownload:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, record, *, key, auth_code, connect, timeout):
        self.calls.append((record.file_name, key, timeout))
        outcome = self.outcomes.pop(0) if self.outcomes else JPEG
        if isinstance(outcome, bytes):
            return a.DownloadResult(jpeg=outcome)
        return a.DownloadResult(reason=outcome, transport_error=outcome == 'timed out')


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(tmp_path, days=None, download=None):
    backend = FakeBackend(days or {'2026-12-10': [(NAME_B, '2026-12-10t15:28:41z'),
                                                   (NAME_A, '2026-12-10t15:29:33z')]})
    clock = Clock()
    store = s.ArchiveStore(backend, tmp_path / 'archive', download=download or FakeDownload(),
                           monotonic=clock, connect=lambda: None)
    return store, backend, clock


def test_day_listing_is_newest_first_and_cached_by_age(tmp_path):
    store, backend, clock = make(tmp_path, days={
        '2026-12-10': [(NAME_B, '2026-12-10t15:28:41z'), (NAME_A, '2026-12-10t15:29:33z')],
        '2026-11-11': [(NAME_OLD, '2026-11-11t09:00:00z')]})
    assert [r.file_name for r in store.list_day(TODAY, TODAY)] == [NAME_A, NAME_B]
    assert backend.commands == ['get.record.session', 'get.record.message', 'get.record.message']
    store.list_day(TODAY, TODAY)
    assert len(backend.commands) == 3  # Within 15 s: cached.
    clock.now += s.LISTING_TTL_TODAY
    store.list_day(TODAY, TODAY)
    assert len(backend.commands) == 6  # Today refreshes.
    old = date(2026, 11, 11)
    assert [r.file_name for r in store.list_day(old, TODAY)] == [NAME_OLD]
    clock.now += 60
    store.list_day(old, TODAY)
    assert len(backend.commands) == 9  # Past days stay cached for minutes.


def test_latest_reads_one_page_and_refreshes_the_day_only_for_a_new_picture(tmp_path):
    backend = FakeBackend({'2026-12-10': [(NAME_B, '2026-12-10t15:28:41z')]})
    store = s.ArchiveStore(backend, tmp_path, monotonic=lambda: 0.0)
    store.list_day(TODAY, TODAY)
    backend.commands.clear()
    assert [r.file_name for r in store.latest(TODAY)] == [NAME_B]
    assert backend.commands == ['get.record.session', 'get.record.message']
    store.list_day(TODAY, TODAY)
    assert len(backend.commands) == 2  # Still cached.
    backend.days['2026-12-10'].insert(0, (NAME_A, '2026-12-10t15:29:33z'))
    assert [r.file_name for r in store.latest(TODAY)] == [NAME_A, NAME_B]
    assert [r.file_name for r in store.list_day(TODAY, TODAY)] == [NAME_A, NAME_B]
    backend.fail_cgi = True
    with pytest.raises(OSError):
        store.latest(TODAY)


def test_listing_failure_is_reported_without_details(tmp_path):
    store, backend, _ = make(tmp_path)
    backend.fail_cgi = True
    with pytest.raises(s.ArchiveUnavailable, match='OSError'):
        store.list_day(TODAY, TODAY)


def test_listing_ignores_unusable_records(tmp_path):
    store, _, _ = make(tmp_path, days={'2026-12-10': [
        ('../../etc/passwd', '2026-12-10t15:00:00z'), (NAME_A, 'not a time'), (NAME_B, '2026-12-10t15:28:41z')]})
    assert [r.file_name for r in store.list_day(TODAY, TODAY)] == [NAME_B]


def test_picture_is_downloaded_once_then_served_from_disk(tmp_path):
    download = FakeDownload()
    store, backend, _ = make(tmp_path, download=download)
    assert store.picture(NAME_A, TODAY) == JPEG  # Day listed on demand to find the record.
    assert (tmp_path / 'archive' / f'{NAME_A}.jpg').read_bytes() == JPEG
    assert store.picture(NAME_A, TODAY) == JPEG
    assert store.cached_picture(NAME_A) == JPEG
    assert len(download.calls) == 1 and download.calls[0][2] == s.DOWNLOAD_TIMEOUT
    assert backend.keys == 1
    assert not list((tmp_path / 'archive').glob('*.tmp'))


def test_stream_key_is_reused_and_refreshed_once_after_a_failure(tmp_path):
    download = FakeDownload(JPEG, 'timed out', JPEG)
    store, backend, clock = make(tmp_path, download=download)
    store.picture(NAME_A, TODAY)
    store.picture(NAME_B, TODAY)  # Cached key fails, fresh key succeeds.
    assert backend.keys == 2
    assert [call[1] for call in download.calls] == [b'0' * 31 + b'1', b'0' * 31 + b'1', b'0' * 31 + b'2']


def test_failures_back_off_so_queued_thumbnails_fail_fast(tmp_path):
    download = FakeDownload('timed out')
    store, backend, clock = make(tmp_path, download=download)
    with pytest.raises(s.ArchiveUnavailable, match='timed out'):
        store.picture(NAME_A, TODAY)
    assert len(download.calls) == 1  # The key was fresh: no pointless retry.
    with pytest.raises(s.ArchiveUnavailable, match='recent'):
        store.picture(NAME_B, TODAY)
    assert len(download.calls) == 1
    clock.now += s.FAILURE_BACKOFF
    assert store.picture(NAME_B, TODAY) == JPEG


def test_a_refused_picture_does_not_block_the_others(tmp_path):
    incomplete = 'transfer ended without a complete JPEG'
    download = FakeDownload(incomplete, incomplete)
    store, backend, _ = make(tmp_path, download=download)
    with pytest.raises(s.ArchiveUnavailable, match='complete JPEG'):
        store.picture(NAME_A, TODAY)
    assert len(download.calls) == 1  # Fresh key: not retried.
    assert store.picture(NAME_B, TODAY) == JPEG  # No back-off after a per-picture failure.


@pytest.mark.parametrize('name', ['../secret', 'IMG_0001.jpg', NAME_A + '/x', ''])
def test_invalid_names_are_rejected_before_any_request(tmp_path, name):
    store, backend, _ = make(tmp_path)
    with pytest.raises(s.ArchiveNotFound):
        store.picture(name, TODAY)
    assert backend.commands == []


def test_picture_missing_from_the_archive_is_not_found(tmp_path):
    store, _, _ = make(tmp_path)
    with pytest.raises(s.ArchiveNotFound):
        store.picture(NAME_OLD, TODAY)


def test_one_monitor_operation_at_a_time(tmp_path):
    active, peak = [0], [0]
    gate = threading.Lock()

    def slow_download(record, **kwargs):
        with gate:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        threading.Event().wait(0.02)
        with gate:
            active[0] -= 1
        return a.DownloadResult(jpeg=JPEG)

    store, _, _ = make(tmp_path, download=slow_download)
    threads = [threading.Thread(target=store.picture, args=(name, TODAY)) for name in (NAME_A, NAME_B) * 3]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak[0] == 1


def test_prune_removes_old_pictures_and_temporary_files(tmp_path):
    store, _, _ = make(tmp_path)
    folder = tmp_path / 'archive'
    folder.mkdir()
    old, new, tmp = folder / f'{NAME_OLD}.jpg', folder / f'{NAME_A}.jpg', folder / f'{NAME_B}.jpg.tmp'
    for path in (old, new, tmp):
        path.write_bytes(JPEG)
    now = datetime(2026, 12, 10, 12, 0)
    stamp = (now - s.CACHE_MAX_AGE - timedelta(days=1)).timestamp()
    os.utime(old, (stamp, stamp))
    assert store.prune(now) == 2
    assert [p.name for p in folder.iterdir()] == [new.name]
    assert s.ArchiveStore(FakeBackend(), tmp_path / 'missing').prune() == 0


def test_file_name_helpers():
    assert a.is_valid_file_name(NAME_A)
    assert not a.is_valid_file_name('../' + NAME_A)
    assert a.file_name_day(NAME_A) == TODAY
    assert a.file_name_day('nope') is None
