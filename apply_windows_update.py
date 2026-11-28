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
APP_FILES = (
    "app_runtime.py", "app_updater.py", "qt_diff.py", "qt_folders.py", "qt_style.py",
    "scan_progress.py", "sync_engine.py", ENTRY_NAME, "sync_versions.py",
)


def _plain(path: Path, mode) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return mode(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _read_release(data: bytes) -> dict[str, bytes]:
    with ZipFile(BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) != len(APP_FILES) or set(names) != set(APP_FILES):
            raise ValueError("更新包的程序文件不完整。请重新解压更新包。")
        files = {name: archive.read(name) for name in names}
    for name, source in files.items():
        compile(source, name, "exec")
    return files


def apply_update(launcher: Path, payload: Path) -> None:
    root = launcher.parent
    app, runtime = root / "app", root / "runtime"
    entry = app / ENTRY_NAME
    if (launcher.name.casefold() not in tuple(name.casefold() for name in SUPPORTED_LAUNCHERS)
            or not _plain(launcher, stat.S_ISREG)
            or not _plain(app, stat.S_ISDIR) or not _plain(entry, stat.S_ISREG)
            or not _plain(runtime, stat.S_ISDIR) or not _plain(runtime / "python.exe", stat.S_ISREG)
            or not _plain(runtime / "python313._pth", stat.S_ISREG)):
        raise ValueError("所选位置没有受支持的免安装版。请将完整免安装测试包解压到新文件夹后启动。")

    data = payload.read_bytes()
    files = _read_release(data)
    release_id = hashlib.sha256(data).hexdigest()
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

        # Commit one entry file after the complete release is in place. Existing runtime and user files stay in place.
        next_entry = staged / ENTRY_NAME
        next_entry.write_text(
            "from pathlib import Path\nimport runpy\nimport sys\n\n"
            f"release = Path(__file__).resolve().parent / '.releases' / {release_id!r}\n"
            "sys.path.insert(0, str(release))\n"
            f"runpy.run_path(str(release / {ENTRY_NAME!r}), run_name='__main__')\n",
            encoding="utf-8",
        )
        os.replace(next_entry, entry)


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
