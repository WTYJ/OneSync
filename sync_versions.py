"""Open, inspect, restore, and trash completed local version backup batches."""

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from typing import Optional
import uuid
from uuid import UUID

from app_runtime import APP_DATA_DIR, PACKAGED_RUN


VERSIONS_DIR = (APP_DATA_DIR if PACKAGED_RUN else Path(__file__).resolve().parent) / "同步旧版本"
_MANIFEST = "清单.jsonl"
_TEMP_PREFIX = ".__oneclicksync-"
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_CLOUD_UNHYDRATED_ATTRS = 0x00001000 | 0x00040000 | 0x00400000
_IO_REPARSE_TAG_DEDUP = 0x80000013
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106


@dataclass(frozen=True)
class BackupEntry:
    batch_name: str
    batch_dir: Path
    created_at: str
    side: str
    relative_path: str
    source_path: Path
    backup_file: Path
    size: int
    modified_ns: int
    sha256: str
    complete: bool


def _is_benign_reparse_tag(tag: int) -> bool:
    if tag == 0 or (tag & 0x20000000):
        return False
    return (tag & 0xFFFF0000) == 0x90000000 or tag == _IO_REPARSE_TAG_DEDUP


def _is_link(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    if not (attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return False
    if attrs & _CLOUD_UNHYDRATED_ATTRS:
        return True
    return not _is_benign_reparse_tag(getattr(info, "st_reparse_tag", 0))


def _batch_needs_review(folder: Path) -> bool:
    """Return True if a backup batch contains recovery/temp files or unreadable links."""
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.name.translate(_ASCII_LOWER).startswith(_TEMP_PREFIX):
                        return True
                    info = entry.stat(follow_symlinks=False)
                    if _is_link(info):
                        return True
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
        except OSError:
            return True
    return False


def _check_directory(path: Path) -> None:
    info = path.lstat()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"文件夹不可用或是链接：{path}")


def open_local_folder(folder: Path) -> None:
    """Show `folder` in Finder or File Explorer."""
    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    _check_directory(target)
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", str(target)], check=True)
    elif os.name == "nt":
        os.startfile(str(target))
    else:
        raise OSError("当前系统无法打开该文件夹。")


def open_versions_folder(versions_dir: Path = VERSIONS_DIR) -> None:
    """Show app-local copies in Finder or File Explorer."""
    target = Path(versions_dir)
    target.mkdir(parents=True, exist_ok=True)
    info = target.lstat()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"旧版本目录不是普通文件夹：{target}")
    open_local_folder(target)


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def list_backup_entries(versions_dir: Path = VERSIONS_DIR) -> tuple[BackupEntry, ...]:
    """Return all valid backed-up files recorded across `run-*` batches (newest first)."""
    target = Path(versions_dir)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return ()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        return ()

    items: list[BackupEntry] = []
    for batch in sorted(target.glob("run-*"), reverse=True):
        try:
            b_info = batch.lstat()
            if _is_link(b_info) or not stat.S_ISDIR(b_info.st_mode):
                continue
            resolved_batch = batch.resolve()
            complete_path = batch / ".complete"
            is_complete = False
            try:
                m_info = complete_path.lstat()
                is_complete = not _is_link(m_info) and stat.S_ISREG(m_info.st_mode)
            except FileNotFoundError:
                pass
            manifest = batch / _MANIFEST
            mf_info = manifest.lstat()
            if _is_link(mf_info) or not stat.S_ISREG(mf_info.st_mode):
                continue
            lines = manifest.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        created_at = ""
        for raw in lines:
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            rec_type = record.get("type")
            if rec_type == "run":
                raw_ts = str(record.get("created_at") or "")
                created_at = raw_ts.replace("T", " ").rstrip("Z")
                continue
            if rec_type != "file":
                continue
            backup_rel = str(record.get("backup_path") or "")
            rel_path = str(record.get("relative_path") or "")
            src_raw = str(record.get("source_path") or "")
            side = str(record.get("side") or "")
            if not backup_rel or not rel_path or not src_raw:
                continue
            candidate = (batch / backup_rel).resolve()
            if not candidate.is_relative_to(resolved_batch):
                continue
            try:
                f_info = candidate.lstat()
            except OSError:
                continue
            if _is_link(f_info) or not stat.S_ISREG(f_info.st_mode):
                continue
            size = int(record.get("size", f_info.st_size))
            modified_ns = int(record.get("modified_ns", f_info.st_mtime_ns))
            sha256 = str(record.get("sha256") or "").lower()
            items.append(
                BackupEntry(
                    batch_name=batch.name,
                    batch_dir=batch,
                    created_at=created_at or batch.name.removeprefix("run-")[:15],
                    side=side,
                    relative_path=rel_path,
                    source_path=Path(src_raw),
                    backup_file=candidate,
                    size=size,
                    modified_ns=modified_ns,
                    sha256=sha256,
                    complete=is_complete,
                )
            )
    return tuple(items)


