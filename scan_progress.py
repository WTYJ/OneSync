"""Thread-safe progress and cooperative pause for a read-only directory scan."""

from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil
from threading import Condition, Event
from time import monotonic
from typing import Optional


# Approximate per-file overhead so thousands of tiny files count towards the estimate.
_FILE_WORK = 32 * 1024
_COMPARE_WORK = 4 * 1024


@dataclass(frozen=True)
class ScanProgress:
    phase: str
    done: int
    total: Optional[int]
    fraction: Optional[float]
    remaining_seconds: Optional[int]
    path: str
    pause_state: str


@dataclass(frozen=True)
class ScanMetrics:
    listing_seconds: float
    hashing_seconds: float
    comparing_seconds: float
    files: int
    bytes_read: int
    windows_direct: int
    windows_fallback: int


class ScanCancelled(Exception):
    """The scan was stopped without building a sync plan."""


class ScanControl:
    def __init__(self):
        self._condition = Condition()
        self._running = Event()
        self._running.set()
        self._cancelled = False
        self._workers = 0
        self._waiting = 0
        self._pause_started = None
        self._paused_time = 0.0
        self._listing_started = monotonic()
        self._work_started = None
        self._comparison_started = None
        self._finished = None
        self._phase = "listing"
        self._path = ""
        self._files = self._size = 0
        self._checked = self._read = self._skipped = 0
        self._paths = self._compared = 0
        self._windows_direct = self._windows_fallback = 0

    def pause(self):
        with self._condition:
            if self._running.is_set() and not self._cancelled:
                self._pause_started = monotonic()
                self._running.clear()

    def resume(self):
        with self._condition:
            if not self._running.is_set():
                self._paused_time += monotonic() - self._pause_started
                self._pause_started = None
                self._running.set()
                self._condition.notify_all()

    def cancel(self):
        with self._condition:
            self._cancelled = True
            self._running.set()
            self._condition.notify_all()

    def checkpoint(self):
        if not self._running.is_set():
            with self._condition:
                self._waiting += 1
                try:
                    self._condition.wait_for(self._running.is_set)
                finally:
                    self._waiting -= 1
        if self._cancelled:
            raise ScanCancelled()

    @contextmanager
    def worker(self):
        with self._condition:
            self._workers += 1
        try:
            self.checkpoint()
            yield
        finally:
            with self._condition:
                self._workers -= 1

    def location(self, path):
        with self._condition:
            self._path = path

    def found_file(self, size):
        with self._condition:
            self._files += 1
            self._size += size

    def start_hashing(self, paths):
        with self._condition:
            self._paths = paths
            self._phase = "hashing"
            self._work_started = self._active_time()

    def read_bytes(self, size):
        with self._condition:
            self._read += size

    def checked_file(self, skipped_bytes, windows_direct=None):
        with self._condition:
            self._skipped += skipped_bytes
            self._checked += 1
            self._windows_direct += windows_direct is True
            self._windows_fallback += windows_direct is False

    def start_comparing(self):
        with self._condition:
            self._phase = "comparing"
            self._path = ""
            self._comparison_started = self._active_time()

    def compared_path(self):
        with self._condition:
            self._compared += 1

    def _active_time(self):
        now = monotonic() if self._pause_started is None else self._pause_started
        return now - self._paused_time

    def finish(self):
        with self._condition:
            self._finished = self._active_time()

    def metrics(self):
        with self._condition:
            if self._finished is None:
                return None
            return ScanMetrics(
                self._work_started - self._listing_started,
                self._comparison_started - self._work_started,
                self._finished - self._comparison_started,
                self._files, self._read, self._windows_direct, self._windows_fallback,
            )

    def snapshot(self):
        with self._condition:
            pause_state = "running"
            if self._pause_started is not None:
                pause_state = "paused" if self._waiting == self._workers else "pausing"

            if self._phase == "listing":
                return ScanProgress(self._phase, self._files, None, None, None, self._path, pause_state)

            total_work = self._size + self._files * _FILE_WORK + self._paths * _COMPARE_WORK
            work = self._read + self._skipped + self._checked * _FILE_WORK + self._compared * _COMPARE_WORK
            elapsed = self._active_time() - self._work_started
            fraction = min(1.0, work / total_work) if total_work else 1.0
            remaining = None
            if work >= total_work:
                remaining = 0
            elif elapsed >= 0.6 and fraction >= 0.002:
                remaining = ceil((total_work - work) * elapsed / work)
            done, total = (self._checked, self._files) if self._phase == "hashing" else (self._compared, self._paths)
            return ScanProgress(self._phase, done, total, fraction, remaining, self._path, pause_state)
