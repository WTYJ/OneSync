"""Writable application paths and diagnostics shared by source and packaged runs."""

from datetime import datetime
import logging
import os
from pathlib import Path
import stat
import sys
from typing import Optional


APP_NAME = "一键同步"
APP_VERSION = "1.8.0"
APP_REPO = "WTYJ/OneSync"
APP_REPO_URL = f"https://github.com/{APP_REPO}"
APP_RELEASES_URL = f"{APP_REPO_URL}/releases"
PACKAGED_RUN = getattr(sys, "frozen", False) or os.environ.get("ONESYNC_PORTABLE") == "1"


def runtime_mode_label() -> str:
    if getattr(sys, "frozen", False):
        return "macOS 应用包" if sys.platform == "darwin" else "Windows 独立版"
    if os.environ.get("ONESYNC_PORTABLE") == "1":
        return "Windows 免安装版"
    return "源码运行"


def format_size(size: Optional[int]) -> str:
    if size is None:
        return "大小未知"
    if size < 1024:
        return f"{size:,} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB"):
        value /= 1024.0
        if value < 1024.0 or unit == "EB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} EB"


if sys.platform == "darwin":
    APP_DATA_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
elif os.name == "nt":
    APP_DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
else:
    APP_DATA_DIR = Path.home() / ".local" / "share" / APP_NAME

SETTINGS_FILE = APP_DATA_DIR / "settings.json"
LOG_DIR = APP_DATA_DIR / "日志"
LOG_FILE = LOG_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.log"
MAX_LOG_FILES = 30
LOG = logging.getLogger("one_sync")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False
_LOGGING_CONFIGURED = False


def prune_old_logs(log_dir: Path = LOG_DIR, *, keep: int = MAX_LOG_FILES, preserve: Path = LOG_FILE) -> int:
    """Remove older plain `.log` files in `log_dir` beyond the `keep` newest sessions."""
    if keep < 1:
        return 0
    try:
        entries = []
        with os.scandir(log_dir) as it:
            for entry in it:
                if not entry.name.endswith(".log"):
                    continue
                path = Path(entry.path)
                if path == preserve:
                    continue
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    continue
                entries.append((info.st_mtime_ns, entry.name, path))
    except OSError:
        return 0

    entries.sort(reverse=True)
    limit = max(0, keep - 1)
    removed = 0
    for _, _, old_path in entries[limit:]:
        try:
            old_path.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def configure_logging():
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED:
        return
    _LOGGING_CONFIGURED = True
    LOG.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", datefmt="%H:%M:%S")
    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(formatter)
        LOG.addHandler(console)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        prune_old_logs(LOG_FILE.parent, keep=MAX_LOG_FILES, preserve=LOG_FILE)
        log_file = logging.FileHandler(LOG_FILE, encoding="utf-8", errors="backslashreplace")
    except OSError as error:
        LOG.warning("无法创建运行日志 · %s", error)
    else:
        log_file.setFormatter(formatter)
        LOG.addHandler(log_file)