def _archive_replaced_file(existing: Path, entry: BackupEntry, versions_dir: Path) -> Path:
    """Save the current file at `existing` into a new backup batch before restoring over it."""
    versions_dir.mkdir(parents=True, exist_ok=True)
    _check_directory(versions_dir)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    run_dir = versions_dir / f"run-{stamp}-{uuid.uuid4().hex}"
    side = entry.side if entry.side in ("left", "right") else "restored"
    saved_path = run_dir / side / entry.relative_path
    saved_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(existing, saved_path)
    info = existing.lstat()
    digest = _sha256_path(saved_path)
    manifest = run_dir / _MANIFEST
    header = {
        "type": "run",
        "version": 1,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "left_root": str(existing.parent),
        "right_root": str(existing.parent),
    }
    record = {
        "type": "file",
        "side": side,
        "relative_path": entry.relative_path,
        "source_path": str(existing),
        "backup_path": f"{side}/{entry.relative_path}",
        "size": info.st_size,
        "modified_ns": info.st_mtime_ns,
        "sha256": digest,
    }
    manifest.write_text(
        json.dumps(header, ensure_ascii=False) + "\n" + json.dumps(record, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (run_dir / ".complete").write_bytes(b"")
    return saved_path


def restore_backup_entry(
    entry: BackupEntry, target_path: Optional[Path] = None, *, versions_dir: Optional[Path] = None
) -> Optional[Path]:
    """Verify `entry` by SHA-256 and atomically restore it, archiving any differing file at target."""
    src_info = entry.backup_file.lstat()
    if _is_link(src_info) or not stat.S_ISREG(src_info.st_mode):
        raise OSError(f"备份文件不可用或是链接：{entry.backup_file}")
    actual_sha = _sha256_path(entry.backup_file)
    if entry.sha256 and actual_sha != entry.sha256.lower():
        raise ValueError(f"备份文件 SHA-256 校验不匹配，已中止还原：{entry.backup_file}")

    destination = Path(target_path) if target_path is not None else entry.source_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    _check_directory(destination.parent)

    archived_current: Optional[Path] = None
    try:
        dst_info = destination.lstat()
    except FileNotFoundError:
        dst_info = None

    if dst_info is not None:
        if _is_link(dst_info) or not stat.S_ISREG(dst_info.st_mode):
            raise OSError(f"目标路径是文件夹或符号链接，无法覆盖：{destination}")
        if dst_info.st_size == src_info.st_size and _sha256_path(destination) == actual_sha:
            os.utime(destination, ns=(entry.modified_ns, entry.modified_ns))
            return None
        backup_root = Path(versions_dir) if versions_dir is not None else entry.batch_dir.parent
        archived_current = _archive_replaced_file(destination, entry, backup_root)

    tmp_path = None
    try:
        with NamedTemporaryFile(prefix=".onesync-restore-", dir=destination.parent, delete=False) as tmp:
            tmp_path = Path(tmp.name)
            with entry.backup_file.open("rb") as src_handle:
                shutil.copyfileobj(src_handle, tmp, length=1024 * 1024)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.utime(tmp_path, ns=(entry.modified_ns, entry.modified_ns))
        if _sha256_path(tmp_path) != actual_sha:
            raise OSError("还原临时副本校验失败。")
        os.replace(tmp_path, destination)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return archived_current


def move_versions_to_trash(versions_dir: Path = VERSIONS_DIR, *, owner_hwnd: int = 0) -> int:
    """Move only completed backup batches. A failed move has no deletion fallback."""
    target = Path(versions_dir)
    try:
        info = target.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError(f"旧版本目录不是普通文件夹：{target}")
    except FileNotFoundError:
        return 0

    if sys.platform == "darwin":
        session_ctx = _mac_trash_session()
    elif os.name == "nt":
        session_ctx = _windows_trash_session(owner_hwnd) if owner_hwnd else _windows_trash_session()
    else:
        raise OSError("当前系统不支持移入废纸篓。")

    candidates = sorted(target.glob("run-*"))
    if not candidates:
        return 0

    moved = 0
    with session_ctx as move_item:
        for folder in candidates:
            try:
                t_info = target.lstat()
                if _is_link(t_info) or not stat.S_ISDIR(t_info.st_mode):
                    raise OSError(f"旧版本目录不是普通文件夹：{target}")
                info = folder.lstat()
                if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                    continue
                marker = (folder / ".complete").lstat()
                if _is_link(marker) or not stat.S_ISREG(marker.st_mode):
                    continue
                if _batch_needs_review(folder):
                    continue
                move_item(folder)
                moved += 1
            except FileNotFoundError:
                continue
            except OSError as error:
                raise OSError(f"已移入废纸篓或回收站 {moved} 批。处理 {folder.name} 时失败：{error}") from error
    return moved


@contextmanager
def _mac_trash_session():
    # Use Foundation's trash operation once per batch so macOS handles recovery and collisions.
    foundation = ctypes.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    pointer = ctypes.c_void_p
    send_address = ctypes.cast(objc.objc_msgSend, pointer).value

    def send(receiver, selector, result_type=pointer, types=(), args=()):
        method = ctypes.CFUNCTYPE(result_type, pointer, pointer, *types)(send_address)
        return method(receiver, objc.sel_registerName(selector), *args)

    ns_pool = objc.objc_getClass(b"NSAutoreleasePool")
    ns_string = objc.objc_getClass(b"NSString")
    ns_url = objc.objc_getClass(b"NSURL")
    manager = send(objc.objc_getClass(b"NSFileManager"), b"defaultManager")

    def move_item(path: Path) -> None:
        pool = send(ns_pool, b"new")
        try:
            name = send(
                ns_string, b"stringWithUTF8String:",
                types=(ctypes.c_char_p,), args=(os.fsencode(path),),
            )
            if not name:
                raise OSError("路径无法转换为 macOS 文件名。")
            url = send(ns_url, b"fileURLWithPath:", types=(pointer,), args=(name,))
            error = pointer()
            success = send(
                manager, b"trashItemAtURL:resultingItemURL:error:", ctypes.c_bool,
                types=(pointer, pointer, ctypes.POINTER(pointer)), args=(url, None, ctypes.byref(error)),
            )
            if not success:
                description = send(error, b"localizedDescription") if error.value else None
                detail = send(description, b"UTF8String", ctypes.c_char_p) if description else None
                raise OSError(detail.decode("utf-8", "replace") if detail else "无法移入废纸篓。")
        finally:
            send(pool, b"drain", None)

    try:
        yield move_item
    finally:
        # Keep the framework loaded through the last Objective-C message.
        del foundation


@contextmanager
def _windows_trash_session(owner_hwnd: int = 0):
    # Batch all queued folders into a single IFileOperation recycle transaction on Windows 8+.
    from ctypes import wintypes

    pointer = ctypes.c_void_p
    hresult = ctypes.c_long
    guid = ctypes.c_ubyte * 16
    operation_class = guid.from_buffer_copy(UUID("3ad05575-8857-4850-9277-11b85bdb8e09").bytes_le)
    operation_iid = guid.from_buffer_copy(UUID("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8").bytes_le)
    shell_item_iid = guid.from_buffer_copy(UUID("43826d1e-e718-42ee-bc55-a1e261c37bfe").bytes_le)
    ole = ctypes.WinDLL("ole32")
    shell = ctypes.WinDLL("shell32")

    def call(obj, index, result_type, argument_types, *args):
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(pointer))).contents
        return ctypes.WINFUNCTYPE(result_type, pointer, *argument_types)(vtable[index])(obj, *args)

    def check(status: int, operation_label: str) -> None:
        if status < 0:
            raise OSError(f"{operation_label}失败（0x{status & 0xffffffff:08X}）。")

    ole.CoInitializeEx.argtypes = [pointer, wintypes.DWORD]
    ole.CoInitializeEx.restype = hresult
    ole.CoCreateInstance.argtypes = [
        ctypes.POINTER(guid), pointer, wintypes.DWORD, ctypes.POINTER(guid), ctypes.POINTER(pointer)
    ]
    ole.CoCreateInstance.restype = hresult
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    shell.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR, pointer, ctypes.POINTER(guid), ctypes.POINTER(pointer)
    ]
    shell.SHCreateItemFromParsingName.restype = hresult

    init_status = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    should_uninit = init_status >= 0
    if init_status < 0 and init_status != _RPC_E_CHANGED_MODE:
        check(init_status, "连接 Windows 文件管理器")

    operation = pointer()
    queued: list[Path] = []
    try:
        check(
            ole.CoCreateInstance(
                ctypes.byref(operation_class), None, 1,
                ctypes.byref(operation_iid), ctypes.byref(operation),
            ),
            "创建回收站操作",
        )
        # FOFX_RECYCLEONDELETE | FOFX_ADDUNDORECORD | FOF_NOCONFIRMATION | FOF_WANTNUKEWARNING.
        flags = 0x00080000 | 0x20000000 | 0x0010 | 0x4000
        check(call(operation, 5, hresult, (wintypes.DWORD,), flags), "设置回收站操作")
        if owner_hwnd:
            call(operation, 6, hresult, (wintypes.HWND,), wintypes.HWND(owner_hwnd))

        def move_item(path: Path) -> None:
            item = pointer()
            try:
                check(
                    shell.SHCreateItemFromParsingName(
                        str(path), None, ctypes.byref(shell_item_iid), ctypes.byref(item)
                    ),
                    "获取旧版本目录",
                )
                check(call(operation, 18, hresult, (pointer, pointer), item, None), "加入回收站操作")
                queued.append(path)
            finally:
                if item:
                    call(item, 2, wintypes.ULONG, ())  # IUnknown.Release

        yield move_item

        if queued:
            check(call(operation, 21, hresult, ()), "执行回收站操作")
            aborted = wintypes.BOOL()
            check(
                call(operation, 22, hresult, (ctypes.POINTER(wintypes.BOOL),), ctypes.byref(aborted)),
                "检查回收站结果",
            )
            if aborted.value or any(path.exists() for path in queued):
                raise OSError("移动到回收站的操作已取消或未完成。")
    finally:
        if operation:
            call(operation, 2, wintypes.ULONG, ())
        if should_uninit:
            ole.CoUninitialize()
