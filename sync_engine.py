"""Compare and copy ordinary files between two local directory trees."""

import ctypes
import errno
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import unicodedata
import uuid
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from functools import cache
from pathlib import Path
from typing import BinaryIO, Callable, Dict, Iterable, Mapping, Optional, Tuple

from app_runtime import format_size
from scan_progress import ScanControl, SyncControl, SyncStopped


_BLOCK_SIZE = 1024 * 1024
_TIME_TOLERANCE_NS = 2_000_000_000
_TEMP_PREFIX = ".__oneclicksync-"
_RESERVATION_PREFIX = _TEMP_PREFIX + "reservation-"
_TRANSFER_PREFIX = _TEMP_PREFIX + "transfer-"
_RECORD = "recovery.txt"
_MANIFEST = "清单.jsonl"
_INCOMING = "incoming"
_PREVIOUS = "previous"
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_RENAME_EXCLUSIVE = 0x00000004
_RENAME_NOFOLLOW_ANY = 0x00000010
_UNSUPPORTED = (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS)
_FILE_ATTRIBUTE_OFFLINE = 0x00001000
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
_CLOUD_UNHYDRATED_ATTRS = (
    _FILE_ATTRIBUTE_OFFLINE
    | _FILE_ATTRIBUTE_RECALL_ON_OPEN
    | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
_IO_REPARSE_TAG_DEDUP = 0x80000013
_APPLEDOUBLE_MAGICS = (b"\x00\x05\x16\x07\x00\x01\x00\x00", b"\x00\x05\x16\x07\x00\x02\x00\x00")
_PROVENANCE_ONLY_XATTRS = frozenset({"com.apple.provenance"})
_SYSTEM_NAMES = {
    ".ds_store", ".fseventsd", ".spotlight-v100", ".temporaryitems",
    ".trashes", "$recycle.bin", "desktop.ini", "system volume information",
    "thumbs.db",
}
_DEVICE_NAMES = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])\Z")

_Progress = Optional[Callable[[str], None]]
_Identity = Tuple[int, int]
_Signature = Tuple[int, int, int, int, int]
_Parts = Tuple[str, ...]


class Action(str, Enum):
    LEFT_TO_RIGHT = "left_to_right"
    RIGHT_TO_LEFT = "right_to_left"
    ALIGN_RIGHT = "align_right"
    ALIGN_LEFT = "align_left"
    SKIP = "skip"


class Outcome(str, Enum):
    COPIED = "copied"
    MOVED = "moved"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class FileSnapshot:
    size: int
    modified_ns: int
    _parts: _Parts = field(repr=False)
    _digest: bytes = field(repr=False)
    _signature: _Signature = field(repr=False)


@dataclass(frozen=True)
class Difference:
    key: str
    relative_path: str
    left: Optional[FileSnapshot]
    right: Optional[FileSnapshot]
    suggested: Action
    reason: str
    allowed_actions: Tuple[Action, ...]
    right_key: Optional[str] = None
    right_relative_path: Optional[str] = None
    duplicate_hint: str = ""

    @property
    def is_relocated(self) -> bool:
        return self.right_relative_path is not None


@dataclass(frozen=True)
class ScanResult:
    left_root: Path
    right_root: Path
    differences: Tuple[Difference, ...]
    identical_count: int
    issues: Tuple[str, ...]
    _left_id: _Identity = field(repr=False)
    _right_id: _Identity = field(repr=False)
    unverified_files: int = 0
    ignored_files: int = 0


@dataclass(frozen=True)
class FileResult:
    key: str
    outcome: Outcome
    notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncResult:
    copied: int
    backed_up: int
    errors: Tuple[str, ...]
    files: Tuple[FileResult, ...] = ()
    moved: int = 0
    stopped: bool = False


@dataclass(frozen=True)
class _Entry:
    kind: str
    file: Optional[FileSnapshot] = None
    name: str = ""


@dataclass
class _TreeIndex:
    root: Path
    device: int
    side: str
    entries: Dict[str, _Entry] = field(default_factory=dict)
    files: Dict[str, Tuple[Path, _Parts, _Signature]] = field(default_factory=dict)
    benign_reparse_keys: set[str] = field(default_factory=set)
    issues: list = field(default_factory=list)
    damaged_records: list[tuple[str, str, str]] = field(default_factory=list)
    unverified_files: int = 0
    ignored_files: int = 0


class _ScanReader:
    def __init__(self, control: ScanControl):
        self.control = control
        self.buffer = memoryview(bytearray(_BLOCK_SIZE))
        self.bytes_read = 0
        self.windows_direct = None
        self.appledouble_header = None
        self.benign_reparse = False


def _inform(progress: _Progress, message: str) -> None:
    if progress is not None:
        progress(message)


def _identity(info: os.stat_result) -> _Identity:
    return info.st_dev, info.st_ino


def _signature(info: os.stat_result) -> _Signature:
    # Prefer immutable creation time (`st_birthtime*`) over `st_ctime_ns` when available:
    # - Windows lstat vs fstat can disagree on ctime;
    # - macOS Finder/LaunchServices writes `com.apple.lastuseddate#PS` xattrs on read-only opens,
    #   bumping `st_ctime_ns` even when file bytes, size, inode, and mtime are untouched.
    time_ns = getattr(info, "st_birthtime_ns", None)
    if time_ns is None:
        birth_sec = getattr(info, "st_birthtime", None)
        time_ns = int(birth_sec * 1_000_000_000) if birth_sec is not None else info.st_ctime_ns
    return (*_identity(info), info.st_size, info.st_mtime_ns, time_ns)


def _is_benign_reparse_tag(tag: int) -> bool:
    """Return True for non-surrogate Windows data filters (Cloud Files / NTFS Dedup)."""
    if tag == 0 or (tag & 0x20000000):
        return False
    return (tag & 0xFFFF0000) == 0x90000000 or tag == _IO_REPARSE_TAG_DEDUP


def _is_unhydrated_cloud_file(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & _CLOUD_UNHYDRATED_ATTRS)


def _has_benign_reparse(info: os.stat_result) -> bool:
    attrs = getattr(info, "st_file_attributes", 0)
    if not (attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT) or _is_unhydrated_cloud_file(info):
        return False
    return _is_benign_reparse_tag(getattr(info, "st_reparse_tag", 0))


def _is_link(info: os.stat_result, *, allow_benign_handle: bool = False) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    if not (attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return False
    if _is_unhydrated_cloud_file(info):
        return True
    tag = getattr(info, "st_reparse_tag", 0)
    if tag == 0 and allow_benign_handle:
        return False
    return not _is_benign_reparse_tag(tag)


def _directory(path: Path, device: Optional[int] = None) -> os.stat_result:
    info = path.lstat()
    if _is_unhydrated_cloud_file(info):
        raise OSError(f"目录是未下载到本地的云盘占位目录（{path}）")
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"目录不再可用或是链接（{path}）")
    if device is not None and info.st_dev != device:
        raise OSError(f"路径位于不同的挂载设备（{path}）")
    return info


def _root(path: Path) -> Tuple[Path, _Identity]:
    path = Path(path).expanduser().absolute()
    _directory(path)
    resolved = path.resolve(strict=True)
    return resolved, _identity(_directory(resolved))


def _check_root(path: Path, expected: _Identity) -> None:
    if _identity(_directory(path)) != expected:
        raise OSError(f"目录或设备已更换，请重新扫描（{path}）")


def _name_key(name: str) -> str:
    # Canonical NFC aligns macOS NFD with Windows/exFAT NFC without compatibility or ß/ss folding.
    return unicodedata.normalize("NFC", name).translate(_ASCII_LOWER)


def _compile_ignore_rules(patterns: Iterable[str]) -> tuple[tuple[str, bool, bool], ...]:
    rules = []
    for raw in patterns or ():
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        normalized = text.replace("\\", "/")
        dir_only = normalized.endswith("/")
        cleaned = normalized.strip("/")
        if not cleaned:
            continue
        key_pattern = _name_key(cleaned)
        has_slash = "/" in key_pattern
        rules.append((key_pattern, has_slash, dir_only))
    return tuple(rules)


def _matches_ignore(
    rules: tuple[tuple[str, bool, bool], ...], name_key: str, rel_key: str, is_dir: bool
) -> bool:
    if not rules:
        return False
    for pattern, has_slash, dir_only in rules:
        if dir_only and not is_dir:
            continue
        candidate = rel_key if has_slash else name_key
        if fnmatch.fnmatchcase(candidate, pattern):
            return True
    return False


def _contains(parent: Path, child: Path) -> bool:
    # Identity also detects macOS paths written with a different spelling.
    if child.is_relative_to(parent):
        return True
    try:
        parent_id = _identity(parent.stat())
    except FileNotFoundError:
        return False
    if not parent_id[1]:
        return False
    for ancestor in (child, *child.parents):
        try:
            if _identity(ancestor.stat()) == parent_id:
                return True
        except FileNotFoundError:
            continue
    return False


def _overlap(left: Path, right: Path) -> bool:
    return _contains(left, right) or _contains(right, left)


def _backup_root(backup_dir: Path, left: Path, right: Path) -> Path:
    backup_dir = Path(backup_dir).expanduser().absolute()
    try:
        _directory(backup_dir)
    except FileNotFoundError:
        pass
    backup_dir = backup_dir.resolve()
    if _overlap(backup_dir, left) or _overlap(backup_dir, right):
        raise ValueError("旧版本目录必须与两个同步目录分开，互不包含。")
    return backup_dir


