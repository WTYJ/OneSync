"""Thread-safe progress and cooperative pause for a read-only directory scan."""

from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil
from threading import Condition, Event, Lock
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
            if self._pause_started is not None:
                self._paused_time += monotonic() - self._pause_started
                self._pause_started = None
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


@dataclass(frozen=True)
class SyncProgress:
    done_files: int
    total_files: int
    done_bytes: int
    total_bytes: int
    fraction: float
    bytes_per_second: Optional[float]
    remaining_seconds: Optional[int]
    path: str
    stopping: bool


class SyncStopped(Exception):
    """Raised when the user requests stopping sync at a safe staging boundary."""


class SyncControl:
    """Thread-safe byte progress tracker and safe cooperative stop controller for `apply_sync`."""

    def __init__(self, total_files: int = 0, total_bytes: int = 0):
        self._lock = Lock()
        self._started = monotonic()
        self._total_files = max(0, total_files)
        self._total_bytes = max(0, total_bytes)
        self._done_files = 0
        self._done_bytes = 0
        self._file_planned = 0
        self._file_done = 0
        self._path = ""
        self._stopping = False

    def configure(self, total_files: int, total_bytes: int) -> None:
        with self._lock:
            self._started = monotonic()
            self._total_files = max(0, total_files)
            self._total_bytes = max(0, total_bytes)
            self._done_files = 0
            self._done_bytes = 0
            self._file_planned = 0
            self._file_done = 0

    def stop(self) -> None:
        with self._lock:
            self._stopping = True

    @property
    def stop_requested(self) -> bool:
        with self._lock:
            return self._stopping

    def check_stop(self) -> None:
        if self.stop_requested:
            raise SyncStopped("已停止后续文件同步。")

    def start_file(self, path: str, planned_bytes: int = 0) -> None:
        with self._lock:
            self._path = path
            self._file_planned = max(0, planned_bytes)
            self._file_done = 0

    def advance_bytes(self, size: int, *, allow_stop: bool = False) -> None:
        if allow_stop and self.stop_requested:
            raise SyncStopped("已停止后续文件同步。")
        if size <= 0:
            return
        with self._lock:
            remaining_in_file = max(0, self._file_planned - self._file_done)
            counted = min(size, remaining_in_file) if self._file_planned else 0
            self._file_done += counted
            self._done_bytes += counted

    def discard_current_file(self) -> None:
        with self._lock:
            self._done_bytes = max(0, self._done_bytes - self._file_done)
            self._file_done = 0
            self._file_planned = 0

    def finish_file(self) -> None:
        with self._lock:
            if self._file_planned > self._file_done:
                self._done_bytes += self._file_planned - self._file_done
            self._file_done = self._file_planned
            self._done_files += 1

    def snapshot(self) -> SyncProgress:
        with self._lock:
            total_work = self._total_bytes + self._total_files * _FILE_WORK
            done_work = self._done_bytes + self._done_files * _FILE_WORK
            fraction = min(1.0, done_work / total_work) if total_work > 0 else 1.0
            elapsed = max(0.0, monotonic() - self._started)
            bps = (self._done_bytes / elapsed) if (elapsed >= 0.25 and self._done_bytes > 0) else None
            remaining = None
            if done_work >= total_work:
                remaining = 0
            elif elapsed >= 0.5 and fraction >= 0.002 and done_work > 0:
                remaining = ceil((total_work - done_work) * elapsed / done_work)
            return SyncProgress(
                done_files=self._done_files,
                total_files=self._total_files,
                done_bytes=self._done_bytes,
                total_bytes=self._total_bytes,
                fraction=fraction,
                bytes_per_second=bps,
                remaining_seconds=remaining,
                path=self._path,
                stopping=self._stopping,
            )
