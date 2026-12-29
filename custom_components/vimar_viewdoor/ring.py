"""Doorbell rings inferred from new pictures in the monitor's archive.

Home Assistant independent. The monitor saves a picture when someone rings, so
a picture that was not there at the previous check is a ring. poll() blocks:
run it in an executor.
"""
from __future__ import annotations

from datetime import date, timedelta
import time
from typing import Callable

MIN_MAX_GAP = 60.0


class RingWatcher:
    """Compares each listing with the previous one; not thread-safe."""

    def __init__(self, store, interval: float, *,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._store = store
        self._monotonic = monotonic
        # After a longer silence, new pictures are old rings: do not report them.
        self._max_gap = max(MIN_MAX_GAP, 3 * interval)
        self._day: date | None = None
        self._seen: set[str] = set()
        self._last_success: float | None = None

    def poll(self, today: date) -> list:
        """Pictures added since the previous check, newest first."""
        days = [today]
        if self._day is not None and self._day != today:
            days.append(today - timedelta(days=1))  # Rings just before midnight.
        records = [record for day in days for record in self._store.latest(day)]
        now = self._monotonic()
        baseline = self._last_success is None or now - self._last_success > self._max_gap
        new = [] if baseline else [r for r in records if r.file_name not in self._seen]
        names = {record.file_name for record in records}
        # Within a day keep every name: only the first page is read each time.
        self._seen = names | self._seen if self._day == today else names
        self._day = today
        self._last_success = now
        return new