def _system_metadata(key: str) -> bool:
    return key in _SYSTEM_NAMES


def _path_problem(name: str) -> Optional[str]:
    key = _name_key(name)
    if _system_metadata(key):
        return "已跳过系统文件"
    if key.startswith(_TEMP_PREFIX):
        return "发现未清理的同步临时文件，请检查"
    if (
        any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF or ch in '<>:"/\\|?*' for ch in name)
        or name.endswith((".", " "))
        or _DEVICE_NAMES.fullmatch(key.split(".", 1)[0].rstrip(" "))
    ):
        return "文件名无法在 Windows 和 macOS 之间可靠复制"
    return None


@cache
def _windows_open_and_close():
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_file.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    return open_file, close


def _pin_windows_directory(path: Path, stack: ExitStack, *, open_reparse: bool = True) -> None:
    open_file, close = _windows_open_and_close()
    # Allow other readers and writers, but deny renaming/deletion while the handle is held.
    access = 0x0080  # FILE_READ_ATTRIBUTES (does not require list-directory permission)
    flags = 0x02000000 | (0x00200000 if open_reparse else 0)  # BACKUP_SEMANTICS [| OPEN_REPARSE_POINT]
    handle = open_file(str(path), access, 0x03, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    stack.callback(close, handle)


def _open_windows_scan_file(path: Path, sequential: bool, *, open_reparse: bool = True) -> Optional[int]:
    from msvcrt import open_osfhandle

    open_file, close = _windows_open_and_close()
    flags = 0x00200000 if open_reparse else 0  # FILE_FLAG_OPEN_REPARSE_POINT
    if sequential:
        flags |= 0x08000000  # FILE_FLAG_SEQUENTIAL_SCAN
    # GENERIC_READ, share read/write/delete, OPEN_EXISTING.
    handle = open_file(str(path), 0x80000000, 0x07, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (1, 50, 87):  # The file provider does not support these flags.
            return None
        raise ctypes.WinError(error)
    try:
        return open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        close(handle)
        raise


@cache
def _windows_set_file_time(loader):
    from ctypes import wintypes

    kernel = loader("kernel32", use_last_error=True)
    set_time = kernel.SetFileTime
    file_time_pointer = ctypes.POINTER(wintypes.FILETIME)
    set_time.argtypes = [wintypes.HANDLE, file_time_pointer, file_time_pointer, file_time_pointer]
    set_time.restype = wintypes.BOOL
    return set_time


def _set_windows_file_time(descriptor: int, modified_ns: int) -> None:
    from ctypes import wintypes
    from msvcrt import get_osfhandle

    # FILETIME counts 100-nanosecond intervals since 1601-01-01 UTC.
    ticks = modified_ns // 100 + 116_444_736_000_000_000
    high, low = divmod(ticks, 1 << 32)
    timestamp = wintypes.FILETIME(low, high)
    set_time = _windows_set_file_time(ctypes.WinDLL)
    value = ctypes.byref(timestamp)
    if not set_time(get_osfhandle(descriptor), None, value, value):
        raise ctypes.WinError(ctypes.get_last_error())


class _PinnedDirectory:
    def __init__(self, path: Path, stack: ExitStack, parent=None):
        self.path = path
        self.fd = None
        if os.name == "nt":
            pre_info = _directory(path)
            if _has_benign_reparse(pre_info):
                _pin_windows_directory(path, stack, open_reparse=False)
            else:
                _pin_windows_directory(path, stack)
            info = _directory(path)
            if _identity(info) != _identity(pre_info):
                raise OSError(f"目录或设备已更换，请重新扫描（{path}）")
        else:
            reference = path.name if parent is not None else path
            parent_fd = parent.fd if parent is not None else None
            self.fd = os.open(reference, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            stack.callback(os.close, self.fd)
            info = os.fstat(self.fd)
        self.identity = _identity(info)
        if parent is not None and self.identity[0] != parent.identity[0]:
            raise OSError(f"路径位于不同的挂载设备（{path}）")

    def check(self) -> None:
        _check_root(self.path, self.identity)

    def file(self, name: str):
        return _PinnedFile(self, name)

    def names(self) -> list:
        return os.listdir(self.fd if self.fd is not None else self.path)


@dataclass(frozen=True)
class _PinnedFile:
    folder: _PinnedDirectory
    name: str

    def __str__(self) -> str:
        return str(self.folder.path / self.name)

    @property
    def reference(self):
        return self.name if self.folder.fd is not None else self.folder.path / self.name

    def lstat(self) -> os.stat_result:
        return os.stat(self.reference, dir_fd=self.folder.fd, follow_symlinks=False)

    def open_fd(self, flags: int, mode: int = 0o600) -> int:
        return os.open(self.reference, flags, mode, dir_fd=self.folder.fd)

    def mkdir(self) -> None:
        os.mkdir(self.reference, 0o700, dir_fd=self.folder.fd)

    def unlink(self) -> None:
        os.unlink(self.reference, dir_fd=self.folder.fd)

    def rmdir(self) -> None:
        os.rmdir(self.reference, dir_fd=self.folder.fd)

    def set_modified(self, descriptor: int, modified_ns: int) -> None:
        if os.name == "nt":
            _set_windows_file_time(descriptor, modified_ns)
        elif os.utime in os.supports_fd:
            os.utime(descriptor, ns=(modified_ns, modified_ns))
        else:
            os.utime(self.reference, ns=(modified_ns, modified_ns), dir_fd=self.folder.fd, follow_symlinks=False)

    def rename_to(self, destination) -> None:
        os.rename(self.reference, destination.reference,
                  src_dir_fd=self.folder.fd, dst_dir_fd=destination.folder.fd)


def _windows_same_open_file(
    path: Path | _PinnedFile, signature: _Signature, change_time: int, *, allow_benign_handle: bool = False
) -> bool:
    # A Windows provider can return different identifiers for path and handle
    # queries. Compare handles opened by the same API, without following links.
    raw_path = Path(str(path))
    descriptor = (
        _open_windows_scan_file(raw_path, False, open_reparse=False)
        if allow_benign_handle
        else _open_windows_scan_file(raw_path, False)
    )
    if descriptor is None:
        return False
    try:
        info = os.fstat(descriptor)
        return (not _is_link(info, allow_benign_handle=allow_benign_handle) and stat.S_ISREG(info.st_mode)
                and _signature(info) == signature and info.st_ctime_ns == change_time)
    finally:
        os.close(descriptor)


def _read_file(
    path: Path | _PinnedFile, expected: _Signature, output: Optional[BinaryIO] = None,
    *, reader: Optional[_ScanReader] = None,
    sync_control: Optional[SyncControl] = None, allow_stop: bool = False,
) -> bytes:
    digest = hashlib.sha256()
    descriptor = None
    allow_benign = bool(reader is not None and reader.benign_reparse)
    sequential = reader is not None and expected[2] >= _BLOCK_SIZE
    if isinstance(path, Path) and reader is not None and os.name == "nt":
        descriptor = (
            _open_windows_scan_file(path, sequential, open_reparse=False)
            if allow_benign
            else _open_windows_scan_file(path, sequential)
        )
        reader.windows_direct = descriptor is not None
    if descriptor is None:
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if reader is None or not nofollow:
            info = path.lstat()
            if _is_link(info) or not stat.S_ISREG(info.st_mode) or _signature(info) != expected:
                raise OSError(f"文件已更改，请重新扫描（{path}）")
            if _has_benign_reparse(info):
                allow_benign = True
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        flags |= nofollow | getattr(os, "O_NONBLOCK", 0)
        if sequential:
            flags |= getattr(os, "O_SEQUENTIAL", 0)
        descriptor = path.open_fd(flags) if isinstance(path, _PinnedFile) else os.open(path, flags)
    with os.fdopen(descriptor, "rb", buffering=-1 if reader is None else 0) as source:
        info = os.fstat(source.fileno())
        if _is_link(info, allow_benign_handle=allow_benign) or not stat.S_ISREG(info.st_mode):
            raise OSError(f"文件已更改，请重新扫描（{path}）")
        opened_signature = _signature(info)
        opened_ctime = info.st_ctime_ns
        check_windows_identity = opened_signature != expected
        if check_windows_identity:
            if os.name != "nt" or opened_signature[2:] != expected[2:]:
                raise OSError(f"文件已更改，打开时的大小或时间等信息不一致，请重新扫描（{path}）")
            if not opened_signature[1] or not _windows_same_open_file(
                path, opened_signature, opened_ctime, allow_benign_handle=allow_benign
            ):
                raise OSError(f"文件已更改，Windows 无法确认打开的文件与路径一致（{path}）")
        if reader is None:
            if sync_control is not None and allow_stop:
                sync_control.check_stop()
            while block := source.read(_BLOCK_SIZE):
                digest.update(block)
                if output is not None:
                    output.write(block)
                if sync_control is not None:
                    sync_control.advance_bytes(len(block), allow_stop=allow_stop)
        else:
            while reader.bytes_read < expected[2]:
                reader.control.checkpoint()
                length = source.readinto(reader.buffer[:min(_BLOCK_SIZE, expected[2] - reader.bytes_read)])
                if not length:
                    raise OSError(f"读取期间文件长度已更改（{path}）")
                digest.update(reader.buffer[:length])
                if reader.appledouble_header is not None and reader.bytes_read < 8:
                    reader.appledouble_header.extend(reader.buffer[:min(length, 8 - reader.bytes_read)])
                reader.bytes_read += length
                reader.control.read_bytes(length)
        info = os.fstat(source.fileno())
        if (_is_link(info, allow_benign_handle=allow_benign) or _signature(info) != opened_signature
                or info.st_ctime_ns != opened_ctime
                or (check_windows_identity and not _windows_same_open_file(
                    path, opened_signature, opened_ctime, allow_benign_handle=allow_benign
                ))):
            raise OSError(f"读取期间文件已更改（{path}）")
    info = path.lstat()
    if _is_link(info) or _signature(info) != expected:
        raise OSError(f"读取期间文件已更改（{path}）")
    return digest.digest()


def _journal_key(name: str) -> str:
    return hashlib.sha256(os.fsencode(_name_key(name))).hexdigest()


def _legacy_journal_key(name: str) -> str:
    return hashlib.sha256(os.fsencode(name.translate(_ASCII_LOWER))).hexdigest()


def _reservations(folder: Path, names: list, tree: _TreeIndex, prefix: str, label: str) -> set:
    reserved = set()
    for name in names:
        journal_name = _name_key(name)
        legacy = journal_name.startswith(_RESERVATION_PREFIX)
        path = folder / name
        try:
            if not legacy:
                _directory(path)
            record_path = path if legacy else path / _RECORD
            info = record_path.lstat()
            if _is_link(info) or not stat.S_ISREG(info.st_mode):
                raise ValueError("恢复记录不是普通文件")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(record_path, flags), "rb") as record:
                contents = record.read(256 * 1024 + 1)
            if len(contents) > 256 * 1024:
                raise ValueError("恢复记录过长")
            target_data, separator, staged_data = contents.partition(b"\n")
            if separator:
                target_data = target_data.removesuffix(b"\r")
                staged_data = staged_data.removesuffix(b"\n").removesuffix(b"\r")
            target = os.fsdecode(target_data)
            if not target or target in (".", "..") or _path_problem(target):
                raise ValueError("无法识别恢复记录")
            suffix = journal_name.removeprefix(_RESERVATION_PREFIX if legacy else _TRANSFER_PREFIX)
            if not legacy or re.fullmatch(r"[0-9a-f]{64}", suffix):
                if suffix not in (_journal_key(target), _legacy_journal_key(target)):
                    raise ValueError("恢复记录与目标文件名不匹配")
            related = ""
            if legacy:
                staged = os.fsdecode(staged_data)
                if not separator or not staged.startswith(_TEMP_PREFIX) or any(ch in staged for ch in "/\\\n\r\0"):
                    raise ValueError("无法识别恢复记录")
                candidates = ((staged, folder / staged),)
            else:
                if separator and staged_data:
                    marker, tab, peer = staged_data.partition(b"\t")
                    if marker != b"move" or not tab or not peer or any(ch < 32 for ch in peer):
                        raise ValueError("无法识别位置整理记录")
                    related = f"关联位置（相对于本目录）：{os.fsdecode(peer)}。"
                candidates = ((f"{_INCOMING}（待写入的新副本）", path / _INCOMING),
                              (f"{_PREVIOUS}（迁出的目标版本）", path / _PREVIOUS))
            reserved.add(_name_key(target))
            available = [description for description, candidate in candidates if candidate.is_file()]
            copies = f"可检查 {'、'.join(available)}。" if available else "当前没有可用的临时副本。"
            tree.issues.append(
                f"{label}/{target}：发现未完成的复制，已暂停该路径。恢复位置：{name}。{related}{copies}"
                "请核对原路径中的文件和恢复位置，再把恢复记录或整个恢复文件夹移到同步范围外，重新扫描。"
            )
        except (OSError, ValueError) as error:
            suffix = journal_name.removeprefix(_RESERVATION_PREFIX if legacy else _TRANSFER_PREFIX)
            tree.damaged_records.append((prefix, suffix, f"{label}/{name}：无法读取同步恢复记录（{error}）"))
    return reserved


def _index(
    tree: _TreeIndex, progress: _Progress, control: ScanControl,
    ignore_rules: tuple[tuple[str, bool, bool], ...] = (),
) -> None:
    root, device, side = tree.root, tree.device, tree.side
    index, issues = tree.entries, tree.issues
    pending: list[tuple[_Parts, str, Optional[_Identity]]] = [((), "", None)]
    while pending:
        control.checkpoint()
        parts, prefix, expected_parent_id = pending.pop()
        folder = root.joinpath(*parts)
        label = "/".join(parts) or str(root)
        location = f"{side} · {label}"
        control.location(location)
        _inform(progress, f"正在清点 {location}")
        try:
            if expected_parent_id is not None:
                if _identity(_directory(folder.parent, device)) != expected_parent_id:
                    raise OSError("扫描期间父目录已更换，请重新扫描")
            info = _directory(folder, device)
            folder_id = _identity(info)
            with os.scandir(folder) as entries:
                by_name: Dict[str, list] = {}
                recovery_names = []
                for entry in entries:
                    control.checkpoint()
                    key = _name_key(entry.name)
                    if _system_metadata(key):
                        continue
                    if key.startswith((_RESERVATION_PREFIX, _TRANSFER_PREFIX)):
                        recovery_names.append(entry.name)
                        by_name.setdefault(key, []).append(entry.name)
                        continue
                    if ignore_rules:
                        rel_key = f"{prefix}/{key}" if prefix else key
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_dir = False
                        if _matches_ignore(ignore_rules, key, rel_key, is_dir):
                            tree.ignored_files += 1
                            continue
                    by_name.setdefault(key, []).append(entry.name)
            if _identity(_directory(folder, device)) != folder_id:
                raise OSError("扫描期间目录已更换，请重新扫描")
        except OSError as error:
            if not parts:
                raise
            index[prefix] = _Entry("blocked")
            issues.append(f"{side} {label}：无法读取目录（{error}）")
            continue

        reserved = _reservations(folder, recovery_names, tree, prefix, f"{side} {label}")
        for name_key in reserved:
            key = f"{prefix}/{name_key}" if prefix else name_key
            index[key] = _Entry("blocked")
        for name_key, names in by_name.items():
            control.checkpoint()
            key = f"{prefix}/{name_key}" if prefix else name_key
            if name_key in reserved or name_key.startswith((_RESERVATION_PREFIX, _TRANSFER_PREFIX)):
                continue
            if len(names) > 1:
                issues.append(f"{side} {label}：文件名冲突（{'、'.join(sorted(names))}）")
                index[key] = _Entry("blocked")
                continue
            name = names[0]
            child_parts = (*parts, name)
            child_label = "/".join(child_parts)
            problem = _path_problem(name)
            path = folder / name
            try:
                if problem:
                    raise OSError(problem)
                info = path.lstat()
                if _is_unhydrated_cloud_file(info):
                    raise OSError("已跳过未下载到本地的云盘占位文件")
                if _is_link(info) or info.st_dev != device:
                    raise OSError("已跳过链接或不同设备的挂载点")
                if stat.S_ISDIR(info.st_mode):
                    index[key] = _Entry("directory", name=name)
                    pending.append((child_parts, key, folder_id))
                elif stat.S_ISREG(info.st_mode):
                    tree.files[key] = path, child_parts, _signature(info)
                    if _has_benign_reparse(info):
                        tree.benign_reparse_keys.add(key)
                    control.found_file(info.st_size)
                else:
                    raise OSError("已跳过非普通文件")
            except OSError as error:
                index[key] = _Entry("blocked")
                issues.append(f"{side} {child_label}：{error}")


def _hash_files(tree: _TreeIndex, progress: _Progress, control: ScanControl) -> None:
    reader = _ScanReader(control)
    verified = 0
    first_error = None
    for key, (path, parts, signature) in tree.files.items():
        control.checkpoint()
        location = f"{tree.side} · {'/'.join(parts)}"
        control.location(location)
        _inform(progress, f"正在校验 {location}")
        reader.bytes_read = 0
        reader.windows_direct = None
        reader.benign_reparse = key in tree.benign_reparse_keys
        size, modified_ns = signature[2:4]
        # AppleDouble sidecars have a 26-byte header. The filename prefix alone
        # also matches ordinary user files and directories.
        reader.appledouble_header = bytearray() if size >= 26 and path.name.startswith("._") else None
        try:
            digest = _read_file(path, signature, reader=reader)
            if reader.appledouble_header in _APPLEDOUBLE_MAGICS:
                tree.entries[key] = _Entry("blocked")
            else:
                snapshot = FileSnapshot(size, modified_ns, parts, digest, signature)
                tree.entries[key] = _Entry("file", snapshot, parts[-1])
            verified += 1
        except OSError as error:
            tree.entries[key] = _Entry("blocked")
            tree.unverified_files += 1
            tree.issues.append(f"{location}：{error}")
            if first_error is None:
                first_error = str(error)
        control.checked_file(size - reader.bytes_read, reader.windows_direct)
    if tree.files and not verified:
        raise OSError(f"{tree.side} 已清点的 {len(tree.files):,} 个文件均未通过读取校验，无法生成同步计划。"
                      f"首个问题：{first_error}")
    tree.files.clear()


def _blocks_file(index: Dict[str, _Entry], key: str) -> bool:
    final_entry = index.get(key)
    if final_entry is not None:
        return final_entry.kind != "file"
    ancestor = key.rpartition("/")[0]
    while ancestor:
        entry = index.get(ancestor)
        if entry is not None:
            return entry.kind != "directory"
        ancestor = ancestor.rpartition("/")[0]
    return False


def _native_name_conflict(root: Path, index: Dict[str, _Entry], key: str, parts: _Parts,
                          missing_directories: set) -> bool:
    # An APFS/NTFS lookup can resolve an alias we deliberately did not pair in the index.
    folder = root
    prefix = ""
    for offset, (name_key, part) in enumerate(zip(key.split("/"), parts)):
        prefix = f"{prefix}/{name_key}" if prefix else name_key
        entry = index.get(prefix)
        if entry is not None:
            folder /= entry.name
            continue
        if prefix in missing_directories:
            return False
        try:
            (folder / part).lstat()
        except FileNotFoundError:
            if offset < len(parts) - 1:
                missing_directories.add(prefix)
            return False
        return True
    return False


def _difference(key: str, left: Optional[FileSnapshot], right: Optional[FileSnapshot]) -> Difference:
    both = (Action.LEFT_TO_RIGHT, Action.RIGHT_TO_LEFT, Action.SKIP)
    if left is None:
        return Difference(key, "/".join(right._parts), left, right, Action.RIGHT_TO_LEFT,
                          "仅在文件夹 ② 中存在，建议复制到文件夹 ①。", (Action.RIGHT_TO_LEFT, Action.SKIP))
    label = "/".join(left._parts)
    if right is None:
        return Difference(key, label, left, right, Action.LEFT_TO_RIGHT,
                          "仅在文件夹 ① 中存在，建议复制到文件夹 ②。", (Action.LEFT_TO_RIGHT, Action.SKIP))
    delta = left.modified_ns - right.modified_ns
    if abs(delta) <= _TIME_TOLERANCE_NS:
        return Difference(key, label, left, right, Action.SKIP,
                          "内容不同，修改时间接近。请选择保留哪侧。", both)
    if delta > 0:
        return Difference(key, label, left, right, Action.LEFT_TO_RIGHT,
                          "内容不同，文件夹 ① 中的文件修改时间较晚，建议复制到文件夹 ②。", both)
    return Difference(key, label, left, right, Action.RIGHT_TO_LEFT,
                      "内容不同，文件夹 ② 中的文件修改时间较晚，建议复制到文件夹 ①。", both)


def _scan_pair(pool, step, left: _TreeIndex, right: _TreeIndex, progress: _Progress, control: ScanControl) -> None:
    def process(tree):
        with control.worker():
            step(tree, progress, control)

    if pool is None:
        process(left)
        process(right)
    else:
        first = pool.submit(process, left)
        second = pool.submit(process, right)
        done, _ = wait((first, second), return_when=FIRST_EXCEPTION)
        try:
            for job in done:
                job.result()
        except BaseException:
            control.cancel()
            raise


def _digest_paths(entries: Dict[str, _Entry]) -> Dict[bytes, list]:
    by_digest: Dict[bytes, list] = {}
    for entry in entries.values():
        snapshot = entry.file
        if snapshot is not None and snapshot.size > 0:
            by_digest.setdefault(snapshot._digest, []).append("/".join(snapshot._parts))
    for paths in by_digest.values():
        paths.sort()
    return by_digest


def _pair_relocated_and_hints(
    differences: list, left_entries: Dict[str, _Entry], right_entries: Dict[str, _Entry]
) -> list:
    left_only: Dict[bytes, list] = {}
    right_only: Dict[bytes, list] = {}
    for index, item in enumerate(differences):
        if item.right is None and item.left is not None and item.left.size > 0:
            left_only.setdefault(item.left._digest, []).append(index)
        elif item.left is None and item.right is not None and item.right.size > 0:
            right_only.setdefault(item.right._digest, []).append(index)

    paired_indices = set()
    relocated_by_left = {}
    for digest, left_indices in left_only.items():
        right_indices = right_only.get(digest)
        if right_indices is not None and len(left_indices) == 1 and len(right_indices) == 1:
            li, ri = left_indices[0], right_indices[0]
            left_item, right_item = differences[li], differences[ri]
            paired_indices.add(li)
            paired_indices.add(ri)
            relocated_by_left[li] = Difference(
                key=left_item.key,
                relative_path=left_item.relative_path,
                left=left_item.left,
                right=right_item.right,
                suggested=Action.SKIP,
                reason=(
                    f"两侧文件内容一致，但存放路径不同：① {left_item.relative_path} ↔ ② {right_item.relative_path}。"
                    "请选择以哪一侧的位置为准。"
                ),
                allowed_actions=(Action.ALIGN_RIGHT, Action.ALIGN_LEFT, Action.SKIP),
                right_key=right_item.key,
                right_relative_path=right_item.relative_path,
            )

    left_digests = _digest_paths(left_entries)
    right_digests = _digest_paths(right_entries)
    merged = []
    for index, item in enumerate(differences):
        if index in relocated_by_left:
            merged.append(relocated_by_left[index])
            continue
        if index in paired_indices:
            continue
        if item.right is None and item.left is not None and item.left.size > 0:
            matches = right_digests.get(item.left._digest)
        elif item.left is None and item.right is not None and item.right.size > 0:
            matches = left_digests.get(item.right._digest)
        else:
            matches = None
        if matches:
            preview = "、".join(matches[:2])
            suffix = f" 等 {len(matches):,} 处" if len(matches) > 2 else ""
            item = replace(item, duplicate_hint=f"另一侧其他路径已有相同内容：{preview}{suffix}")
        merged.append(item)
    return merged


def _damaged_recovery_paths(left: _TreeIndex, right: _TreeIndex, issues: list) -> set:
    records = left.damaged_records + right.damaged_records
    if not records:
        return set()
    # A lost record can belong to a missing destination. Its name may survive only on the other side.
    candidates = {folder: {} for folder, _, _ in records}
    for tree in (left, right):
        for key, entry in tree.entries.items():
            folder, _, name = key.rpartition("/")
            if folder in candidates:
                candidates[folder][_journal_key(name)] = key
                if entry.name:
                    candidates[folder][_legacy_journal_key(entry.name)] = key
    blocked = set()
    for folder, digest, issue in records:
        matched = candidates[folder].get(digest)
        if matched is None:
            blocked.add(folder)
            issues.append(f"{issue}。无法确定目标，已暂停此目录及子目录的同步。")
        else:
            blocked.add(matched)
            issues.append(f"{issue}。已根据记录名称暂停 {matched}，请核对恢复位置后重新扫描。")
    return blocked


def _recovery_blocks_path(blocked: set, key: str) -> bool:
    while key:
        if key in blocked:
            return True
        key = key.rpartition("/")[0]
    return "" in blocked


def _compare_indexes(left: _TreeIndex, right: _TreeIndex, keys: set, control: ScanControl):
    left_index, right_index = left.entries, right.entries
    missing_left, missing_right = set(), set()
    issues = left.issues + right.issues
    blocked = _damaged_recovery_paths(left, right, issues)
    differences = []
    identical = 0
    for key in sorted(keys):
        control.checkpoint()
        control.compared_path()
        if blocked and _recovery_blocks_path(blocked, key):
            continue
        left_file = left_index[key].file if key in left_index else None
        right_file = right_index[key].file if key in right_index else None
        if left_file and right_file:
            if left_file._digest == right_file._digest:
                identical += 1
            else:
                differences.append(_difference(key, left_file, right_file))
            continue
        if left_file is None and right_file is None:
            continue
        parts = (left_file or right_file)._parts
        label = '/'.join(parts)
        other, missing = (left, missing_left) if left_file is None else (right, missing_right)
        if _blocks_file(other.entries, key):
            issues.append(f"{label}：另一侧存在目录、链接或无法读取的同名路径。")
            continue
        try:
            if _native_name_conflict(other.root, other.entries, key, parts, missing):
                issues.append(f"{label}：另一侧的文件系统将该名称指向不同拼写的路径，请核对名称。")
                continue
        except OSError as error:
            issues.append(f"{label}：无法确认另一侧的路径（{error}）")
            continue
        differences.append(_difference(key, left_file, right_file))
    differences = _pair_relocated_and_hints(differences, left_index, right_index)
    return differences, identical, issues


def scan(
    left: Path, right: Path, progress: _Progress = None, *, backup_dir: Optional[Path] = None,
    control: Optional[ScanControl] = None, ignore_patterns: Iterable[str] = (),
) -> ScanResult:
    control = control if control is not None else ScanControl()
    rules = _compile_ignore_rules(ignore_patterns)
    with control.worker():
        left, left_id = _root(left)
        right, right_id = _root(right)
        if _overlap(left, right):
            raise ValueError("请选择两个独立、不互相包含的目录。")
        if backup_dir is not None:
            _backup_root(backup_dir, left, right)

    left_tree = _TreeIndex(left, left_id[0], "文件夹 ①")
    right_tree = _TreeIndex(right, right_id[0], "文件夹 ②")
    # Preserve serial order for the legacy callback and avoid competing reads on a single volume.
    parallel = left_id[0] != right_id[0] and progress is None
    with (ThreadPoolExecutor(max_workers=2) if parallel else nullcontext()) as pool:
        _scan_pair(pool, lambda t, p, c: _index(t, p, c, rules), left_tree, right_tree, progress, control)
        with control.worker():
            file_keys = left_tree.files.keys() | right_tree.files.keys()
            control.start_hashing(len(file_keys))
        _scan_pair(pool, _hash_files, left_tree, right_tree, progress, control)

    with control.worker():
        control.start_comparing()
        differences, identical, issues = _compare_indexes(left_tree, right_tree, file_keys, control)
        control.checkpoint()
        _check_root(left, left_id)
        _check_root(right, right_id)
        result = ScanResult(
            left, right, tuple(differences), identical, tuple(sorted(issues)), left_id, right_id,
            unverified_files=left_tree.unverified_files + right_tree.unverified_files,
            ignored_files=left_tree.ignored_files + right_tree.ignored_files,
        )
        control.finish()
        return result


def _dir_stamp(folder: _PinnedDirectory) -> tuple[int, int]:
    info = os.fstat(folder.fd) if folder.fd is not None else folder.path.lstat()
    return info.st_mtime_ns, info.st_ctime_ns


class _DirectoryNameCache:
    """Cache directory listings per pinned folder identity during one sync run."""

    def __init__(self) -> None:
        self._entries: Dict[_Identity, tuple[tuple[int, int], Dict[str, list[str]]]] = {}

    def _load(self, folder: _PinnedDirectory) -> Dict[str, list[str]]:
        by_key: Dict[str, list[str]] = {}
        for entry in folder.names():
            by_key.setdefault(_name_key(entry), []).append(entry)
        self._entries[folder.identity] = (_dir_stamp(folder), by_key)
        return by_key

    def lookup(self, folder: _PinnedDirectory, key: str, *, refresh: bool = False) -> list[str]:
        cached = None if refresh else self._entries.get(folder.identity)
        if cached is not None and cached[0] == _dir_stamp(folder):
            return cached[1].get(key, ())
        return self._load(folder).get(key, ())

    def record(self, folder: _PinnedDirectory, name: str) -> None:
        cached = self._entries.get(folder.identity)
        if cached is None:
            return
        _, by_key = cached
        bucket = by_key.setdefault(_name_key(name), [])
        if name not in bucket:
            bucket.append(name)
        self._entries[folder.identity] = (_dir_stamp(folder), by_key)

    def check_fresh(self, folder: _PinnedDirectory) -> None:
        cached = self._entries.get(folder.identity)
        if cached is not None and cached[0] != _dir_stamp(folder):
            self._entries.pop(folder.identity, None)

    def sync_stamp(self, folder: _PinnedDirectory) -> None:
        cached = self._entries.get(folder.identity)
        if cached is not None:
            self._entries[folder.identity] = (_dir_stamp(folder), cached[1])

    def invalidate(self, folder: _PinnedDirectory) -> None:
        self._entries.pop(folder.identity, None)


def _destination_name(
    folder: _PinnedDirectory, name: str, dir_cache: Optional[_DirectoryNameCache] = None,
) -> str:
    key = _name_key(name)
    if dir_cache is None:
        matches = [entry for entry in folder.names() if _name_key(entry) == key]
    else:
        matches = dir_cache.lookup(folder, key)
    if len(matches) > 1:
        raise OSError(f"发现同名路径冲突，请重新扫描（{folder.file(name)}）")
    if matches:
        return matches[0]
    try:
        folder.file(name).lstat()
    except FileNotFoundError:
        return name
    if dir_cache is not None:
        # Something appeared or resolved as an alias; refresh once to classify accurately.
        matches = dir_cache.lookup(folder, key, refresh=True)
        if len(matches) > 1:
            raise OSError(f"发现同名路径冲突，请重新扫描（{folder.file(name)}）")
        if matches:
            return matches[0]
    raise OSError(f"文件系统将该名称指向不同拼写的路径（{folder.file(name)}）")


@contextmanager
def _pinned_file(
    root: Path, root_id: _Identity, parts: _Parts, make_parents: bool = False,
    *, dir_cache: Optional[_DirectoryNameCache] = None,
):
    with ExitStack() as stack:
        if os.name == "nt":
            # Best-effort pin ancestors above `root` without failing on traverse-only or mounted parents.
            for ancestor in reversed(root.parents):
                try:
                    anc_info = ancestor.lstat()
                    if stat.S_ISDIR(anc_info.st_mode) and not _is_link(anc_info):
                        if _has_benign_reparse(anc_info):
                            _pin_windows_directory(ancestor, stack, open_reparse=False)
                        else:
                            _pin_windows_directory(ancestor, stack)
                except OSError:
                    continue
        folder = _PinnedDirectory(root, stack)
        if folder.identity != root_id:
            raise OSError(f"目录或设备已更换，请重新扫描（{root}）")
        for part in parts[:-1]:
            if make_parents:
                part = _destination_name(folder, part, dir_cache)
                try:
                    folder.file(part).mkdir()
                except FileExistsError:
                    pass
                else:
                    _cleanup_macos_appledouble(folder, part, is_dir=True)
                    if dir_cache is not None:
                        dir_cache.record(folder, part)
            folder = _PinnedDirectory(folder.path / part, stack, folder)
        name = _destination_name(folder, parts[-1], dir_cache) if make_parents else parts[-1]
        yield folder.file(name)


def _check_missing(path: _PinnedFile) -> None:
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise FileExistsError(f"目标已出现，请重新扫描（{path}）")


def _check_stat(path: _PinnedFile, file: FileSnapshot) -> None:
    info = path.lstat()
    if _is_link(info) or not stat.S_ISREG(info.st_mode) or _signature(info) != file._signature:
        raise OSError(f"文件已更改，请重新扫描（{path}）")


def _verify(path: _PinnedFile, file: FileSnapshot) -> None:
    if _read_file(path, file._signature) != file._digest:
        raise OSError(f"文件内容已更改，请重新扫描（{path}）")


_CREATE_FILE = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)


def _write_copy(
    source: _PinnedFile, signature: _Signature, destination: _PinnedFile,
    descriptor: int, expected_digest: Optional[bytes] = None,
    *, sync_control: Optional[SyncControl] = None, allow_stop: bool = False,
    modified_ns: Optional[int] = None,
) -> None:
    with os.fdopen(descriptor, "wb") as output:
        if sync_control is not None:
            digest = _read_file(source, signature, output, sync_control=sync_control, allow_stop=allow_stop)
        else:
            digest = _read_file(source, signature, output)
        if expected_digest is not None and digest != expected_digest:
            raise OSError(f"源文件内容已更改，请重新扫描（{source}）")
        output.flush()
        destination.set_modified(output.fileno(), signature[3] if modified_ns is None else modified_ns)
        os.fsync(output.fileno())
    if _read_file(destination, _signature(destination.lstat())) != digest:
        raise OSError(f"复制后的内容校验失败（{destination}）")


def _staged_copy(
    source: _PinnedFile, snapshot: FileSnapshot, staged: _PinnedFile,
    *, sync_control: Optional[SyncControl] = None, allow_stop: bool = False,
) -> None:
    fd = staged.open_fd(_CREATE_FILE)
    if sync_control is not None:
        _write_copy(
            source, snapshot._signature, staged, fd, snapshot._digest,
            sync_control=sync_control, allow_stop=allow_stop,
        )
    else:
        _write_copy(source, snapshot._signature, staged, fd, snapshot._digest)


@cache
def _macos_flistxattr():
    func = ctypes.CDLL(None, use_errno=True).flistxattr
    func.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
    func.restype = ctypes.c_ssize_t
    return func


def _list_xattrs_fd(fd: int) -> Optional[set[str]]:
    flistxattr = _macos_flistxattr()
    for _ in range(2):
        size = flistxattr(fd, None, 0, 0)
        if size < 0:
            return None
        if size == 0:
            return set()
        buf = ctypes.create_string_buffer(size)
        got = flistxattr(fd, buf, size, 0)
        if got >= 0:
            return {name.decode("utf-8", "replace") for name in buf.raw[:got].split(b"\x00") if name}
        if ctypes.get_errno() != errno.ERANGE:
            return None
    return None


def _is_appledouble_at(dir_fd: Optional[int], reference) -> bool:
    try:
        info = os.stat(reference, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_size < 26:
        return False
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(reference, flags, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        open_info = os.fstat(fd)
        if _is_link(open_info) or not stat.S_ISREG(open_info.st_mode) or open_info.st_size < 26:
            return False
        header = os.read(fd, 8)
    except OSError:
        return False
    finally:
        os.close(fd)
    return header in _APPLEDOUBLE_MAGICS


def _cleanup_appledouble_at(
    dir_fd: int, name: str, *, target_exists: bool = True, is_dir: bool = False
) -> None:
    """Remove macOS kernel-generated provenance-only `._<name>` sidecars on non-xattr volumes."""
    if sys.platform != "darwin" or not name or (name.startswith("._") and not name.startswith(_TEMP_PREFIX)):
        return
    sidecar = "._" + name
    if not _is_appledouble_at(dir_fd, sidecar):
        return
    if target_exists:
        flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if is_dir else getattr(os, "O_NONBLOCK", 0))
        try:
            fd = os.open(name, flags, dir_fd=dir_fd)
        except OSError:
            return
        try:
            xattrs = _list_xattrs_fd(fd)
        finally:
            os.close(fd)
        if xattrs is None or not xattrs.issubset(_PROVENANCE_ONLY_XATTRS):
            return
    try:
        os.unlink(sidecar, dir_fd=dir_fd)
    except OSError:
        pass


def _cleanup_macos_appledouble(
    folder: _PinnedDirectory, name: str, *, target_exists: bool = True, is_dir: bool = False
) -> None:
    if sys.platform != "darwin" or folder.fd is None:
        return
    _cleanup_appledouble_at(folder.fd, name, target_exists=target_exists, is_dir=is_dir)


def _cleanup_macos_appledouble_path(path: Path, *, target_exists: bool = True, is_dir: bool = False) -> None:
    if sys.platform != "darwin":
        return
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        _cleanup_appledouble_at(dir_fd, path.name, target_exists=target_exists, is_dir=is_dir)
    finally:
        os.close(dir_fd)


@cache
def _macos_rename():
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    return rename


def _rename_macos(staged: _PinnedFile, destination: _PinnedFile, flags: int) -> None:
    rename = _macos_rename()
    if rename(staged.folder.fd, os.fsencode(staged.name), destination.folder.fd,
              os.fsencode(destination.name), flags) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


class _IncompleteCopy(OSError):
    """The name was exclusively created, and may contain a partial copy."""


def _publish_copy(staged: _PinnedFile, destination: _PinnedFile) -> None:
    # Write only through the descriptor returned by exclusive creation, never replace the name.
    info = staged.lstat()
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        raise OSError(f"无法安全提交非普通文件（{staged}）")
    signature = _signature(info)
    descriptor = destination.open_fd(_CREATE_FILE)
    try:
        _write_copy(staged, signature, destination, descriptor)
    except OSError as error:
        raise _IncompleteCopy(f"目标文件可能未写完，已保留恢复副本（{destination}，{error}）") from error


def _try_atomic_new(staged: _PinnedFile, destination: _PinnedFile) -> bool:
    """Atomically place `staged` at `destination` without overwriting; return False if unsupported."""
    if os.name == "nt":
        # Windows rename fails if the destination already exists.
        staged.rename_to(destination)
        return True
    if sys.platform == "darwin":
        for flags in (_RENAME_EXCLUSIVE | _RENAME_NOFOLLOW_ANY, _RENAME_EXCLUSIVE):
            try:
                _rename_macos(staged, destination, flags)
                return True
            except OSError as error:
                if error.errno not in _UNSUPPORTED:
                    raise
        return False
    os.link(staged.reference, destination.reference, follow_symlinks=False,
            src_dir_fd=staged.folder.fd, dst_dir_fd=destination.folder.fd)
    return True


def _commit_new(staged: _PinnedFile, destination: _PinnedFile) -> None:
    if not _try_atomic_new(staged, destination):
        _publish_copy(staged, destination)


def _flush_directory(path: Path | _PinnedDirectory, allow_unsupported: bool = False) -> None:
    if os.name == "nt":
        return
    try:
        if isinstance(path, _PinnedDirectory):
            os.fsync(path.fd)
        else:
            descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    except OSError as error:
        if not allow_unsupported or error.errno not in _UNSUPPORTED:
            raise


def _check_detached_stat(file: _PinnedFile, snapshot: FileSnapshot) -> None:
    info = file.lstat()
    if (
        _is_link(info)
        or not stat.S_ISREG(info.st_mode)
        or info.st_size != snapshot.size
        or info.st_mtime_ns != snapshot.modified_ns
    ):
        raise OSError("目标在提交前已被更改，请重新扫描。")


def _verify_detached(file: _PinnedFile, snapshot: FileSnapshot) -> None:
    # A move can change inode metadata, especially on exFAT. Check time, size and bytes.
    info = file.lstat()
    if (info.st_size != snapshot.size or info.st_mtime_ns != snapshot.modified_ns
            or _read_file(file, _signature(info)) != snapshot._digest):
        raise OSError("目标在提交前已被更改，请重新扫描。")


@dataclass
class _Transfer:
    destination: _PinnedFile
    folder: _PinnedDirectory
    retain: bool = False

    @property
    def incoming(self) -> _PinnedFile:
        return self.folder.file(_INCOMING)

    @property
    def previous(self) -> _PinnedFile:
        return self.folder.file(_PREVIOUS)

    def publish(self, target: Optional[FileSnapshot] = None) -> None:
        self.retain = True
        detached = False
        try:
            if target is not None:
                _check_missing(self.previous)
                self.destination.rename_to(self.previous)
                detached = True
                _flush_directory(self.folder, allow_unsupported=True)
                _flush_directory(self.destination.folder, allow_unsupported=True)
                _verify_detached(self.previous, target)
            self.destination.folder.check()
            _commit_new(self.incoming, self.destination)
            _cleanup_macos_appledouble(self.destination.folder, self.destination.name)
        except _IncompleteCopy:
            raise
        except OSError as error:
            if detached:
                try:
                    self.destination.folder.check()
                    _commit_new(self.previous, self.destination)
                    _cleanup_macos_appledouble(self.destination.folder, self.destination.name)
                    _flush_directory(self.destination.folder, allow_unsupported=True)
                except OSError as restore_error:
                    raise OSError(f"{error} 已保留恢复副本（{self.folder.path}，{restore_error}）") from error
                # Exclusive rename consumes the previous file. A copy fallback leaves it for recovery.
                try:
                    self.previous.lstat()
                except FileNotFoundError:
                    self.retain = False
            else:
                self.retain = False
            raise

    def finish(self, target: Optional[FileSnapshot] = None, *, verify_contents: bool = False) -> None:
        _flush_directory(self.destination.folder, allow_unsupported=True)
        if target is not None:
            if verify_contents:
                _verify_detached(self.previous, target)
            else:
                _check_detached_stat(self.previous, target)
            self.previous.unlink()
        self.retain = False


@contextmanager
def _transfer(
    destination: _PinnedFile, *, move_peer: Optional[_PinnedFile] = None,
    dir_cache: Optional[_DirectoryNameCache] = None,
):
    # A fixed name per destination makes acquiring the journal atomic across application instances.
    key = _journal_key(destination.name)
    directory = destination.folder.file(_TRANSFER_PREFIX + key)
    destination.folder.check()
    if dir_cache is not None:
        dir_cache.check_fresh(destination.folder)
    try:
        directory.mkdir()
    except FileExistsError as error:
        raise OSError(f"目标正在同步或有待检查的恢复记录（{destination}）") from error
    if dir_cache is not None:
        dir_cache.sync_stamp(destination.folder)
    transfer = None
    try:
        with ExitStack() as stack:
            path = destination.folder.path / directory.name
            folder = _PinnedDirectory(path, stack, destination.folder)
            transfer = _Transfer(destination, folder)
            record = folder.file(_RECORD)
            try:
                with os.fdopen(record.open_fd(_CREATE_FILE), "wb") as handle:
                    handle.write(os.fsencode(destination.name))
                    if move_peer is not None:
                        relative = os.path.relpath(str(move_peer), destination.folder.path)
                        handle.write(b"\nmove\t" + os.fsencode(Path(relative).as_posix()))
                    handle.flush()
                    os.fsync(handle.fileno())
                _flush_directory(folder, allow_unsupported=True)
                _flush_directory(destination.folder, allow_unsupported=True)
                yield transfer
            finally:
                if not transfer.retain:
                    for file in (transfer.incoming, record):
                        try:
                            file.unlink()
                        except FileNotFoundError:
                            pass
    finally:
        if transfer is None or not transfer.retain:
            if dir_cache is not None:
                dir_cache.check_fresh(destination.folder)
            directory.rmdir()
            _cleanup_macos_appledouble(destination.folder, directory.name, target_exists=False)
            if dir_cache is not None:
                dir_cache.sync_stamp(destination.folder)
        elif dir_cache is not None:
            dir_cache.invalidate(destination.folder)


def _append_manifest(run: Path, record: dict) -> None:
    manifest = run / _MANIFEST
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(manifest, flags, 0o600), "wb") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    _cleanup_macos_appledouble_path(manifest)
    _flush_directory(run, allow_unsupported=True)


def _has_temp_entries(folder: Path) -> bool:
    pending = [folder]
    while pending:
        current = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                if _name_key(entry.name).startswith(_TEMP_PREFIX):
                    return True
                info = entry.stat(follow_symlinks=False)
                if not _is_link(info) and stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
    return False


def _new_run(backup_dir: Path, left_root: Path, right_root: Path) -> Path:
    missing = []
    candidate = backup_dir
    while not candidate.exists():
        if candidate == candidate.parent:
            raise FileNotFoundError(f"旧版本目录所在设备不可用（{candidate}）")
        missing.append(candidate)
        candidate = candidate.parent
    backup_dir.mkdir(parents=True, exist_ok=True)
    _directory(backup_dir)
    for folder in reversed(missing):
        _cleanup_macos_appledouble_path(folder, is_dir=True)
        _flush_directory(folder.parent, allow_unsupported=True)
    now = datetime.now(timezone.utc)
    timestamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    run = backup_dir / f"run-{timestamp}-{uuid.uuid4().hex}"
    run.mkdir()
    _cleanup_macos_appledouble_path(run, is_dir=True)
    _append_manifest(
        run,
        {
            "type": "run",
            "version": 1,
            "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "left_root": str(left_root),
            "right_root": str(right_root),
        },
    )
    _flush_directory(backup_dir, allow_unsupported=True)
    return run


def _backup(
    target: _PinnedFile, current: FileSnapshot, run: Path, target_side: str,
    *, dir_cache: Optional[_DirectoryNameCache] = None,
    sync_control: Optional[SyncControl] = None,
) -> None:
    resolved, identity = _root(run)
    with _pinned_file(resolved, identity, (target_side, *current._parts), make_parents=True, dir_cache=dir_cache) as archive:
        with _transfer(archive, dir_cache=dir_cache) as transfer:
            if sync_control is not None:
                _staged_copy(target, current, transfer.incoming, sync_control=sync_control, allow_stop=False)
            else:
                _staged_copy(target, current, transfer.incoming)
            transfer.publish()
            if dir_cache is not None:
                dir_cache.record(archive.folder, archive.name)
            transfer.finish()
        for folder in (archive.folder.path, *archive.folder.path.parents):
            _flush_directory(folder, allow_unsupported=True)
            if folder == resolved:
                break
    relative = "/".join(current._parts)
    _append_manifest(
        run,
        {
            "type": "file",
            "side": target_side,
            "relative_path": relative,
            "source_path": str(target),
            "backup_path": f"{target_side}/{relative}",
            "size": current.size,
            "modified_ns": current.modified_ns,
            "sha256": current._digest.hex(),
        },
    )


def valid_archive_path(side: str, relative: str) -> bool:
    return (side in ("left", "right", "restored") and isinstance(relative, str)
            and all(part and part not in (".", "..") and not _path_problem(part)
                    for part in relative.split("/")))


def restore_archived_file(batch: Path, side: str, relative: str, destination: Path,
                          versions_dir: Path, digest: bytes, modified_ns: int) -> Optional[Path]:
    if not valid_archive_path(side, relative):
        raise ValueError("备份清单包含无效的相对路径。")
    parts = tuple(relative.split("/"))
    batch, batch_id = _root(batch)
    destination.parent.mkdir(parents=True, exist_ok=True)
    parent, parent_id = _root(destination.parent)
    with (_pinned_file(batch, batch_id, (side, *parts)) as source,
          _pinned_file(parent, parent_id, (destination.name,)) as target,
          _transfer(target) as transfer):
        try:
            info = target.lstat()
        except FileNotFoundError:
            current = None
        else:
            if _is_link(info) or not stat.S_ISREG(info.st_mode):
                raise OSError(f"目标路径是文件夹或符号链接，无法覆盖：{destination}")
            signature = _signature(info)
            current_digest = _read_file(target, signature)
            current = FileSnapshot(info.st_size, info.st_mtime_ns, parts, current_digest, signature)

        src_info = source.lstat()
        if _is_link(src_info) or not stat.S_ISREG(src_info.st_mode):
            raise OSError(f"备份文件不可用或是链接：{source}")
        signature = _signature(src_info)
        if _read_file(source, signature) != digest:
            raise ValueError("备份文件 SHA-256 校验不匹配。")
        if current and current._digest == digest and current.modified_ns == modified_ns:
            return None
        incoming = transfer.incoming
        _write_copy(
            source, signature, incoming, incoming.open_fd(_CREATE_FILE), digest,
            modified_ns=modified_ns,
        )

        archived = None
        if current and current._digest != digest:
            # A restore to an alternate destination can have a different relative path.
            if destination.parts[-len(parts):] != parts:
                current = replace(current, _parts=(destination.name,))
            origin = destination.parents[len(current._parts) - 1]
            run = _new_run(versions_dir, origin, origin)
            _backup(target, current, run, side)
            with (run / ".complete").open("xb") as marker:
                os.fsync(marker.fileno())
            _cleanup_macos_appledouble_path(run / ".complete")
            _flush_directory(run, allow_unsupported=True)
            archived = run.joinpath(side, *current._parts)
        target.folder.check()
        transfer.publish(current)
        transfer.finish(current, verify_contents=True)
        return archived


def _prune_empty_ancestors(
    root: Path, root_id: _Identity, dir_parts: _Parts,
    *, dir_cache: Optional[_DirectoryNameCache] = None,
) -> None:
    """Remove empty source ancestor directories inside `root` after relocating a file out."""
    if not dir_parts:
        return
    transfer_sidecar_prefix = "._" + _TRANSFER_PREFIX
    for depth in range(len(dir_parts), 0, -1):
        parent_parts = dir_parts[:depth - 1]
        leaf_name = dir_parts[depth - 1]
        try:
            with ExitStack() as stack:
                parent = _PinnedDirectory(root, stack)
                if parent.identity != root_id:
                    return
                for part in parent_parts:
                    parent = _PinnedDirectory(parent.path / part, stack, parent)
                with ExitStack() as leaf_stack:
                    leaf = _PinnedDirectory(parent.path / leaf_name, leaf_stack, parent)
                    has_other = False
                    for entry in leaf.names():
                        if entry.translate(_ASCII_LOWER).startswith(transfer_sidecar_prefix):
                            pinned = leaf.file(entry)
                            if _is_appledouble_at(leaf.fd, pinned.reference):
                                try:
                                    pinned.unlink()
                                    continue
                                except OSError:
                                    pass
                        has_other = True
                        break
                    if has_other:
                        return
                _cleanup_macos_appledouble(parent, leaf_name, is_dir=True)
                parent.file(leaf_name).rmdir()
                _cleanup_macos_appledouble(parent, leaf_name, target_exists=False)
                if dir_cache is not None:
                    dir_cache.invalidate(parent)
                _flush_directory(parent, allow_unsupported=True)
        except OSError:
            return


def _move_file(
    moving_root: Path, moving_id: _Identity, moving_snapshot: FileSnapshot, target_parts: _Parts,
    ref_root: Path, ref_id: _Identity, ref_snapshot: FileSnapshot,
    *, dir_cache: Optional[_DirectoryNameCache] = None,
) -> tuple[Outcome, list[str]]:
    try:
        with (_pinned_file(ref_root, ref_id, ref_snapshot._parts) as ref_path,
              _pinned_file(moving_root, moving_id, moving_snapshot._parts) as current,
              _pinned_file(moving_root, moving_id, target_parts, make_parents=True, dir_cache=dir_cache) as destination):
            _check_root(ref_root, ref_id)
            ref_path.folder.check()
            _verify(ref_path, ref_snapshot)
            _check_root(moving_root, moving_id)
            current.folder.check()
            _verify(current, moving_snapshot)
            destination.folder.check()
            _check_missing(destination)
            with (_transfer(current, move_peer=destination, dir_cache=dir_cache) as old,
                  _transfer(destination, move_peer=current, dir_cache=dir_cache) as new):
                _publish_move(old, new, moving_snapshot, ref_path, ref_snapshot)
                if dir_cache is not None:
                    dir_cache.record(destination.folder, destination.name)
                    dir_cache.invalidate(current.folder)
    except OSError as error:
        return Outcome.FAILED, [str(error)]
    _prune_empty_ancestors(moving_root, moving_id, moving_snapshot._parts[:-1], dir_cache=dir_cache)
    return Outcome.MOVED, []


def _publish_move(old: _Transfer, new: _Transfer, snapshot: FileSnapshot,
                  reference: _PinnedFile, ref_snapshot: FileSnapshot) -> None:
    current, destination = old.destination, new.destination
    # Either path may be scanned independently after an unplug. Keep both records durable until
    # the final version is verified and removal of the old name has reached disk.
    old.retain = new.retain = True
    restore_from = None
    published = False
    try:
        if _try_atomic_new(current, old.incoming):
            staged = old.incoming
            # On POSIX other than macOS, exclusive publication above created a hard link.
            consumed = os.name == "nt" or sys.platform == "darwin"
            if consumed:
                restore_from = staged
                _check_detached_stat(staged, snapshot)
            else:
                _verify_detached(staged, snapshot)
        else:
            consumed = False
            staged = new.incoming
            _staged_copy(current, snapshot, staged)

        reference.folder.check()
        _check_stat(reference, ref_snapshot)
        current.folder.check()
        destination.folder.check()
        _check_missing(destination)
        _commit_new(staged, destination)
        _cleanup_macos_appledouble(destination.folder, destination.name)
        published = True
        if consumed:
            _check_detached_stat(destination, snapshot)
        else:
            _verify_detached(destination, snapshot)
        _flush_directory(destination.folder, allow_unsupported=True)
        if not consumed:
            # Detach the actual old name into a private directory before conditionally removing it.
            # An editor may have replaced it during the copy, even with the same size and mtime.
            current.folder.check()
            _check_missing(old.previous)
            current.rename_to(old.previous)
            restore_from = old.previous
            _verify_detached(old.previous, snapshot)
        reference.folder.check()
        _check_stat(reference, ref_snapshot)
        destination.folder.check()
        current.folder.check()
        _check_missing(current)
        _flush_directory(current.folder, allow_unsupported=True)
        if not consumed:
            old.previous.unlink()
    except OSError as error:
        retain = published or isinstance(error, _IncompleteCopy)
        if restore_from is not None:
            try:
                try:
                    restore_from.lstat()
                except FileNotFoundError:
                    # An exclusive rename may have already published the staged original.
                    if not published:
                        raise
                else:
                    current.folder.check()
                    _commit_new(restore_from, current)
                    _cleanup_macos_appledouble(current.folder, current.name)
                    _flush_directory(current.folder, allow_unsupported=True)
                    # A successful copy or hardlink leaves the private name behind.
                    try:
                        restore_from.unlink()
                    except FileNotFoundError:
                        pass
            except OSError as restore_error:
                retain = True
                error = OSError(f"{error}。原位置无法安全恢复（{current}，{restore_error}）")
        old.retain = new.retain = retain
        if retain:
            raise OSError(f"{error}。请核对原位置 {current} 和新位置 {destination}；"
                          f"恢复记录位于 {old.folder.path} 和 {new.folder.path}。") from error
        raise
    old.retain = new.retain = False


def _existing_ancestor(path: Path) -> Path:
    candidate = Path(path).expanduser().absolute()
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def check_disk_space(
    plan: ScanResult, actions: Mapping[str, Action], backup_dir: Path
) -> Tuple[str, ...]:
    """Return human-readable warnings if any target or backup volume lacks sufficient free space."""
    differences = {item.key: item for item in plan.differences}
    net_by_role = {"left": 0, "right": 0, "backup": 0}
    peak_staging = {"left": 0, "right": 0, "backup": 0}

    for key, action in actions.items():
        item = differences.get(key)
        if item is None or action in (Action.SKIP, Action.ALIGN_RIGHT, Action.ALIGN_LEFT):
            continue
        if action == Action.LEFT_TO_RIGHT and item.left is not None:
            old_size = item.right.size if item.right is not None else 0
            net_by_role["right"] += item.left.size - old_size
            peak_staging["right"] = max(peak_staging["right"], old_size)
            if item.right is not None:
                net_by_role["backup"] += item.right.size
        elif action == Action.RIGHT_TO_LEFT and item.right is not None:
            old_size = item.left.size if item.left is not None else 0
            net_by_role["left"] += item.right.size - old_size
            peak_staging["left"] = max(peak_staging["left"], old_size)
            if item.left is not None:
                net_by_role["backup"] += item.left.size

    role_paths = {
        "left": ("文件夹 ①", plan.left_root),
        "right": ("文件夹 ②", plan.right_root),
        "backup": ("旧版本备份目录", _existing_ancestor(backup_dir)),
    }
    by_device: Dict[object, list[tuple[str, Path, int, int]]] = {}
    for role, (label_name, probe_path) in role_paths.items():
        needed = max(0, net_by_role[role])
        peak = peak_staging[role]
        if needed == 0 and peak == 0:
            continue
        try:
            dev_key: object = probe_path.stat().st_dev or str(probe_path)
        except OSError:
            continue
        by_device.setdefault(dev_key, []).append((label_name, probe_path, needed, peak))

    problems = []
    for entries in by_device.values():
        probe_path = entries[0][1]
        try:
            free = shutil.disk_usage(probe_path).free
        except OSError:
            continue
        total_net = sum(item[2] for item in entries)
        max_peak = max(item[3] for item in entries)
        required = total_net + max_peak
        if required > free:
            labels = "、".join(item[0] for item in entries)
            problems.append(
                f"{labels}所在磁盘剩余空间不足：预计至少需要 {format_size(required)}，当前可用 {format_size(free)}。"
            )
    return tuple(problems)


def apply_sync(
    plan: ScanResult, actions: Mapping[str, Action], backup_dir: Path, progress: _Progress = None,
    *, control: Optional[SyncControl] = None,
) -> SyncResult:
    differences = {item.key: item for item in plan.differences}
    for key, action in actions.items():
        if key not in differences or not isinstance(action, Action):
            raise ValueError(f"无效的同步操作（{key}）")
        if action not in differences[key].allowed_actions:
            raise ValueError(f"该文件不支持选择的同步方向（{differences[key].relative_path}）")
    total = sum(action != Action.SKIP for action in actions.values())
    if not total:
        return SyncResult(0, 0, (), tuple(FileResult(item.key, Outcome.SKIPPED) for item in plan.differences))

    backup_dir = _backup_root(backup_dir, plan.left_root, plan.right_root)
    if control is not None:
        planned_bytes = 0
        for item in plan.differences:
            act = actions.get(item.key, Action.SKIP)
            if act == Action.LEFT_TO_RIGHT and item.left is not None:
                planned_bytes += item.left.size + (item.right.size if item.right is not None else 0)
            elif act == Action.RIGHT_TO_LEFT and item.right is not None:
                planned_bytes += item.right.size + (item.left.size if item.left is not None else 0)
        control.configure(total, planned_bytes)

    copied = backed_up = moved = 0
    attempted = 0
    stopped = False
    errors = []
    files = []
    run = None
    backup_incomplete = False
    dir_cache = _DirectoryNameCache()
    items = plan.differences
    for index, item in enumerate(items):
        action = actions.get(item.key, Action.SKIP)
        if action == Action.SKIP:
            files.append(FileResult(item.key, Outcome.SKIPPED))
            continue
        if control is not None and control.stop_requested:
            stopped = True
            for rest in items[index:]:
                files.append(FileResult(rest.key, Outcome.SKIPPED))
            break

        attempted += 1
        if action in (Action.ALIGN_RIGHT, Action.ALIGN_LEFT):
            if control is not None:
                control.start_file(item.relative_path, 0)
            _inform(progress, f"正在整理位置 {attempted:,}/{total:,} · {item.relative_path}")
            if action == Action.ALIGN_RIGHT:
                outcome, notes = _move_file(
                    plan.right_root, plan._right_id, item.right, item.left._parts,
                    plan.left_root, plan._left_id, item.left, dir_cache=dir_cache,
                )
            else:
                outcome, notes = _move_file(
                    plan.left_root, plan._left_id, item.left, item.right._parts,
                    plan.right_root, plan._right_id, item.right, dir_cache=dir_cache,
                )
            if outcome == Outcome.MOVED:
                moved += 1
            if control is not None:
                control.finish_file()
            files.append(FileResult(item.key, outcome, tuple(notes)))
            errors.extend(f"{item.relative_path}：{note}" for note in notes)
            continue

        _inform(progress, f"正在同步 {attempted:,}/{total:,} · {item.relative_path}")
        if action == Action.LEFT_TO_RIGHT:
            source_root, source_id, source = plan.left_root, plan._left_id, item.left
            target_root, target_id, target, target_side = plan.right_root, plan._right_id, item.right, "right"
        else:
            source_root, source_id, source = plan.right_root, plan._right_id, item.right
            target_root, target_id, target, target_side = plan.left_root, plan._left_id, item.left, "left"

        if control is not None:
            control.start_file(item.relative_path, source.size + (target.size if target is not None else 0))

        outcome = Outcome.FAILED
        notes = []
        aborted_by_user = False
        try:
            target_parts = target._parts if target else source._parts
            with (_pinned_file(source_root, source_id, source._parts) as source_path,
                  _pinned_file(target_root, target_id, target_parts, make_parents=target is None, dir_cache=dir_cache) as destination,
                  _transfer(destination, dir_cache=dir_cache) as transfer):
                if target is None:
                    _check_missing(destination)
                else:
                    _verify(destination, target)
                if control is not None:
                    _staged_copy(source_path, source, transfer.incoming, sync_control=control, allow_stop=True)
                else:
                    _staged_copy(source_path, source, transfer.incoming)
                if target is not None:
                    if run is None:
                        run = _new_run(backup_dir, plan.left_root, plan.right_root)
                    try:
                        if control is not None:
                            _backup(destination, target, run, target_side, dir_cache=dir_cache, sync_control=control)
                        else:
                            _backup(destination, target, run, target_side, dir_cache=dir_cache)
                    except OSError:
                        backup_incomplete = True
                        raise
                    backed_up += 1
                _check_root(source_root, source_id)
                source_path.folder.check()
                if _signature(source_path.lstat()) != source._signature:
                    raise OSError(f"源文件已更改，请重新扫描（{source_path}）")
                _check_root(target_root, target_id)
                destination.folder.check()
                if target is not None:
                    _check_stat(destination, target)
                if target is None:
                    dir_cache.check_fresh(destination.folder)
                transfer.publish(target)
                if target is None:
                    dir_cache.record(destination.folder, destination.name)
                copied += 1
                outcome = Outcome.COPIED
                transfer.finish(target)
        except SyncStopped:
            aborted_by_user = True
            if control is not None:
                control.discard_current_file()
        except OSError as error:
            if control is not None:
                control.discard_current_file()
            notes.append(str(error))

        if aborted_by_user:
            stopped = True
            for rest in items[index:]:
                files.append(FileResult(rest.key, Outcome.SKIPPED))
            break

        if control is not None:
            control.finish_file()
        files.append(FileResult(item.key, outcome, tuple(notes)))
        errors.extend(f"{item.relative_path}：{note}" for note in notes)

    if run is not None:
        try:
            if backup_incomplete or _has_temp_entries(run):
                errors.append(f"旧版本备份批次存在未完成或待核对的写入记录，未标记完成且不会被自动清理（{run}）")
            else:
                marker = run / ".complete"
                with marker.open("xb") as handle:
                    os.fsync(handle.fileno())
                _cleanup_macos_appledouble_path(marker)
                _flush_directory(run, allow_unsupported=True)
        except OSError as error:
            errors.append(f"无法标记旧版本归档已完成（{run}，{error}）")
    return SyncResult(copied, backed_up, tuple(errors), tuple(files), moved=moved, stopped=stopped)
