"""Writable application paths and diagnostics shared by source and packaged runs."""

from datetime import datetime
import logging
import os
from pathlib import Path
import sys


APP_NAME = "一键同步"
APP_VERSION = "1.3.1"
PACKAGED_RUN = getattr(sys, "frozen", False) or os.environ.get("ONESYNC_PORTABLE") == "1"
if sys.platform == "darwin":
    APP_DATA_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
elif os.name == "nt":
    APP_DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
else:
    APP_DATA_DIR = Path.home() / ".local" / "share" / APP_NAME

SETTINGS_FILE = APP_DATA_DIR / "settings.json"
LOG_FILE = APP_DATA_DIR / "日志" / f"{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.log"
LOG = logging.getLogger("one_sync")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False
_LOGGING_CONFIGURED = False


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
        log_file = logging.FileHandler(LOG_FILE, encoding="utf-8", errors="backslashreplace")
    except OSError as error:
        LOG.warning("无法创建运行日志 · %s", error)
    else:
        log_file.setFormatter(formatter)
        LOG.addHandler(log_file)
