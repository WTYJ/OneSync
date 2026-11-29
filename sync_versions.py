"""Open local version backups and move completed batches to the system trash."""

from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import UUID

from app_runtime import APP_DATA_DIR, PACKAGED_RUN


VERSIONS_DIR = (APP_DATA_DIR if PACKAGED_RUN else Path(__file__).resolve().parent) / "同步旧版本"
_TEMP_PREFIX = ".__oneclicksync-"
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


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


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _check_directory(path: Path) -> None:
    info = path.lstat()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"旧版本目录不是普通文件夹：{path}")


def open_versions_folder(versions_dir: Path = VERSIONS_DIR) -> None:
    """Show app-local copies in Finder or File Explorer."""
    target = Path(versions_dir)
    target.mkdir(parents=True, exist_ok=True)
    _check_directory(target)
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", str(target)], check=True)
    elif os.name == "nt":
        os.startfile(str(target))
    else:
        raise OSError("当前系统无法打开旧版本文件夹。")


def move_versions_to_trash(versions_dir: Path = VERSIONS_DIR) -> int:
    """Move only completed backup batches. A failed move has no deletion fallback."""
    target = Path(versions_dir)
    try:
        _check_directory(target)
    except FileNotFoundError:
        return 0

    if sys.platform == "darwin":
        session = _mac_trash_session
    elif os.name == "nt":
        session = _windows_trash_session
    else:
        raise OSError("当前系统不支持移入废纸篓。")

    candidates = sorted(target.glob("run-*"))
    if not candidates:
        return 0

    moved = 0
    with session() as move_item:
        for folder in candidates:
            try:
                _check_directory(target)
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
def _windows_trash_session():
    # IFileOperation provides an explicit recycle-on-delete flag on Windows 8+.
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

    def check(status: int, operation: str) -> None:
        if status < 0:
            raise OSError(f"{operation}失败（0x{status & 0xffffffff:08X}）。")

    ole.CoInitializeEx.argtypes = [pointer, wintypes.DWORD]
    ole.CoInitializeEx.restype = hresult
    ole.CoCreateInstance.argtypes = [ctypes.POINTER(guid), pointer, wintypes.DWORD, ctypes.POINTER(guid), ctypes.POINTER(pointer)]
    ole.CoCreateInstance.restype = hresult
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    shell.SHCreateItemFromParsingName.argtypes = [wintypes.LPCWSTR, pointer, ctypes.POINTER(guid), ctypes.POINTER(pointer)]
    shell.SHCreateItemFromParsingName.restype = hresult

    init_status = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    check(init_status, "连接 Windows 文件管理器")

    def move_item(path: Path) -> None:
        operation, item = pointer(), pointer()
        try:
            check(
                ole.CoCreateInstance(
                    ctypes.byref(operation_class), None, 1,
                    ctypes.byref(operation_iid), ctypes.byref(operation),
                ),
                "创建回收站操作",
            )
            check(
                shell.SHCreateItemFromParsingName(str(path), None, ctypes.byref(shell_item_iid), ctypes.byref(item)),
                "获取旧版本目录",
            )
            # FOFX_RECYCLEONDELETE | FOFX_ADDUNDORECORD | FOF_WANTNUKEWARNING.
            flags = 0x00080000 | 0x20000000 | 0x4000
            check(call(operation, 5, hresult, (wintypes.DWORD,), flags), "设置回收站操作")
            check(call(operation, 18, hresult, (pointer, pointer), item, None), "加入回收站操作")
            check(call(operation, 21, hresult, ()), "执行回收站操作")
            aborted = wintypes.BOOL()
            check(call(operation, 22, hresult, (ctypes.POINTER(wintypes.BOOL),), ctypes.byref(aborted)), "检查回收站结果")
            if aborted.value or path.exists():
                raise OSError("移动到回收站的操作已取消或失败。")
        finally:
            for obj in (item, operation):
                if obj:
                    call(obj, 2, wintypes.ULONG, ())  # IUnknown.Release

    try:
        yield move_item
    finally:
        ole.CoUninitialize()
