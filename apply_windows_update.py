"""Apply a code-only update to an existing Windows portable installation."""

import ctypes
import hashlib
import os
import stat
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile


LAUNCHER_NAME = "一键同步.exe"
LEGACY_LAUNCHER_NAME = "启动一键同步.cmd"
SUPPORTED_LAUNCHERS = (LAUNCHER_NAME, LEGACY_LAUNCHER_NAME)
ENTRY_NAME = "sync_qt.py"
REQUIRED_PROGRAM_FILES = {ENTRY_NAME, "app_runtime.py"}
APP_FILES = (
    "app_runtime.py", "app_updater.py", "apply_windows_update.py", "qt_dialogs.py",
    "qt_diff.py", "qt_folders.py", "qt_style.py", "scan_progress.py",
    "sync_engine.py", ENTRY_NAME, "sync_versions.py",
)
_CLOUD_UNHYDRATED_ATTRS = 0x00001000 | 0x00040000 | 0x00400000
_IO_REPARSE_TAG_DEDUP = 0x80000013


def _is_benign_reparse_tag(tag: int) -> bool:
    if tag == 0 or (tag & 0x20000000):
        return False
    return (tag & 0xFFFF0000) == 0x90000000 or tag == _IO_REPARSE_TAG_DEDUP


def _plain(path: Path, mode) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not mode(info.st_mode):
        return False
    attrs = getattr(info, "st_file_attributes", 0)
    if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        if (attrs & _CLOUD_UNHYDRATED_ATTRS) or not _is_benign_reparse_tag(getattr(info, "st_reparse_tag", 0)):
            return False
    return True


def has_portable_runtime(root: Path) -> bool:
    """Return True if `root` contains a valid plain `app/` and embedded `runtime/`."""
    app = root / "app"
    runtime = root / "runtime"
    if not (
        _plain(app, stat.S_ISDIR)
        and _plain(app / ENTRY_NAME, stat.S_ISREG)
        and _plain(runtime, stat.S_ISDIR)
        and _plain(runtime / "python.exe", stat.S_ISREG)
    ):
        return False
    pythonw = runtime / "pythonw.exe"
    if os.path.lexists(pythonw) and not _plain(pythonw, stat.S_ISREG):
        return False
    try:
        return any(_plain(pth, stat.S_ISREG) for pth in runtime.glob("python*._pth"))
    except OSError:
        return False


def parse_program_archive(data: bytes, *, strict_manifest: bool = False) -> dict[str, bytes]:
    """Validate and syntax-check a `program.zip` byte payload."""
    with ZipFile(BytesIO(data), "r") as archive:
        names = archive.namelist()
        if not names or len(names) != len(set(names)):
            raise ValueError("更新包程序文件列表异常。")
        if strict_manifest and set(names) != set(APP_FILES):
            raise ValueError("更新包的程序文件不完整。请重新解压更新包。")
        files: dict[str, bytes] = {}
        for name in names:
            if "/" in name or "\\" in name or not name.endswith(".py") or name in (".", ".."):
                raise ValueError(f"更新包包含不受支持的条目：{name}")
            source = archive.read(name)
            compile(source, name, "exec")
            files[name] = source
        if not REQUIRED_PROGRAM_FILES.issubset(files):
            raise ValueError("更新包缺少核心入口文件。")
    return files


def install_program_payload(
    launcher: Path, payload: bytes, files: dict[str, bytes], *, unsupported_message: str
) -> None:
    """Atomically stage `files` into `app/.releases/<sha256>` and switch `app/sync_qt.py`."""
    root = launcher.parent
    app = root / "app"
    entry = app / ENTRY_NAME
    if (
        launcher.name.casefold() not in tuple(name.casefold() for name in SUPPORTED_LAUNCHERS)
        or not _plain(launcher, stat.S_ISREG)
        or not has_portable_runtime(root)
    ):
        raise ValueError(unsupported_message)

    release_id = hashlib.sha256(payload).hexdigest()
    releases = app / ".releases"
    releases.mkdir(exist_ok=True)
    if not _plain(releases, stat.S_ISDIR):
        raise OSError("程序版本目录被替换或不是普通文件夹。")
    release = releases / release_id

    with TemporaryDirectory(prefix=".update-", dir=releases) as directory:
        staged = Path(directory)
        next_release = staged / "release"
        next_release.mkdir()
        for name, source in files.items():
            (next_release / name).write_bytes(source)
        if not os.path.lexists(release):
            try:
                next_release.rename(release)
            except OSError:
                if not os.path.lexists(release):
                    raise
        if not _plain(release, stat.S_ISDIR) or any(
            not _plain(release / name, stat.S_ISREG) or (release / name).read_bytes() != source
            for name, source in files.items()
        ):
            raise OSError("已有的程序版本不完整。请使用完整免安装测试包。")

        # Isolate sys.path from stale modules in app/ before running the verified release entry.
        next_entry = staged / ENTRY_NAME
        next_entry.write_text(
            "from pathlib import Path\nimport runpy\nimport sys\n\n"
            "def _same_dir(entry, target):\n"
            "    try:\n"
            "        return Path(entry).resolve() == target\n"
            "    except OSError:\n"
            "        return False\n\n"
            "app_dir = Path(__file__).resolve().parent\n"
            f"release = app_dir / '.releases' / {release_id!r}\n"
            "sys.path[:] = [p for p in sys.path if not _same_dir(p, app_dir)]\n"
            "sys.path.insert(0, str(release))\n"
            f"runpy.run_path(str(release / {ENTRY_NAME!r}), run_name='__main__')\n",
            encoding="utf-8",
        )
        os.replace(next_entry, entry)


def apply_update(launcher: Path, payload: Path) -> None:
    unsupported = "所选位置没有受支持的免安装版。请将完整免安装测试包解压到新文件夹后启动。"
    if (
        launcher.name.casefold() not in tuple(name.casefold() for name in SUPPORTED_LAUNCHERS)
        or not _plain(launcher, stat.S_ISREG)
        or not has_portable_runtime(launcher.parent)
    ):
        raise ValueError(unsupported)
    data = payload.read_bytes()
    files = parse_program_archive(data, strict_manifest=True)
    install_program_payload(launcher, data, files, unsupported_message=unsupported)


def main() -> int:
    try:
        launcher = Path(sys.argv[1])
        apply_update(launcher, Path(__file__).with_name("program.zip"))
    except (OSError, ValueError, SyntaxError, BadZipFile) as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), "一键同步更新未完成", 0x10)
        return 1
    ctypes.windll.user32.MessageBoxW(None, f"更新完成。请双击原来的 {launcher.name} 打开软件。", "一键同步", 0x40)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
