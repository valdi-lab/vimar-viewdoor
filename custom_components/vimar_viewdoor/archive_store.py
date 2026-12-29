"""Picture archive with on-demand listing, one download at a time and a disk cache.

Home Assistant independent. Every method blocks: run it in an executor.

The monitor searches one calendar day per request (a multi-day search returns
only the first day), and each CGI request costs it a full TLS handshake, so
days are listed only when opened. A picture is downloaded once over the stream
port (about 0.1 s) and then served from the disk cache.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
import os
from pathlib import Path
import socket
import threading
import time
from typing import Callable

from . import archive

_LOGGER = logging.getLogger(__name__)

ARCHIVE_DAYS = 31  # The user's monitor still held a picture from a month earlier.
LISTING_TTL_TODAY = 15.0
LISTING_TTL_PAST = 600.0
KEY_TTL = 3600.0
DOWNLOAD_TIMEOUT = 5.0  # The real transfer took 0.07 s.
FAILURE_BACKOFF = 20.0  # After a network failure, fail queued thumbnails fast instead of timing out each.
CACHE_MAX_AGE = timedelta(days=90)


class ArchiveUnavailable(Exception):
    """The monitor did not list or send pictures right now."""


class ArchiveNotFound(Exception):
    """The picture is not (or no longer) in the monitor's archive."""


class ArchiveStore:
    """Thread-safe; the lock keeps at most one archive operation on the monitor."""

    def __init__(self, backend, cache_dir: Path, *, connect: Callable | None = None,
                 download: Callable | None = None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._backend = backend
        self.cache_dir = cache_dir
        self._connect = connect or (lambda: socket.create_connection(
            (backend.host, archive.ARCHIVE_PORT), timeout=DOWNLOAD_TIMEOUT))
        self._download = download or archive.download_picture
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._days: dict[date, tuple[float, list[archive.ArchiveRecord]]] = {}
        self._records: dict[str, archive.ArchiveRecord] = {}
        self._key: tuple[float, bytes] | None = None
        self._failed_until = 0.0

    # --- Listing --------------------------------------------------------------

    def list_day(self, day: date, today: date) -> list[archive.ArchiveRecord]:
        """Pictures of one device-local day, newest first."""
        with self._lock:
            return self._list_day(day, today)

    def _list_day(self, day: date, today: date) -> list[archive.ArchiveRecord]:
        ttl = LISTING_TTL_TODAY if day >= today else LISTING_TTL_PAST
        now = self._monotonic()
        cached = self._days.get(day)
        if cached is not None and now - cached[0] < ttl:
            return cached[1]
        try:
            listing = archive.list_records(self._backend.cgi_request, day, day, max_pages=10)
        except Exception as exc:  # noqa: BLE001 - UI boundary; credentials never in messages
            _LOGGER.warning("Archive listing for %s failed: %s", day, type(exc).__name__)
            raise ArchiveUnavailable(type(exc).__name__) from exc
        records = self._usable(listing)
        self._days[day] = (now, records)
        return records

    def latest(self, day: date) -> list[archive.ArchiveRecord]:
        """Most recent pictures of a day (first page only), always from the monitor.

        Two requests instead of three or more; errors reach the caller as they are.
        """
        with self._lock:
            listing = archive.list_records(self._backend.cgi_request, day, day,
                                           first_page_only=True)
            records = self._usable(listing)
            cached = self._days.get(day)
            if cached is not None and not {r.file_name for r in records} <= {
                    r.file_name for r in cached[1]}:
                del self._days[day]  # The Media panel must show the new picture.
            return records

    def _usable(self, listing: archive.ArchiveListing) -> list[archive.ArchiveRecord]:
        unique = {r.file_name: r for r in listing.records
                  if r.file_type == "picture" and r.start is not None
                  and archive.is_valid_file_name(r.file_name)}
        self._records.update(unique)
        return sorted(unique.values(), key=lambda r: r.start, reverse=True)

    # --- Pictures -------------------------------------------------------------

    def _path(self, file_name: str) -> Path:
        return self.cache_dir / f"{file_name}.jpg"

    def cached_picture(self, file_name: str) -> bytes | None:
        """Disk-cache hit without waiting for the monitor, or None."""
        if not archive.is_valid_file_name(file_name):
            raise ArchiveNotFound(file_name)
        try:
            return self._path(file_name).read_bytes()
        except FileNotFoundError:
            return None

    def picture(self, file_name: str, today: date) -> bytes:
        data = self.cached_picture(file_name)
        if data is not None:
            return data
        with self._lock:
            data = self.cached_picture(file_name)  # Fetched while waiting for the lock?
            if data is not None:
                return data
            if self._monotonic() < self._failed_until:
                raise ArchiveUnavailable("recent download failure")
            record = self._records.get(file_name)
            if record is None:
                day = archive.file_name_day(file_name)
                if day is None:
                    raise ArchiveNotFound(file_name)
                self._list_day(day, today)
                record = self._records.get(file_name)
                if record is None:
                    raise ArchiveNotFound(file_name)
            jpeg = self._fetch(record)
            self._save(file_name, jpeg)
            return jpeg

    def _stream_key(self, refresh: bool) -> tuple[bytes, bool]:
        """Return (key, fresh). The key is reused for an hour to spare TLS handshakes."""
        now = self._monotonic()
        if not refresh and self._key is not None and now - self._key[0] < KEY_TTL:
            return self._key[1], False
        key = self._backend.request_stream_key()
        self._key = (now, key)
        return key, True

    def _fetch(self, record: archive.ArchiveRecord) -> bytes:
        reasons = []
        network_failure = False
        for refresh in (False, True):
            try:
                key, fresh = self._stream_key(refresh)
            except Exception as exc:  # noqa: BLE001 - UI boundary
                reasons.append(f"stream key: {type(exc).__name__}")
                network_failure = True
                break
            result = self._download(record, key=key, auth_code=self._backend.auth_code,
                                    connect=self._connect, timeout=DOWNLOAD_TIMEOUT)
            if result.jpeg:
                return result.jpeg
            reasons.append(result.reason or "no picture")
            network_failure = result.transport_error
            if fresh:
                break  # A new key would not change the outcome.
        if network_failure:
            # The monitor is unreachable: spare the queued thumbnails a timeout each.
            # A picture the monitor refuses only fails itself.
            self._failed_until = self._monotonic() + FAILURE_BACKOFF
        _LOGGER.warning("Archive picture %s not downloaded: %s", record.start_time, "; ".join(reasons))
        raise ArchiveUnavailable("; ".join(reasons))

    def _save(self, file_name: str, jpeg: bytes) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._path(file_name)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(jpeg)
        os.replace(temporary, path)

    # --- Housekeeping -----------------------------------------------------------

    def prune(self, now: datetime | None = None) -> int:
        """Delete cached pictures older than CACHE_MAX_AGE and leftover temporary files."""
        if not self.cache_dir.is_dir():
            return 0
        limit = ((now or datetime.now()) - CACHE_MAX_AGE).timestamp()
        removed = 0
        for path in self.cache_dir.iterdir():
            if path.suffix == ".tmp" or (path.suffix == ".jpg" and path.stat().st_mtime < limit):
                path.unlink(missing_ok=True)
                removed += 1
        return removed
