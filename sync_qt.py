"""Qt desktop interface for comparing and syncing two folders."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import QObject, QPoint, QRect, QSignalBlocker, QSize, QSortFilterProxyModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
    QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSplitter, QSplitterHandle, QStackedWidget,
    QVBoxLayout, QWidget,
)

from app_runtime import (
    APP_NAME, APP_RELEASES_URL, APP_REPO, APP_REPO_URL, APP_VERSION, LOG, LOG_FILE,
    configure_logging, runtime_mode_label,
)
from app_updater import (
    UpdateCancelled, apply_windows_portable_update, default_download_dir, download_asset,
    fetch_latest_release, find_portable_launcher, format_release_notes, format_size,
    is_newer_version, reveal_in_file_manager, select_asset,
)
from qt_diff import (
    ActionDelegate, DifferenceDelegate, DifferenceModel, DiffTableView, INCLUDE_COLUMN, SORT_ROLE, SyncCheckDelegate,
)
from qt_folders import FolderTree, in_folder
from qt_style import (
    ButtonFocusFilter, FilterTab, RoundedDialog, RoundedMenu, T,
    app_icon_pixmap, apply_theme, interface_icon, load_theme_mode, repolish, save_theme_mode,
)
from scan_progress import ScanControl
from sync_engine import Action, Outcome, apply_sync, scan
from sync_versions import VERSIONS_DIR, move_versions_to_trash, open_versions_folder


PLAN_FILTERS = (
    ("全部差异", "all", ""),
    ("待确认", "pending", "AMBER"),
    ("仅在 ①", "left", "ACCENT"),
    ("仅在 ②", "right", "SIDE2"),
    ("版本不同", "both", "#6366F1"),
    ("位置不同", "relocated", "VIOLET"),
)
RESULT_FILTERS = (
    ("全部结果", "all", ""),
    ("已同步", "copied", "EMERALD"),
    ("已跳过", "skipped", "SUBTLE_TEXT"),
    ("需要处理", "review", "ROSE"),
)
THEME_OPTIONS = (
    ("system", "跟随系统", "monitor"),
    ("light", "浅色模式", "sun"),
    ("dark", "深色模式", "moon"),
)


def label(text="", role=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    return widget


def button(text, callback, role="", icon="", color="", icon_size=15):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if role:
        widget.setProperty("role", role)
    if icon:
        widget.setIcon(interface_icon(icon, icon_size, color or T.INK_SECONDARY))
        widget.setIconSize(QSize(icon_size, icon_size))
    widget.clicked.connect(callback)
    return widget


def _scan_duration(seconds):
    if seconds is None:
        return "正在估算剩余时间"
    if seconds == 0:
        return "即将完成"
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"预计剩余 {hours} 小时 {minutes:02d} 分钟"
    if minutes:
        return f"预计剩余 {minutes} 分 {seconds:02d} 秒"
    return f"预计剩余 {seconds} 秒"


class SingleLineLabel(QLabel):
    def __init__(self, text="", role="path", elide=Qt.TextElideMode.ElideMiddle):
        super().__init__()
        self.full_text = ""
        self._elide = elide
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.set_full_text(text)

    def set_full_text(self, text):
        self.full_text = text.replace("\n", " ").replace("\r", " ")
        self.setToolTip(text)
        self.setAccessibleName(text)
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self.full_text, self._elide, max(0, self.width())))


class CompactElidedLabel(QLabel):
    """Single-line label that hugs short text tightly and elides gracefully when capped."""

    def __init__(self, role="heading", max_width=240):
        super().__init__()
        self.full_text = ""
        self._cap = max_width
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", role)
        self.setMaximumWidth(max_width)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_full_text(self, text, tooltip=None):
        self.full_text = text.replace("\n", " ").replace("\r", " ")
        self.setToolTip(tooltip or text)
        self.setAccessibleName(text)
        self.updateGeometry()
        self._fit()

    def sizeHint(self):
        base = super().sizeHint()
        natural = self.fontMetrics().horizontalAdvance(self.full_text) + 2
        return QSize(min(natural, self._cap), base.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        limit = min(self._cap, max(0, self.width())) if self.width() > 0 else self._cap
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideMiddle, limit))


class _HairlineHandle(QSplitterHandle):
    """Crisp 1px divider seamlessly joining the subtle tree pane and table surface."""

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._hovered = False

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            mid = self.width() // 2
            painter.fillRect(QRect(0, 0, mid, self.height()), QColor(T.BG_SUBTLE))
            painter.fillRect(QRect(mid + 1, 0, self.width() - mid - 1, self.height()), QColor(T.BG_SURFACE))
            painter.fillRect(QRect(mid, 0, 1, self.height()), QColor(T.BORDER_STRONG if self._hovered else T.BORDER_SUBTLE))


class HairlineSplitter(QSplitter):
    def createHandle(self):
        return _HairlineHandle(self.orientation(), self)


class FolderCard(QFrame):
    changed = Signal()

    def __init__(self, side_number, title):
        super().__init__()
        self.folder = None
        self.display_name = title
        self.title = title
        self.side_number = side_number
        self.setAcceptDrops(True)
        self.setProperty("role", "folderCard")
        self.setProperty("hovered", False)
        self.setProperty("dragOver", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(12)

        self.icon_label = label()
        self.icon_label.setFixedSize(38, 38)
        layout.addWidget(self.icon_label)

        stack = QVBoxLayout()
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(3)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)
        side_mark = "①" if side_number == 1 else "②"
        badge = label(side_mark, f"sideBadge{side_number}")
        badge.setFixedHeight(18)
        title_row.addWidget(badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.heading = SingleLineLabel("未选择文件夹", "heading", elide=Qt.TextElideMode.ElideRight)
        title_row.addWidget(self.heading, 1)
        stack.addLayout(title_row)

        self.path_label = SingleLineLabel("点击选择，或拖入文件夹", "pathEmpty")
        stack.addWidget(self.path_label)
        layout.addLayout(stack, 1)

        self.pick_button = button("选择", self._browse, "small")
        self.pick_button.setAccessibleName(f"选择{title}")
        self.pick_button.setFixedHeight(30)
        layout.addWidget(self.pick_button)
        self.refresh_theme()

    def refresh_theme(self):
        color, tint = (T.ACCENT, T.ACCENT_SOFT) if self.side_number == 1 else (T.SIDE2, T.SIDE2_SOFT)
        self.icon_label.setPixmap(interface_icon("folder", 38, color, tint).pixmap(QSize(38, 38), 2.0))

    def set_interactive(self, enabled):
        self.pick_button.setEnabled(enabled)
        if not enabled:
            self._set_card_state("hovered", False)
            self._set_card_state("dragOver", False)
        self._sync_cursor()

    def _sync_cursor(self):
        clickable = self.folder is None and self.pick_button.isEnabled()
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)

    def set_folder(self, folder, display=None):
        self.folder = Path(folder)
        shown = display or str(folder)
        self.display_name = Path(shown).name or shown
        self.heading.set_full_text(self.display_name)
        self.path_label.setProperty("role", "path")
        repolish(self.path_label)
        self.path_label.set_full_text(shown)
        self.pick_button.setText("更换")
        self._sync_cursor()
        self.changed.emit()

    def clear_folder(self):
        self.folder = None
        self.display_name = self.title
        self.heading.set_full_text("未选择文件夹")
        self.path_label.setProperty("role", "pathEmpty")
        repolish(self.path_label)
        self.path_label.set_full_text("点击选择，或拖入文件夹")
        self.pick_button.setText("选择")
        self._sync_cursor()

    def _set_card_state(self, key, value):
        if bool(self.property(key)) != value:
            self.setProperty(key, value)
            repolish(self)

    def enterEvent(self, event):
        if self.pick_button.isEnabled():
            self._set_card_state("hovered", True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._set_card_state("hovered", False)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.folder is None
            and self.pick_button.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self._browse()
            return
        super().mouseReleaseEvent(event)

    def _dropped_folder(self, event):
        urls = event.mimeData().urls()
        if self.pick_button.isEnabled() and len(urls) == 1 and urls[0].isLocalFile():
            path = Path(urls[0].toLocalFile())
            if path.is_dir():
                return path
        return None

    def dragEnterEvent(self, event):
        if self._dropped_folder(event) is not None:
            self._set_card_state("dragOver", True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._set_card_state("dragOver", False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_card_state("dragOver", False)
        folder = self._dropped_folder(event)
        if folder is not None:
            if folder != self.folder:
                self.set_folder(folder)
            event.acceptProposedAction()

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, f"选择{self.title}", str(self.folder or Path.home()))
        if folder and Path(folder) != self.folder:
            self.set_folder(folder)


class SearchField(QLineEdit):
    def __init__(self):
        super().__init__(placeholderText="搜索文件名或路径", clearButtonEnabled=True)
        self.search_icon = interface_icon("search", 14, T.MUTED)
        self.setTextMargins(22, 0, 0, 0)
        self.setAccessibleName("搜索文件")

    def sizeHint(self):
        return QSize(196, 32)

    def refresh_theme(self):
        self.search_icon = interface_icon("search", 14, T.MUTED)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            self.search_icon.paint(painter, QRect(10, (self.height() - 14) // 2, 14, 14))


class PlanFilter(QSortFilterProxyModel):
    def __init__(self, model, parent):
        super().__init__(parent)
        self.category = "all"
        self.query = ""
        self.folder_prefix = ""
        self.setSourceModel(model)
        self.setSortRole(SORT_ROLE)
        self.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    @property
    def is_filtered(self) -> bool:
        return self.category != "all" or bool(self.query) or bool(self.folder_prefix)

    def filter_by(self, category, query, folder):
        # Qt 6.9 provides beginFilterChange, but endFilterChange was added in 6.10.
        paired = hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange")
        if paired:
            self.beginFilterChange()
        self.category = category
        self.query = query.strip().casefold()
        self.folder_prefix = f"{folder}/" if folder else ""
        if paired:
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.invalidateRowsFilter()

    def matches_source_row(self, source_row: int) -> bool:
        model = self.sourceModel()
        entry = model.difference_at(source_row)
        if entry is None:
            return False
        if self.folder_prefix and not in_folder(entry, self.folder_prefix):
            return False
        if self.query:
            matched = self.query in entry.relative_path.casefold()
            if not matched and entry.right_relative_path:
                matched = self.query in entry.right_relative_path.casefold()
            if not matched:
                return False
        if self.category == "left":
            return entry.right is None
        if self.category == "right":
            return entry.left is None
        if self.category == "both":
            return entry.left is not None and entry.right is not None and not entry.is_relocated
        if self.category == "relocated":
            return entry.is_relocated
        if self.category == "pending":
            return model.needs_decision(source_row)
        if self.category in ("copied", "skipped", "review"):
            result = model.file_result(source_row)
            if result is None:
                return False
            if self.category == "review":
                return result.outcome == Outcome.FAILED or bool(result.notes)
            if self.category == "copied":
                return result.outcome in (Outcome.COPIED, Outcome.MOVED)
            return result.outcome.value == self.category
        return True

    def filterAcceptsRow(self, source_row, source_parent):
        return self.matches_source_row(source_row)


class _UpdateSignals(QObject):
    """Workers retain this sender until completion, even after the dialog closes."""
    check_completed = Signal(object, str)
    download_progress = Signal(int, int)
    download_stage = Signal(str)
    download_completed = Signal(str, object, str)


class AboutDialog(RoundedDialog):
    """About dialog showing version info, GitHub update check, download, and Windows portable update."""

    def __init__(self, parent=None):
        super().__init__(parent, f"关于{APP_NAME}")
        self.setFixedWidth(500)
        self._closed = False
        self._busy = False
        self._state = "idle"
        self._release = None
        self._asset = None
        self._update_mode = "browser"
        self._downloaded_path = None
        self._portable_launcher = find_portable_launcher()
        self._cancel_event = Event()

        self._signals = _UpdateSignals()
        self._signals.check_completed.connect(self._on_check_completed, Qt.ConnectionType.QueuedConnection)
        self._signals.download_progress.connect(self._on_download_progress, Qt.ConnectionType.QueuedConnection)
        self._signals.download_stage.connect(self._on_download_stage, Qt.ConnectionType.QueuedConnection)
        self._signals.download_completed.connect(self._on_download_completed, Qt.ConnectionType.QueuedConnection)

        self._build_content()
        self._apply_state()

    def _build_content(self):
        hero = QHBoxLayout()
        hero.setContentsMargins(0, 2, 0, 4)
        hero.setSpacing(14)

        icon = label()
        icon.setPixmap(app_icon_pixmap(52, 2.0, inset=0))
        icon.setFixedSize(52, 52)
        hero.addWidget(icon, alignment=Qt.AlignmentFlag.AlignTop)

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_row.addWidget(label(f"OneSync（{APP_NAME}）", "dialogTitle"))
        title_row.addWidget(label(f"v{APP_VERSION}", "preview"), alignment=Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(label(runtime_mode_label(), "version"), alignment=Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        info.addLayout(title_row)

        desc = label("轻量、安全的跨平台本地文件夹双向同步工具（不传播删除 · 覆盖前自动备份）。", "muted")
        desc.setWordWrap(True)
        info.addWidget(desc)

        py_ver = sys.version.split()[0]
        info.addWidget(label(f"Python {py_ver}  ·  PySide6 {PYSIDE_VERSION}  ·  MIT License", "quiet"))
        hero.addLayout(info, 1)
        self.body.addLayout(hero)

        card = QFrame()
        card.setProperty("role", "updateCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self.status_badge = label("版本更新", "detailBadge")
        self.status_badge.setProperty("tone", "neutral")
        top.addWidget(self.status_badge)
        self.status_title = SingleLineLabel("检查 GitHub 最新正式版本", "heading", elide=Qt.TextElideMode.ElideRight)
        top.addWidget(self.status_title, 1)
        self.check_button = button("检查更新", self.start_check, "scan", "refresh", T.ACCENT_TEXT, 14)
        self.check_button.setFixedHeight(30)
        top.addWidget(self.check_button)
        card_layout.addLayout(top)

        self.status_detail = SingleLineLabel(
            f"当前版本 v{APP_VERSION}  ·  发布仓库：{APP_REPO}", "quiet", elide=Qt.TextElideMode.ElideMiddle,
        )
        card_layout.addWidget(self.status_detail)

        self.notes_box = QPlainTextEdit(readOnly=True)
        self.notes_box.setMaximumHeight(112)
        self.notes_box.hide()
        card_layout.addWidget(self.notes_box)

        self.progress_bar = QProgressBar(minimum=0, maximum=0, textVisible=False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.hide()
        card_layout.addWidget(self.progress_bar)

        self.progress_label = SingleLineLabel("", "quiet", elide=Qt.TextElideMode.ElideRight)
        self.progress_label.hide()
        card_layout.addWidget(self.progress_label)

        self.action_row = QWidget()
        actions = QHBoxLayout(self.action_row)
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(8)
        self.primary_action_button = button("", self._run_primary_action, "primary", "download", "#FFFFFF", 14)
        self.primary_action_button.setFixedHeight(34)
        actions.addWidget(self.primary_action_button)

        self.secondary_action_button = button("前往发布页", self._open_release_page, "", "external", T.INK_SECONDARY, 14)
        self.secondary_action_button.setFixedHeight(34)
        actions.addWidget(self.secondary_action_button)
        actions.addStretch(1)
        self.action_row.hide()
        card_layout.addWidget(self.action_row)

        self.body.addWidget(card)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.setSpacing(8)
        self.repo_button = button("GitHub 主页", lambda: self._open_url(APP_REPO_URL), "", "external", T.INK_SECONDARY, 14)
        self.releases_button = button("发布页面", lambda: self._open_url(APP_RELEASES_URL), "", "external", T.INK_SECONDARY, 14)
        self.close_button = button("关闭", self.accept)
        for ctrl in (self.repo_button, self.releases_button, self.close_button):
            ctrl.setFixedHeight(34)
        footer.addWidget(self.repo_button)
        footer.addWidget(self.releases_button)
        footer.addStretch(1)
        footer.addWidget(self.close_button)
        self.body.addLayout(footer)

    def _set_badge(self, text: str, tone: str) -> None:
        self.status_badge.setText(text)
        if self.status_badge.property("tone") != tone:
            self.status_badge.setProperty("tone", tone)
            repolish(self.status_badge)

    def _set_primary_style(self, text: str, role: str, icon_name: str = "") -> None:
        self.primary_action_button.setText(text)
        if self.primary_action_button.property("role") != role:
            self.primary_action_button.setProperty("role", role)
            repolish(self.primary_action_button)
        if icon_name:
            color = "#FFFFFF" if role == "primary" else T.INK_SECONDARY
            self.primary_action_button.setIcon(interface_icon(icon_name, 14, color))
            self.primary_action_button.setIconSize(QSize(14, 14))
        else:
            self.primary_action_button.setIcon(QIcon())

    def _can_apply_portable_update(self) -> bool:
        return (
            self._update_mode == "windows_portable_update" and self._portable_launcher is not None
            and self._asset is not None and self._asset.has_valid_sha256
        )

    def _apply_state(self) -> None:
        self.check_button.setEnabled(not self._busy)
        self.notes_box.hide()
        self.progress_bar.hide()
        self.progress_label.hide()
        self.action_row.hide()
        self.primary_action_button.show()
        self.secondary_action_button.show()

        if self._state == "idle":
            self._set_badge("版本更新", "neutral")
            self.status_title.set_full_text("点击检查 GitHub 最新正式版本")
            self.status_detail.set_full_text(f"当前版本 v{APP_VERSION}  ·  发布仓库：{APP_REPO}")
            self.check_button.setText("检查更新")
        elif self._state == "checking":
            self._set_badge("检查中", "info")
            self.status_title.set_full_text("正在连接 GitHub 获取最新版本…")
            self.status_detail.set_full_text(f"正在查询 {APP_REPO} 的最新 Release")
            self.progress_bar.setRange(0, 0)
            self.progress_bar.show()
        elif self._state == "up_to_date" and self._release is not None:
            self._set_badge("已是最新", "success")
            self.status_title.set_full_text(f"当前已是最新版本（v{APP_VERSION}）")
            published = f" · 发布于 {self._release.published_at}" if self._release.published_at else ""
            self.status_detail.set_full_text(f"GitHub 最新版本：{self._release.tag_name}{published}")
            self.check_button.setText("重新检查")
        elif self._state == "available" and self._release is not None:
            self._set_badge("有新版本", "info")
            self.status_title.set_full_text(f"发现新版本 v{self._release.version}")
            parts = []
            if self._release.published_at:
                parts.append(f"发布于 {self._release.published_at}")
            if self._asset is not None:
                parts.append(f"{self._asset.name} ({format_size(self._asset.size)})")
            else:
                parts.append("请前往 GitHub 发布页选择对应平台安装包")
            self.status_detail.set_full_text("  ·  ".join(parts))
            self.check_button.setText("重新检查")
            cleaned = format_release_notes(self._release.notes)
            if cleaned:
                self.notes_box.setPlainText(cleaned)
                self.notes_box.show()
            self.action_row.show()
            if self._can_apply_portable_update():
                self._set_primary_style(f"下载并更新 ({format_size(self._asset.size)})", "primary", "download")
            elif self._asset is not None:
                self._set_primary_style(f"下载新版本 ({format_size(self._asset.size)})", "primary", "download")
            else:
                self._set_primary_style("前往发布页下载", "primary", "external")
                self.secondary_action_button.hide()
        elif self._state == "downloading":
            self._set_badge("下载中", "info")
            self.status_title.set_full_text(
                f"正在下载 {self._asset.name}…" if self._asset else "正在下载更新…"
            )
            self.progress_bar.show()
            self.progress_label.show()
            self.action_row.show()
            self._set_primary_style("取消下载", "")
            self.secondary_action_button.hide()
        elif self._state == "downloaded" and self._release is not None:
            self._set_badge("下载完成", "success")
            verified = " · SHA-256 校验通过" if (self._asset and self._asset.sha256) else ""
            self.status_title.set_full_text(f"已下载 v{self._release.version}{verified}")
            self.status_detail.set_full_text(str(self._downloaded_path))
            self.check_button.setText("重新检查")
            self.action_row.show()
            reveal_label = "在访达中显示" if sys.platform == "darwin" else "打开所在文件夹"
            self._set_primary_style(reveal_label, "primary", "folder_open")
        elif self._state == "applied" and self._release is not None:
            self._set_badge("更新就绪", "success")
            self.status_title.set_full_text(f"已安装 v{self._release.version}，重启软件后生效")
            self.status_detail.set_full_text("已原子写入免安装程序目录，现有运行环境与配置不受影响。")
            self.check_button.setText("重新检查")
            self.action_row.show()
            self._set_primary_style("关闭软件以重启", "primary", "check")
            self.secondary_action_button.hide()
        elif self._state == "error":
            self._set_badge("操作失败", "danger")
            self.check_button.setText("重试")
            self.action_row.show()
            self.primary_action_button.hide()
            self.secondary_action_button.show()

        self.adjustSize()

    def start_check(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._state = "checking"
        self._apply_state()
        signals = self._signals

        def worker():
            try:
                release = fetch_latest_release()
            except Exception as error:
                LOG.warning("检查更新失败 · %s", error)
                signals.check_completed.emit(None, str(error))
            else:
                LOG.info("检查更新完成 · 最新版本 %s（当前 %s）", release.version, APP_VERSION)
                signals.check_completed.emit(release, "")

        Thread(target=worker, daemon=True).start()

    def _on_check_completed(self, release, error: str) -> None:
        if self._closed:
            return
        self._busy = False
        if error or release is None:
            self._state = "error"
            self.status_title.set_full_text("检查更新失败")
            self.status_detail.set_full_text(error or "无法获取最新版本信息。")
            self._apply_state()
            return

        self._release = release
        self._downloaded_path = None
        if is_newer_version(release.version, APP_VERSION):
            self._asset, self._update_mode = select_asset(release)
            self._state = "available"
        else:
            self._asset, self._update_mode = None, "browser"
            self._state = "up_to_date"
        self._apply_state()

    def _run_primary_action(self) -> None:
        if self._state == "downloading":
            self._cancel_event.set()
            self.primary_action_button.setEnabled(False)
            self.progress_label.set_full_text("正在取消下载…")
            return
        if self._state == "downloaded" and self._downloaded_path is not None:
            try:
                reveal_in_file_manager(self._downloaded_path)
            except Exception:
                self._open_url(QUrl.fromLocalFile(str(self._downloaded_path.parent)).toString())
            return
        if self._state == "applied":
            self.accept()
            host = self.parentWidget()
            if host is not None:
                host.close()
            return
        if self._state != "available":
            return
        if self._asset is None:
            self._open_release_page()
            return
        self._start_download()

    def _start_download(self) -> None:
        if self._busy or self._asset is None:
            return
        self._busy = True
        self._cancel_event = Event()
        self._state = "downloading"
        self.progress_bar.setRange(0, 1000 if self._asset.size else 0)
        self.progress_bar.setValue(0)
        self.progress_label.set_full_text("正在连接下载服务器…")
        self.primary_action_button.setEnabled(True)
        self._apply_state()

        asset = self._asset
        apply_in_place = self._can_apply_portable_update()
        launcher = self._portable_launcher
        cancel_event = self._cancel_event
        signals = self._signals
        version = self._release.version if self._release else ""

        def report(done: int, total: int) -> None:
            signals.download_progress.emit(done, total)

        def worker():
            try:
                if apply_in_place and launcher is not None:
                    with TemporaryDirectory(prefix="onesync-update-") as tmp:
                        zip_path = download_asset(asset, Path(tmp), progress=report, cancel_event=cancel_event)
                        signals.download_stage.emit("正在校验并原子写入程序更新…")
                        if cancel_event.is_set():
                            raise UpdateCancelled("下载已取消。")
                        apply_windows_portable_update(zip_path, launcher, expected_sha256=asset.sha256)
                    LOG.info("免安装版应用内更新完成 · 版本 %s", version)
                    signals.download_completed.emit("applied", None, "")
                else:
                    dest_dir = default_download_dir()
                    saved = download_asset(asset, dest_dir, progress=report, cancel_event=cancel_event)
                    LOG.info("新版本下载完成 · %s", saved)
                    signals.download_completed.emit("downloaded", saved, "")
            except UpdateCancelled:
                signals.download_completed.emit("cancelled", None, "")
            except Exception as error:
                LOG.warning("更新下载失败 · %s", error)
                signals.download_completed.emit("error", None, str(error))

        Thread(target=worker, daemon=True).start()

    def _on_download_progress(self, done: int, total: int) -> None:
        if self._closed or self._state != "downloading":
            return
        if total > 0:
            fraction = min(1.0, done / total)
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(int(fraction * 1000))
            self.progress_label.set_full_text(
                f"已下载 {format_size(done)} / {format_size(total)}（{int(fraction * 100)}%）"
            )
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_label.set_full_text(f"已下载 {format_size(done)}")

    def _on_download_stage(self, message: str) -> None:
        if self._closed or self._state != "downloading":
            return
        self._set_badge("正在更新", "info")
        self.progress_bar.setRange(0, 0)
        self.progress_label.set_full_text(message)
        self.primary_action_button.setEnabled(False)

    def _on_download_completed(self, outcome: str, path, error: str) -> None:
        if self._closed:
            return
        self._busy = False
        self.primary_action_button.setEnabled(True)
        if outcome == "cancelled":
            self._state = "available"
        elif outcome == "downloaded":
            self._downloaded_path = path
            self._state = "downloaded"
        elif outcome == "applied":
            self._state = "applied"
        else:
            self._state = "error"
            self.status_title.set_full_text("下载或更新失败")
            self.status_detail.set_full_text(error or "请重试或前往 GitHub 发布页手动下载。")
        self._apply_state()

    def _open_release_page(self) -> None:
        self._open_url(self._release.html_url if self._release is not None else APP_RELEASES_URL)

    @staticmethod
    def _open_url(url: str) -> None:
        QDesktopServices.openUrl(QUrl(url))

    def _stop_workers(self) -> None:
        self._closed = True
        self._cancel_event.set()

    def done(self, result: int) -> None:
        self._stop_workers()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_workers()
        super().closeEvent(event)


class SyncWindow(QMainWindow):
    def __init__(self, *, preview=False, backup_dir=VERSIONS_DIR, theme_mode=None):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}" + (" · Qt 预览" if preview else ""))
        self.setMinimumSize(820, 540)
        desktop = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1120, desktop.width() - 40), min(730, desktop.height() - 55))
        self.preview = preview
        self.backup_dir = Path(backup_dir)
        self.theme_mode = theme_mode if theme_mode is not None else load_theme_mode()
        self._applying_theme = False
        self.plan = None
        self.plan_applied = False
        self.result = None
        self.result_summary = ""
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.scan_control = None
        self.scan_view = None
        self.close_after_scan = False
        self.progress_lock = Lock()
        self.progress_text = None
        self.poll_timer = QTimer(self, interval=80)
        self.poll_timer.timeout.connect(self._poll_operation)
        self.model = DifferenceModel(self)
        self.proxy = PlanFilter(self.model, self)
        self._build_theme_icons()
        self._build_window()
        self._reset_filters(PLAN_FILTERS)
        self.model.actions_changed.connect(self._actions_changed)
        app = QApplication.instance()
        if app is not None and hasattr(app.styleHints(), "colorSchemeChanged"):
            app.styleHints().colorSchemeChanged.connect(self._on_system_theme_changed)
        self._sync_theme_button()
        self._refresh_controls()
        if not self.preview:
            self.left_card.pick_button.setFocus()

    def _build_theme_icons(self):
        self._sidebar_icons = {
            True: interface_icon("sidebar", 15, T.ACCENT),
            False: interface_icon("sidebar", 15, T.INK_SECONDARY),
        }
        self._swap_icons = {
            True: interface_icon("swap", 14, T.INK_SECONDARY),
            False: interface_icon("swap", 14, T.SUBTLE_TEXT),
        }
        self._setup_icons = {
            "folder": interface_icon("folder", 15, "#FFFFFF"),
            "scan": interface_icon("scan", 15, "#FFFFFF"),
        }
        self.scan_icons = {name: interface_icon(name, 14, T.ACCENT) for name in ("pause", "play")}

    def _build_window(self):
        workspace = QWidget(objectName="workspace")
        self.setCentralWidget(workspace)
        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(8)
        logo = label()
        logo.setPixmap(app_icon_pixmap(32, 2.0, inset=0))
        logo.setFixedSize(32, 32)
        header.addWidget(logo)
        header.addWidget(label("文件同步", "title"))
        self.version_button = button(APP_VERSION, self._show_about, "versionBtn")
        self.version_button.setAccessibleName(f"版本 {APP_VERSION}，点击打开关于与检查更新")
        self.version_button.setToolTip(f"当前版本 {APP_VERSION} · 点击查看关于并检查更新")
        header.addWidget(self.version_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.preview_badge = label("示例数据", "preview")
        self.preview_badge.setVisible(self.preview)
        header.addWidget(self.preview_badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)

        self.home_button = button("返回主页", self._go_home, "", "home", T.INK_SECONDARY, 15)
        self.home_button.setFixedHeight(32)
        self.home_button.setToolTip("清除当前目录与同步计划，回到首页重新选择")
        header.addWidget(self.home_button)

        self.theme_button = button("跟随系统", self._show_theme_menu, "", "monitor", T.INK_SECONDARY, 15)
        self.theme_button.setFixedHeight(32)
        self.theme_button.setAccessibleName("切换外观主题")
        header.addWidget(self.theme_button)

        self.log_button = button("运行日志", self._open_log, "", "log", T.INK_SECONDARY, 15)
        self.log_button.setFixedHeight(32)
        header.addWidget(self.log_button)

        self.versions_button = button("文件备份", self._show_versions, "", "archive", T.INK_SECONDARY, 15)
        self.versions_button.setFixedHeight(32)
        header.addWidget(self.versions_button)

        self.about_button = button("关于软件", self._show_about, "", "info", T.INK_SECONDARY, 15)
        self.about_button.setFixedHeight(32)
        self.about_button.setToolTip("查看版本信息并从 GitHub 检查更新")
        header.addWidget(self.about_button)
        layout.addLayout(header)

        folders = QHBoxLayout()
        folders.setContentsMargins(0, 0, 0, 0)
        folders.setSpacing(8)
        self.left_card = FolderCard(1, "文件夹 ①")
        self.right_card = FolderCard(2, "文件夹 ②")
        for card in (self.left_card, self.right_card):
            card.changed.connect(self._folders_changed)

        self.swap_button = button("", self._swap_folders, "swapBtn", "swap", T.INK_SECONDARY, 14)
        self.swap_button.setFixedSize(30, 30)
        self.swap_button.setAccessibleName("互换文件夹 ① 与 ②")

        folders.addWidget(self.left_card, 1)
        folders.addWidget(self.swap_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        folders.addWidget(self.right_card, 1)
        layout.addLayout(folders)

        self.plan_card = QFrame()
        self.plan_card.setProperty("role", "card")
        plan_layout = QVBoxLayout(self.plan_card)
        plan_layout.setContentsMargins(1, 1, 1, 1)
        plan_layout.setSpacing(0)

        self.plan_header = self._plan_toolbar()
        plan_layout.addWidget(self.plan_header)
        self.scope_panel = self._folder_scope_panel()
        plan_layout.addWidget(self.scope_panel)

        self.splitter = HairlineSplitter(Qt.Orientation.Horizontal, objectName="folderSplitter")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(5)
        self.folder_tree = FolderTree()
        self.folder_tree.currentItemChanged.connect(self._change_filter)
        self.folder_tree.directory_toggled.connect(self.model.set_folder_included)
        self.pages = QStackedWidget()
        self._build_table()
        self.pages.addWidget(self.table)
        self.pages.addWidget(self._empty_page())
        self.splitter.addWidget(self.folder_tree)
        self.splitter.addWidget(self.pages)
        self.splitter.setSizes([228, 820])
        self.splitter.setStretchFactor(1, 1)
        plan_layout.addWidget(self.splitter, 1)

        plan_layout.addWidget(self._detail_bar())
        layout.addWidget(self.plan_card, 1)

        self.footer = self._footer()
        layout.addWidget(self.footer)

    def _plan_toolbar(self):
        bar = QWidget()
        toolbar = QHBoxLayout(bar)
        toolbar.setContentsMargins(14, 10, 14, 10)
        toolbar.setSpacing(8)

        expanded = self.width() >= 960
        self.directory_button = QPushButton("目录")
        self.directory_button.setProperty("role", "sidebarToggle")
        self.directory_button.setIcon(self._sidebar_icons[expanded])
        self.directory_button.setIconSize(QSize(15, 15))
        self.directory_button.setCheckable(True)
        self.directory_button.setChecked(expanded)
        self.directory_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.directory_button.setToolTip("展开或收起左侧目录树")
        self.directory_button.setAccessibleName("显示目录树")
        self.directory_button.setFixedHeight(32)
        self.directory_button.toggled.connect(self._toggle_directory)
        toolbar.addWidget(self.directory_button)

        self.plan_title = label("同步计划", "section")
        toolbar.addWidget(self.plan_title)
        toolbar.addStretch(1)

        self.search = SearchField()
        self.search.setFixedHeight(32)
        self.search.setMinimumWidth(136)
        self.search.setMaximumWidth(210)
        self.search.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.find_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self.find_shortcut.activated.connect(self.search.setFocus)
        self.find_shortcut.activated.connect(self.search.selectAll)
        self.search.setToolTip(
            f"按文件名或相对路径搜索（{self.find_shortcut.key().toString(QKeySequence.SequenceFormat.NativeText)}）"
        )
        self.search.textChanged.connect(self._change_filter)
        toolbar.addWidget(self.search)

        self.align_button = button("批量整理位置", self._show_align_menu, "align", "move", T.VIOLET_TEXT, 14)
        self.align_button.setToolTip("批量为「位置不同」的文件选定要对齐的一侧路径")
        toolbar.addWidget(self.align_button)

        self.issues_button = button("扫描提示", self._show_issues, "warning", "warning", T.AMBER_TEXT, 14)
        self.result_issues_button = button("同步提示", self._show_sync_issues, "warning", "warning", T.AMBER_TEXT, 14)
        toolbar.addWidget(self.issues_button)
        toolbar.addWidget(self.result_issues_button)

        self.scan_button = button("重新扫描", self._scan, "scan", "refresh", T.ACCENT_TEXT, 14)
        toolbar.addWidget(self.scan_button)
        for control in (self.align_button, self.issues_button, self.result_issues_button, self.scan_button):
            control.setFixedHeight(32)
        return bar

    def _folder_scope_panel(self):
        panel = QFrame()
        panel.setProperty("role", "scopeBar")
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(14, 6, 14, 6)
        layout.setSpacing(12)

        track = QFrame()
        track.setProperty("role", "filterTrack")
        track_layout = QHBoxLayout(track)
        track_layout.setContentsMargins(3, 3, 3, 3)
        track_layout.setSpacing(2)

        self.filter_group = QButtonGroup(panel)
        self.filter_buttons = {}
        for caption, key, dot in PLAN_FILTERS + RESULT_FILTERS:
            if key in self.filter_buttons:
                continue
            chip = FilterTab(caption, key, dot)
            chip.setToolTip("筛选当前目录及子目录，可与搜索同时使用。")
            self.filter_group.addButton(chip)
            self.filter_buttons[key] = chip
            track_layout.addWidget(chip)
        self.filter_group.buttonClicked.connect(self._change_filter)
        layout.addWidget(track)

        self.scope_summary = SingleLineLabel("", "quiet", elide=Qt.TextElideMode.ElideMiddle)
        self.scope_summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.scope_summary, 1)
        return panel

    def _toggle_directory(self, expanded):
        self.directory_button.setIcon(self._sidebar_icons[expanded])
        if self.plan and self.plan.differences:
            self.folder_tree.setVisible(expanded)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "directory_button") and (event.oldSize().width() >= 960) != (event.size().width() >= 960):
            self.directory_button.setChecked(event.size().width() >= 960)

    def _build_table(self):
        self.table = DiffTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(True)
        self.table.setItemDelegate(DifferenceDelegate(self.table))
        self.table.setItemDelegateForColumn(3, ActionDelegate(self.table))
        self.table.setItemDelegateForColumn(INCLUDE_COLUMN, SyncCheckDelegate(self.table))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(56)
        header = self.table.horizontalHeader()
        header.setFixedHeight(34)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 152), (2, 152), (3, 168)):
            header.resizeSection(column, width)
        header.setSectionResizeMode(INCLUDE_COLUMN, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(INCLUDE_COLUMN, 52)
        header.moveSection(header.visualIndex(INCLUDE_COLUMN), 0)
        header.toggle_visible_requested.connect(self._toggle_visible_selection)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.selectionModel().selectionChanged.connect(self._show_details)

    def _empty_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 24)
        layout.addStretch(1)

        content = QVBoxLayout()
        content.setSpacing(10)
        content.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.empty_diagram = self._folder_diagram()
        content.addWidget(self.empty_diagram, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.empty_icon = label()
        self._build_empty_symbols()
        content.addWidget(self.empty_icon, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.empty_title = label("选择要比较的两个文件夹", "emptyTitle")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content.addWidget(self.empty_title, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.empty_help = SingleLineLabel("先扫描并核对差异，覆盖前会自动备份旧版本。", "muted")
        self.empty_help.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_help.setMaximumWidth(460)
        self.empty_help.setMinimumWidth(280)
        content.addWidget(self.empty_help, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.scan_metrics = SingleLineLabel("", "quiet")
        self.scan_metrics.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scan_metrics.setMaximumWidth(460)
        self.scan_metrics.setMinimumWidth(280)
        content.addWidget(self.scan_metrics, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.setup_progress = QProgressBar(minimum=0, maximum=0, textVisible=False)
        self.setup_progress.setAccessibleName("扫描进度")
        self.setup_progress.setFixedSize(296, 6)
        content.addWidget(self.setup_progress, alignment=Qt.AlignmentFlag.AlignHCenter)

        action_box = QHBoxLayout()
        action_box.setContentsMargins(0, 6, 0, 0)
        action_box.setSpacing(10)
        action_box.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.clear_filters_button = button("查看全部项目", self._clear_view)
        self.clear_filters_button.setFixedHeight(34)
        action_box.addWidget(self.clear_filters_button)

        self.scan_pause_button = button("暂停扫描", self._toggle_scan_pause, "scan", "pause", T.ACCENT_TEXT, 14)
        self.scan_pause_button.setFixedSize(120, 34)
        action_box.addWidget(self.scan_pause_button)

        self.setup_scan_button = button("选择文件夹 ①", self._advance_setup, "primary", "folder", "#FFFFFF", 15)
        self.setup_scan_button.setFixedHeight(38)
        self.setup_scan_button.setMinimumWidth(168)
        action_box.addWidget(self.setup_scan_button)
        content.addLayout(action_box)

        self.trust_strip = QWidget()
        trust_layout = QHBoxLayout(self.trust_strip)
        trust_layout.setContentsMargins(0, 14, 0, 0)
        trust_layout.setSpacing(8)
        trust_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for caption in ("双向对比与补齐", "不传播删除", "覆盖前自动备份"):
            trust_layout.addWidget(label(caption, "trustChip"))
        content.addWidget(self.trust_strip, alignment=Qt.AlignmentFlag.AlignHCenter)

        layout.addLayout(content)
        layout.addStretch(1)
        return page

    def _build_empty_symbols(self):
        self.empty_symbols = {
            "search": interface_icon("search", 52, T.MUTED, T.BG_HOVER).pixmap(QSize(52, 52), 2.0),
            "scan": interface_icon("scan", 52, T.ACCENT, T.ACCENT_SOFT).pixmap(QSize(52, 52), 2.0),
            "check": interface_icon("check", 52, T.EMERALD, T.EMERALD_SOFT).pixmap(QSize(52, 52), 2.0),
            "info": interface_icon("info", 52, T.AMBER, T.AMBER_SOFT).pixmap(QSize(52, 52), 2.0),
        }

    def _folder_diagram(self):
        diagram = QWidget()
        layout = QHBoxLayout(diagram)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(12)
        self._diagram_icons = []
        for index, size in enumerate((48, 56, 48)):
            if index:
                connector = QFrame()
                connector.setProperty("role", "diagramLink")
                connector.setFixedSize(32, 2)
                layout.addWidget(connector, alignment=Qt.AlignmentFlag.AlignVCenter)
            icon = label()
            icon.setFixedSize(size, size)
            self._diagram_icons.append(icon)
            layout.addWidget(icon, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._refresh_diagram()
        return diagram

    def _refresh_diagram(self):
        specs = (
            ("folder", 48, T.ACCENT, T.ACCENT_SOFT),
            ("swap", 56, "#FFFFFF", T.ACCENT),
            ("folder", 48, T.SIDE2, T.SIDE2_SOFT),
        )
        for widget, (name, size, color, background) in zip(self._diagram_icons, specs):
            widget.setPixmap(interface_icon(name, size, color, background).pixmap(QSize(size, size), 2.0))

    def _detail_bar(self):
        self.detail = QFrame()
        self.detail.setProperty("role", "detailBar")
        detail_layout = QHBoxLayout(self.detail)
        detail_layout.setContentsMargins(14, 9, 14, 9)
        detail_layout.setSpacing(10)

        self.detail_heading = label("覆盖并备份", "detailBadge")
        self.detail_heading.setProperty("tone", "info")
        detail_layout.addWidget(self.detail_heading)

        self.detail_text = CompactElidedLabel("heading", max_width=240)
        detail_layout.addWidget(self.detail_text)

        self.detail_dot = label("·", "quiet")
        detail_layout.addWidget(self.detail_dot)

        self.detail_reason = SingleLineLabel("", "quiet", elide=Qt.TextElideMode.ElideRight)
        detail_layout.addWidget(self.detail_reason, 1)

        self.detail.hide()
        return self.detail

    def _footer(self):
        footer = QFrame()
        footer.setProperty("role", "card")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(8)

        summary_panel = QWidget()
        snapshot = QVBoxLayout(summary_panel)
        snapshot.setContentsMargins(0, 0, 0, 0)
        snapshot.setSpacing(3)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        self.sync_summary = label("0 项待同步", "heading")
        top_row.addWidget(self.sync_summary)
        self.pending_jump_button = button("0 项待确认", self._focus_pending, "pendingLink")
        self.pending_jump_button.setToolTip("点击立即筛选所有待确认项目")
        self.pending_jump_button.hide()
        top_row.addWidget(self.pending_jump_button)
        top_row.addStretch(1)
        snapshot.addLayout(top_row)

        self.status = SingleLineLabel("", "quiet", elide=Qt.TextElideMode.ElideRight)
        snapshot.addWidget(self.status)

        self.progress = QProgressBar(minimum=0, maximum=0, textVisible=False)
        self.progress.setFixedHeight(4)
        self.progress.setMaximumWidth(260)
        self.progress.hide()
        snapshot.addWidget(self.progress)
        layout.addWidget(summary_panel, 1)

        self.reset_button = button("恢复默认建议", self.model.reset_actions)
        self.reset_button.setToolTip("恢复整份计划的建议方向和默认勾选状态。")
        self.clear_selection_button = button("清空勾选", self.model.skip_all)
        self.clear_selection_button.setToolTip("取消整份计划的勾选（保留已选方向），方便按分类重新挑选。")
        for control in (self.reset_button, self.clear_selection_button):
            control.setFixedHeight(34)
            layout.addWidget(control)

        self.footer_divider = QFrame()
        self.footer_divider.setProperty("role", "vDivider")
        self.footer_divider.setFixedSize(1, 20)
        layout.addWidget(self.footer_divider)

        self.sync_button = button("确认同步", self._sync, "primary", "check", "#FFFFFF", 15)
        self.sync_button.setFixedHeight(38)
        self.sync_button.setMinimumWidth(156)
        layout.addWidget(self.sync_button)
        return footer

    def set_theme_mode(self, mode: str, *, persist: bool = True) -> None:
        if mode not in ("system", "light", "dark"):
            return
        self.theme_mode = mode
        if persist and not self.preview:
            save_theme_mode(mode)
        app = QApplication.instance()
        self._applying_theme = True
        try:
            if app is not None:
                apply_theme(app, mode)
        finally:
            self._applying_theme = False
        self._refresh_theme_assets()

    def _on_system_theme_changed(self, _scheme=None):
        if self._applying_theme or self.theme_mode != "system":
            return
        app = QApplication.instance()
        self._applying_theme = True
        try:
            if app is not None:
                apply_theme(app, "system")
        finally:
            self._applying_theme = False
        self._refresh_theme_assets()

    def _sync_theme_button(self):
        labels = {"system": "跟随系统", "light": "浅色模式", "dark": "深色模式"}
        icon_name = "moon" if T.is_dark else "sun"
        if self.theme_mode == "system":
            icon_name = "monitor"
        self.theme_button.setText(labels[self.theme_mode])
        self.theme_button.setIcon(interface_icon(icon_name, 15, T.INK_SECONDARY))
        self.theme_button.setToolTip(f"切换外观主题（当前：{labels[self.theme_mode]}）")

    def _refresh_theme_assets(self):
        self._build_theme_icons()
        self._build_empty_symbols()
        self._refresh_diagram()
        self._sync_theme_button()
        self.home_button.setIcon(interface_icon("home", 15, T.INK_SECONDARY))
        self.log_button.setIcon(interface_icon("log", 15, T.INK_SECONDARY))
        self.versions_button.setIcon(interface_icon("archive", 15, T.INK_SECONDARY))
        self.about_button.setIcon(interface_icon("info", 15, T.INK_SECONDARY))
        self.align_button.setIcon(interface_icon("move", 14, T.VIOLET_TEXT))
        self.issues_button.setIcon(interface_icon("warning", 14, T.AMBER_TEXT))
        self.result_issues_button.setIcon(interface_icon("warning", 14, T.AMBER_TEXT))
        self.scan_button.setIcon(interface_icon("refresh", 14, T.ACCENT_TEXT))
        self.left_card.refresh_theme()
        self.right_card.refresh_theme()
        self.search.refresh_theme()
        self.folder_tree.refresh_theme()
        for chip in self.filter_buttons.values():
            chip.update()
        self.table.viewport().update()
        self.table.horizontalHeader().viewport().update()
        self.splitter.update()
        self._refresh_controls()

    def _show_theme_menu(self):
        menu = RoundedMenu(self)
        for key, caption, icon_name in THEME_OPTIONS:
            entry = menu.addAction(interface_icon(icon_name, 14, T.ACCENT if key == self.theme_mode else T.MUTED), caption)
            entry.setCheckable(True)
            entry.setChecked(key == self.theme_mode)
            entry.triggered.connect(lambda _=False, mode=key: self.set_theme_mode(mode))
        anchor = self.theme_button.mapToGlobal(QPoint(0, self.theme_button.height() + 4))
        menu.exec(anchor)
        menu.deleteLater()

    def _go_home(self):
        if self.future is not None:
            return
        detail = (
            "返回主页将清空当前已选目录与同步计划，需要重新选择文件夹。是否继续？"
            if self.plan is not None
            else "返回主页将清空当前已选目录。是否继续？"
        )
        if not self._message(self, "返回主页", detail, "返回主页"):
            return
        if self.preview:
            self.preview = False
            self.preview_badge.hide()
            self.backup_dir = VERSIONS_DIR
            self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.plan = None
        self.plan_applied = False
        self.result = None
        self.result_summary = ""
        for card in (self.left_card, self.right_card):
            card.clear_folder()
        self.model.folder_headers = ("文件夹 ①", "文件夹 ②")
        self.model.set_plan(None)
        self.folder_tree.set_differences(())
        self._reset_filters(PLAN_FILTERS)
        self._set_status("先扫描并核对差异，覆盖前会自动备份旧版本。")
        self._refresh_controls()
        self.left_card.pick_button.setFocus()

    def _visible_source_rows(self):
        total = self.model.rowCount()
        if not self.proxy.is_filtered:
            return range(total)
        matches = self.proxy.matches_source_row
        return [row for row in range(total) if matches(row)]

    def _visible_selection_counts(self, rows=None):
        if rows is None and not self.proxy.is_filtered:
            to_right, to_left, _, unresolved, moves = self.model.counts()
            total = self.model.rowCount()
            return to_right + to_left + moves, total - unresolved, unresolved
        checked = ready = pending = 0
        for row in (self._visible_source_rows() if rows is None else rows):
            if self.model.needs_decision(row):
                pending += 1
            else:
                ready += 1
                if self.model.is_included(row):
                    checked += 1
        return checked, ready, pending

    def _toggle_visible_selection(self):
        if not self.model.editable:
            return
        rows = self._visible_source_rows()
        checked, ready, pending = self._visible_selection_counts(rows)
        if ready:
            self.model.set_rows_included(rows, checked < ready)
        elif pending:
            self._show_header_pending_menu(rows)

    def _show_header_pending_menu(self, rows):
        relocated = []
        conflicts = []
        for row in rows:
            if not self.model.needs_decision(row):
                continue
            difference = self.model.difference_at(row)
            if difference is None:
                continue
            if difference.is_relocated:
                relocated.append(row)
            else:
                conflicts.append(row)
        if not relocated and not conflicts:
            return

        menu = RoundedMenu(self)
        both_kinds = bool(relocated and conflicts)
        if conflicts:
            prefix = "版本不同 · " if both_kinds else ""
            for action, text in (
                (Action.LEFT_TO_RIGHT, f"{prefix}采用 ① 版本并勾选（{len(conflicts):,} 项）"),
                (Action.RIGHT_TO_LEFT, f"{prefix}采用 ② 版本并勾选（{len(conflicts):,} 项）"),
            ):
                entry = menu.addAction(text)
                entry.triggered.connect(
                    lambda _=False, act=action, targets=conflicts: self.model.set_rows_action(targets, act)
                )
        if both_kinds:
            menu.addSeparator()
        if relocated:
            prefix = "位置不同 · " if both_kinds else ""
            for action, text in (
                (Action.ALIGN_RIGHT, f"{prefix}按 ① 位置整理 ② 并勾选（{len(relocated):,} 项）"),
                (Action.ALIGN_LEFT, f"{prefix}按 ② 位置整理 ① 并勾选（{len(relocated):,} 项）"),
            ):
                entry = menu.addAction(text)
                entry.triggered.connect(
                    lambda _=False, act=action, targets=relocated: self.model.set_rows_action(targets, act)
                )
        header = self.table.horizontalHeader()
        anchor = header.viewport().mapToGlobal(
            QPoint(header.sectionViewportPosition(INCLUDE_COLUMN) + 8, header.height() + 2)
        )
        menu.exec(anchor)
        menu.deleteLater()

    def _focus_pending(self):
        if "pending" in self.filter_buttons and self.filter_buttons["pending"].isVisible():
            with QSignalBlocker(self.search):
                self.search.clear()
            self.folder_tree.setCurrentItem(self.folder_tree.items_by_key[""])
            self.filter_buttons["pending"].click()

    def _show_align_menu(self):
        in_scope, total = self.model.relocated_counts(self.folder_tree.scope)
        if not total:
            return
        menu = RoundedMenu(self)
        if 0 < in_scope < total:
            scope_name = self.folder_tree.summary.path or "当前目录"
            for action, text in (
                (Action.ALIGN_RIGHT, f"当前目录（{scope_name}）· 按 ① 位置整理 ②（{in_scope:,} 项）"),
                (Action.ALIGN_LEFT, f"当前目录（{scope_name}）· 按 ② 位置整理 ①（{in_scope:,} 项）"),
            ):
                entry = menu.addAction(text)
                entry.triggered.connect(lambda _=False, act=action, folder=self.folder_tree.scope: self.model.align_relocated(act, folder))
            menu.addSeparator()
        for action, text in (
            (Action.ALIGN_RIGHT, f"整份计划 · 全部按 ① 位置整理 ②（{total:,} 项）"),
            (Action.ALIGN_LEFT, f"整份计划 · 全部按 ② 位置整理 ①（{total:,} 项）"),
        ):
            entry = menu.addAction(text)
            entry.triggered.connect(lambda _=False, act=action: self.model.align_relocated(act, ""))
        anchor = self.align_button.mapToGlobal(QPoint(0, self.align_button.height() + 4))
        menu.exec(anchor)
        menu.deleteLater()

    def _swap_folders(self):
        if self.future is not None or self.preview:
            return
        left_folder, left_display = self.left_card.folder, self.left_card.path_label.full_text
        right_folder, right_display = self.right_card.folder, self.right_card.path_label.full_text
        if left_folder is None and right_folder is None:
            return
        if self.plan is not None and not self._message(
            self,
            "互换文件夹 ① 与 ②",
            "互换左右文件夹将清空当前同步计划，需要重新扫描差异。是否继续？",
            "互换文件夹",
        ):
            return
        with QSignalBlocker(self.left_card), QSignalBlocker(self.right_card):
            if right_folder is not None:
                self.left_card.set_folder(right_folder, right_display)
            else:
                self.left_card.clear_folder()
            if left_folder is not None:
                self.right_card.set_folder(left_folder, left_display)
            else:
                self.right_card.clear_folder()
        self._folders_changed()

    def _folders_changed(self):
        cards = (self.left_card, self.right_card)
        names = [card.display_name for card in cards]
        if names[0] == names[1]:
            names = [Path(card.path_label.full_text).parent.name or card.display_name for card in cards]
        self.model.folder_headers = tuple(f"{side} {name}" for side, name in zip(("①", "②"), names))
        self.plan = None
        self.plan_applied = False
        self.result = None
        self.model.set_plan(None)
        self.folder_tree.set_differences(())
        self._reset_filters(PLAN_FILTERS)
        if self._ready():
            message = "两个文件夹已就绪，点击下方按钮开始扫描差异。"
        elif self.left_card.folder:
            message = "接下来选择或拖入文件夹 ②。"
        else:
            message = "接下来选择或拖入文件夹 ①。"
        self._set_status(message)
        self._refresh_controls()

    def _advance_setup(self):
        for card in (self.left_card, self.right_card):
            if card.folder is None:
                card.pick_button.click()
                return
        self._scan()

    def _ready(self):
        return self.left_card.folder is not None and self.right_card.folder is not None

    def _scan(self):
        if not self._ready() or self.future is not None:
            return
        left = self.left_card.folder
        right = self.right_card.folder
        LOG.info("扫描目录 · 文件夹 ① %s · 文件夹 ② %s", left, right)
        self.plan = None
        self.plan_applied = False
        self.result = None
        self.model.set_plan(None)
        control = ScanControl()
        self.scan_control = control
        self.scan_view = None

        def compare():
            plan = scan(left, right, backup_dir=self.backup_dir, control=control)
            LOG.info(
                "扫描完成 · %s 项差异 · %s 项相同 · %s 个文件未校验 · %s 条提示",
                len(plan.differences), plan.identical_count, plan.unverified_files, len(plan.issues),
            )
            if plan.issues:
                LOG.warning("扫描提示 · %s", "\n扫描提示 · ".join(plan.issues))
            return plan

        self._start_operation("扫描", "正在清点文件…", compare, self._show_plan, self._scan_failed)

    def _toggle_scan_pause(self):
        control = self.scan_control
        if control is None or self.future.done():
            return
        if control.snapshot().pause_state == "running":
            control.pause()
            LOG.info("暂停扫描 · 等待当前读取结束")
        else:
            control.resume()
            LOG.info("继续扫描")
        self._show_scan_progress()

    def _show_scan_progress(self):
        if self.close_after_scan:
            return
        progress = self.scan_control.snapshot()
        if progress == self.scan_view:
            return
        self.scan_view = progress
        title = {"listing": "正在清点文件", "hashing": "正在校验内容", "comparing": "正在整理差异"}[progress.phase]
        paused = progress.pause_state != "running"
        if paused:
            title = "扫描已暂停" if progress.pause_state == "paused" else "正在暂停扫描"
        self.empty_title.setText(title)
        self.empty_help.set_full_text(
            progress.path or ("正在生成同步计划…" if progress.phase == "comparing" else "正在读取所选文件夹…")
        )
        if progress.fraction is None:
            details = f"已找到 {progress.done:,} 个文件 · 清点后估算时间"
            self.setup_progress.setRange(0, 1000 if paused else 0)
            if paused:
                self.setup_progress.setValue(0)
        else:
            percent = int(progress.fraction * 100)
            unit = "路径" if progress.phase == "comparing" else "文件"
            estimate = _scan_duration(progress.remaining_seconds)
            details = f"{percent}% · {progress.done:,} / {progress.total:,} {unit} · {estimate}"
            self.setup_progress.setRange(0, 1000)
            self.setup_progress.setValue(int(progress.fraction * 1000))
        self.scan_metrics.set_full_text(details)
        self.setup_progress.setAccessibleDescription(details)
        self.scan_pause_button.setText("继续扫描" if paused else "暂停扫描")
        self.scan_pause_button.setIcon(self.scan_icons["play" if paused else "pause"])
        self.last_operation_progress = f"{title} · {details}" + (f" · {progress.path}" if progress.path else "")

    def _show_plan(self, plan, select_filename=None):
        self.plan = plan
        self.plan_applied = False
        self.result = None
        self.folder_tree.set_differences(plan.differences)
        self._reset_filters(PLAN_FILTERS)
        self._set_status("请核对计划。" if plan.differences else "扫描完成。")
        self.model.set_plan(plan)
        self._select_first(select_filename)
        self._refresh_controls()

    def _scan_failed(self, error):
        self._set_status("请检查两处文件夹后重试。")
        self._report("扫描失败", (str(error),))

    def _change_filter(self):
        checked = self.filter_group.checkedButton()
        category = checked.property("category") if checked is not None else "all"
        self.proxy.filter_by(category, self.search.text(), self.folder_tree.scope)
        self._select_first()
        self._refresh_controls()

    def _clear_view(self):
        self.folder_tree.setCurrentItem(self.folder_tree.items_by_key[""])
        self._reset_filters(RESULT_FILTERS if self.result else PLAN_FILTERS)
        self._change_filter()

    def _reset_filters(self, filters):
        with QSignalBlocker(self.search):
            self.search.clear()
        captions = {key: caption for caption, key, _ in filters}
        for key, chip in self.filter_buttons.items():
            chip.setVisible(key in captions)
            if key in captions:
                chip.set_caption(captions[key])
                chip.set_count(None)
        self.filter_buttons["all"].setChecked(True)
        self.proxy.filter_by("all", "", self.folder_tree.scope)

    def _select_first(self, filename=None):
        if not self.proxy.rowCount() or (not filename and self.table.selectionModel().hasSelection()):
            return
        row = 0
        if filename:
            for candidate in range(self.proxy.rowCount()):
                source = self.proxy.mapToSource(self.proxy.index(candidate, 0))
                entry = self.model.difference_at(source.row())
                if entry.relative_path.endswith(filename):
                    row = candidate
                    break
        self.table.selectRow(row)

    def _show_details(self):
        rows = self.table.selectionModel().selectedRows()
        self.detail.setVisible(bool(rows))
        if not rows:
            return
        source = self.proxy.mapToSource(rows[0])
        entry = self.model.difference_at(source.row())
        if entry is None:
            return
        result = self.model.file_result(source.row())
        action_index = source.siblingAtColumn(3)
        left_label, right_label = self.model.folder_headers
        descriptions = {
            Action.LEFT_TO_RIGHT: f"{left_label} → {right_label}",
            Action.RIGHT_TO_LEFT: f"{right_label} → {left_label}",
        }
        chosen = action_index.data(Qt.ItemDataRole.EditRole)
        if result:
            if result.outcome == Outcome.FAILED or result.notes:
                heading, tone = ("同步失败" if result.outcome == Outcome.FAILED else "同步提示"), "danger"
            elif result.outcome == Outcome.MOVED:
                heading, tone = "已移动", "success"
            elif result.outcome == Outcome.COPIED:
                heading, tone = "已同步", "success"
            else:
                heading, tone = "已跳过", "neutral"
            reason = action_index.data(Qt.ItemDataRole.ToolTipRole)
        elif self.model.needs_decision(source.row()):
            if entry.is_relocated:
                heading, tone = "位置不同", "relocated"
                reason = (
                    f"内容一致，位置不同：① {entry.relative_path} ↔ ② {entry.right_relative_path}。"
                    "点击「待确认」决定以哪侧位置为准。"
                )
            else:
                heading, tone = "待确认", "warning"
                reason = "两侧内容不同且修改时间接近，点击该行「待确认」选择要采用的版本。"
        elif not self.model.is_included(source.row()):
            heading, tone = "本次跳过", "neutral"
            reason = (
                "保留两侧各自路径，重新勾选即可按所选方式整理位置。" if entry.is_relocated
                else "重新勾选左侧复选框即可按当前方向参与同步。"
            )
        elif entry.is_relocated:
            heading, tone = "整理位置", "relocated"
            if Action(chosen) == Action.ALIGN_RIGHT:
                reason = f"将 {right_label} 的「{entry.right_relative_path}」移至「{entry.relative_path}」（不产生重复副本）"
            else:
                reason = f"将 {left_label} 的「{entry.relative_path}」移至「{entry.right_relative_path}」（不产生重复副本）"
        else:
            heading, tone = ("覆盖并备份", "info") if (entry.left and entry.right) else ("新增文件", "success")
            base_desc = descriptions[Action(chosen)]
            if entry.duplicate_hint:
                reason = f"{base_desc}  ·  提示：{entry.duplicate_hint}"
            else:
                reason = f"{base_desc}  ·  {entry.reason}" if entry.reason else base_desc

        self.detail_heading.setText(heading)
        if self.detail_heading.property("tone") != tone:
            self.detail_heading.setProperty("tone", tone)
            repolish(self.detail_heading)
        self.detail_text.set_full_text(Path(entry.relative_path).name, tooltip=entry.relative_path)
        self.detail_reason.set_full_text(reason)
        self.detail_reason.setToolTip(f"{entry.relative_path}\n{reason}")

    def _actions_changed(self):
        checks = self.model.folder_check_counts() if self.plan and not self.plan_applied else None
        self.folder_tree.set_check_counts(checks)
        self._select_first()
        self._refresh_controls()

    def _show_folder_summary(self):
        folder = self.folder_tree.summary
        folder_name = folder.path or "全部目录"
        prefix = f"{folder.path}  ·  " if folder.path else ""
        if self.proxy.category != "all" or self.proxy.query:
            summary_text = f"{prefix}显示 {self.proxy.rowCount():,} / {folder.total:,} 项"
        else:
            summary_text = f"{prefix}本层 {folder.direct:,}  ·  共 {folder.total:,} 项"
        self.scope_summary.set_full_text(summary_text)
        self.scope_summary.setToolTip(f"{folder_name}\n本层 {folder.direct:,} 项，含子目录共 {folder.total:,} 项")

        if self.result is None:
            checks = self.folder_tree.subtree_checks or {}
            ready = checks.get(self.folder_tree.scope, (0, 0))[1]
            _, plan_relocated = self.model.relocated_counts()
            counts = {
                "all": folder.total,
                "pending": folder.total - ready,
                "left": folder.first_only,
                "right": folder.second_only,
                "both": folder.different,
                "relocated": folder.relocated,
            }
            for _, key, _ in PLAN_FILTERS:
                chip = self.filter_buttons[key]
                if key == "relocated":
                    chip.setVisible(bool(plan_relocated))
                chip.set_count(counts[key])
        else:
            prefix = f"{self.folder_tree.scope}/" if self.folder_tree.scope else ""
            copied = skipped = review = total = 0
            for row, difference in enumerate(self.plan.differences):
                item = self.model.file_result(row)
                if item is None or (prefix and not in_folder(difference, prefix)):
                    continue
                total += 1
                copied += item.outcome in (Outcome.COPIED, Outcome.MOVED)
                skipped += item.outcome == Outcome.SKIPPED
                review += item.outcome == Outcome.FAILED or bool(item.notes)
            counts = {"all": total, "copied": copied, "skipped": skipped, "review": review}
            for _, key, _ in RESULT_FILTERS:
                self.filter_buttons[key].set_count(counts[key])

    def _refresh_controls(self):
        busy = self.future is not None
        scanning = self.scan_control is not None and busy
        has_plan = self.plan is not None
        has_differences = has_plan and bool(self.plan.differences)
        editable = bool(has_differences and not busy and not self.plan_applied)
        visible_rows = self.proxy.rowCount()
        on_home = self.left_card.folder is None and self.right_card.folder is None and not has_plan and not busy

        self.home_button.setVisible(not on_home)
        self.home_button.setEnabled(not busy)
        self.model.set_editable(editable)
        for card in (self.left_card, self.right_card):
            card.set_interactive(not busy and not self.preview)
        has_any_folder = self.left_card.folder is not None or self.right_card.folder is not None
        can_swap = has_any_folder and not busy and not self.preview
        self.swap_button.setEnabled(can_swap)
        self.swap_button.setIcon(self._swap_icons[can_swap])
        self.swap_button.setCursor(
            Qt.CursorShape.PointingHandCursor if can_swap else Qt.CursorShape.ArrowCursor
        )
        if not can_swap:
            self.swap_button.setToolTip(
                "示例预览模式不支持互换文件夹" if self.preview else "选择至少一个文件夹后可互换 ① 与 ②"
            )
        elif has_plan:
            self.swap_button.setToolTip("互换文件夹 ① 与 ②（将清空当前计划并需重新扫描）")
        else:
            self.swap_button.setToolTip("互换文件夹 ① 与 ②")
        self.versions_button.setEnabled(not busy)
        self.table.setColumnHidden(INCLUDE_COLUMN, self.plan_applied)

        self._refresh_toolbar(busy, has_plan, has_differences, editable)
        self._refresh_footer(busy, has_plan, has_differences, editable, visible_rows)
        self._refresh_empty_state(busy, scanning, has_plan, has_differences, visible_rows)
        self._show_details()

    def _refresh_toolbar(self, busy, has_plan, has_differences, editable):
        self.plan_header.setVisible(has_plan)
        self.directory_button.setVisible(has_differences)
        self.directory_button.setIcon(self._sidebar_icons[self.directory_button.isChecked()])
        self.folder_tree.setVisible(has_differences and self.directory_button.isChecked())
        self.folder_tree.setEnabled(has_differences and not busy)
        self.scope_panel.setVisible(has_differences)
        self.scope_panel.setEnabled(not busy)
        self.folder_tree.headerItem().setText(1, "项目" if self.result else "差异")
        if has_differences:
            self._show_folder_summary()

        if self.result is not None:
            self.plan_title.setText("同步结果")
        else:
            self.plan_title.setText("部分扫描结果" if has_plan and self.plan.issues else "同步计划")

        self.search.setVisible(has_differences)
        self.search.setEnabled(not busy and has_differences)
        self.find_shortcut.setEnabled(has_differences and not busy)
        _, total_relocated = self.model.relocated_counts()
        self.align_button.setVisible(editable and bool(total_relocated))
        self.align_button.setEnabled(editable and bool(total_relocated))
        self.scan_button.setVisible(has_plan)
        self.scan_button.setEnabled(self._ready() and not busy)

        scan_issues = len(self.plan.issues) if has_plan else 0
        sync_issues = len(self.result.errors) if self.result else 0
        for control, caption, total in (
            (self.issues_button, "扫描提示", scan_issues),
            (self.result_issues_button, "同步提示", sync_issues),
        ):
            control.setText(f"{caption} {total:,}")
            control.setVisible(bool(total))
            control.setEnabled(not busy)

    def _refresh_footer(self, busy, has_plan, has_differences, editable, visible_rows):
        self.footer.setVisible(has_differences or (has_plan and busy))
        show_actions = has_differences and not self.plan_applied
        scoped = has_differences and (
            visible_rows != len(self.plan.differences)
            or self.proxy.category != "all"
            or bool(self.proxy.query)
            or bool(self.folder_tree.scope)
        )
        to_right, to_left, overwrites, unresolved, moves = self.model.counts()
        copies = to_right + to_left
        count = copies + moves
        if not has_differences:
            visible_checked = visible_ready = visible_pending = 0
        elif not self.proxy.is_filtered:
            visible_checked = count
            visible_pending = unresolved
            visible_ready = len(self.plan.differences) - unresolved
        else:
            visible_checked, visible_ready, visible_pending = self._visible_selection_counts()

        # Update table header checkbox to reflect currently visible rows (including all-pending views).
        header_pending = False
        header_tooltip = "勾选或取消勾选当前列表中的可同步文件"
        if not editable or (not visible_ready and not visible_pending):
            header_state = Qt.CheckState.Unchecked
            header_enabled = False
        elif visible_ready:
            header_enabled = True
            if visible_checked == visible_ready:
                header_state = Qt.CheckState.Checked
            elif visible_checked:
                header_state = Qt.CheckState.PartiallyChecked
            else:
                header_state = Qt.CheckState.Unchecked
            if visible_pending:
                header_tooltip = "勾选或取消勾选当前列表中的可同步文件（待确认项需先选方向）"
        else:
            header_state = Qt.CheckState.Unchecked
            header_enabled = True
            header_pending = True
            header_tooltip = "当前列表均为待确认项，点击统一选择处理方向并勾选"
        self.table.horizontalHeader().set_header_check(
            header_state, header_enabled, pending=header_pending, tooltip=header_tooltip,
        )

        self.sync_button.setVisible(show_actions)
        self.reset_button.setVisible(show_actions)
        self.clear_selection_button.setVisible(show_actions)
        self.footer_divider.setVisible(show_actions)
        self.progress.setVisible(busy)

        if self.plan_applied:
            self.sync_summary.setText(self.result_summary if self.result is not None else "同步中断")
            self.pending_jump_button.hide()
        else:
            self.sync_summary.setText(f"整份计划 · {count:,} 项待同步")
            self.pending_jump_button.setVisible(bool(unresolved))
            if unresolved:
                self.pending_jump_button.setText(f"{unresolved:,} 项待确认")
                self.pending_jump_button.setEnabled(not busy)

        self.sync_button.setEnabled(editable and bool(count))
        self.reset_button.setEnabled(editable)
        self.clear_selection_button.setEnabled(editable and bool(count))

        hidden_checked = count - visible_checked if (scoped and count) else 0
        if editable:
            parts = [f"新增 {copies - overwrites:,} 项", f"覆盖并备份 {overwrites:,} 项"]
            if moves:
                parts.append(f"整理位置 {moves:,} 项")
            summary = "  ·  ".join(parts)
            if hidden_checked > 0:
                summary = f"含视图外 {hidden_checked:,} 项  ·  {summary}"
            self._set_status(summary)
        self.sync_button.setText(f"同步整个计划 ({count:,})" if hidden_checked > 0 else f"确认同步 ({count:,})")

    def _refresh_empty_state(self, busy, scanning, has_plan, has_differences, visible_rows):
        missing = next((card for card in (self.left_card, self.right_card) if card.folder is None), None)
        self.setup_scan_button.setVisible(not has_plan and not busy)
        self.setup_scan_button.setText(f"选择{missing.title}" if missing else "开始扫描差异")
        self.setup_scan_button.setIcon(self._setup_icons["folder" if missing else "scan"])
        setup_role = "primarySide2" if missing is self.right_card else "primary"
        if self.setup_scan_button.property("role") != setup_role:
            self.setup_scan_button.setProperty("role", setup_role)
            repolish(self.setup_scan_button)
        self.trust_strip.setVisible(not has_plan and not busy)

        self.setup_progress.setVisible(not has_plan and busy)
        self.scan_metrics.setVisible(scanning)
        self.scan_pause_button.setVisible(scanning)
        if not scanning:
            self.setup_progress.setRange(0, 0)

        self.clear_filters_button.setVisible(has_differences and not visible_rows and not busy)
        self.pages.setCurrentIndex(0 if visible_rows else 1)
        if visible_rows:
            return

        self.empty_diagram.setVisible(not has_plan and not scanning)
        self.empty_icon.setVisible(has_plan or scanning)
        if scanning:
            self.empty_icon.setPixmap(self.empty_symbols["scan"])
            self._show_scan_progress()
        elif has_differences:
            self.empty_icon.setPixmap(self.empty_symbols["search"])
            self.empty_title.setText("没有匹配的结果" if self.result is not None else "没有匹配的差异")
            self.empty_help.set_full_text("可以清除搜索词或切换上方筛选条件。")
        elif has_plan:
            self.empty_icon.setPixmap(self.empty_symbols["info" if self.plan.issues else "check"])
            self.empty_title.setText("部分路径未纳入比较" if self.plan.issues else "两处文件内容一致")
            self.empty_help.set_full_text(
                "已比较的文件没有差异，点击右上角「扫描提示」查看详情。" if self.plan.issues
                else f"已核对 {self.plan.identical_count:,} 个文件，内容完全一致，无需同步。"
            )
        elif busy:
            self.empty_title.setText("正在扫描差异" if self.operation == "扫描" else "正在处理")
        else:
            self.empty_title.setText("准备就绪，开始扫描" if self._ready() else "选择要比较的两个文件夹")

    def _sync(self):
        if not self.sync_button.isEnabled():
            return
        plan = self.plan
        actions = self.model.actions()
        to_right, to_left, overwrites, unresolved, moves = self.model.counts()
        LOG.info(
            "同步计划 · ① → ② %s · ② → ① %s · 覆盖前备份 %s · 整理位置 %s · 跳过 %s（待确认 %s）",
            to_right, to_left, overwrites, moves, len(actions) - to_right - to_left - moves, unresolved,
        )
        self._start_operation(
            "同步",
            "正在执行已确认的同步计划…",
            lambda: apply_sync(plan, actions, self.backup_dir, progress=self._record_progress),
            self._sync_finished,
            self._sync_failed,
        )

    def _sync_finished(self, result):
        outcome = "完成，有待处理项目" if result.errors else "完成"
        LOG.info(
            "同步%s · 已复制 %s 项 · 已整理位置 %s 项 · 已保留 %s 份旧版 · %s 条问题",
            outcome, result.copied, result.moved, result.backed_up, len(result.errors),
        )
        for error in result.errors:
            LOG.error("同步问题 · %s", error)
        self.plan_applied = True
        self.result = result
        skipped = sum(item.outcome == Outcome.SKIPPED for item in result.files)
        failed = sum(item.outcome == Outcome.FAILED for item in result.files)
        if result.moved:
            self.result_summary = (
                f"{result.copied:,} 项已复制  ·  {result.moved:,} 项已整理  ·  "
                f"{skipped:,} 项已跳过  ·  {failed:,} 项失败"
            )
        else:
            self.result_summary = f"{result.copied:,} 项已同步  ·  {skipped:,} 项已跳过  ·  {failed:,} 项失败"
        self.folder_tree.setCurrentItem(self.folder_tree.items_by_key[""])
        self._reset_filters(RESULT_FILTERS)
        self.model.set_results(result.files)
        if any(item.outcome == Outcome.FAILED or item.notes for item in result.files):
            self.filter_buttons["review"].click()
        self._set_status(
            f"已保留 {result.backed_up:,} 份文件备份。"
            + (f" 有 {len(result.errors):,} 条同步提示，可点击「同步提示」查看。" if result.errors else "")
        )

    def _sync_failed(self, error):
        self.plan_applied = True
        self.folder_tree.set_check_counts(None)
        self._set_status("同步中断，请检查两侧文件夹并重新扫描。")
        self._report("同步中断", (str(error),))

    def _show_issues(self):
        if self.plan and self.plan.issues:
            summary = (f"{self.plan.unverified_files:,} 个文件未校验",) if self.plan.unverified_files else ()
            self._report("扫描提示", (*summary, *self.plan.issues))

    def _show_sync_issues(self):
        if self.result and self.result.errors:
            self._report("同步提示", self.result.errors)

    def _report(self, title, lines):
        dialog = RoundedDialog(self, title)
        dialog.resize(620, 340)
        dialog.body.addWidget(QPlainTextEdit("\n\n".join(lines), readOnly=True), 1)
        close_btn = button("关闭", dialog.accept)
        close_btn.setFixedHeight(34)
        dialog.body.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.exec()
        dialog.deleteLater()

    def _show_about(self):
        dialog = AboutDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def _show_versions(self):
        dialog = RoundedDialog(self, "文件备份")
        dialog.setFixedWidth(480)
        hint = label("打开批次中的「清单.jsonl」可查看原目录和已备份文件，再将所需文件复制回原位置。旧批次按 left（①）和 right（②）查找。", "muted")
        hint.setWordWrap(True)
        dialog.body.addWidget(hint)
        shown_path = "示例文件的备份保存在临时文件夹中。" if self.preview else str(self.backup_dir)
        path_box = QLineEdit(shown_path, readOnly=True)
        path_box.setFixedHeight(34)
        dialog.body.addWidget(path_box)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 4, 0, 0)
        controls.setSpacing(8)
        open_button = button("打开备份文件夹", self._open_versions, "", "folder_open", T.INK_SECONDARY, 15)
        clean_button = button("清理备份…", lambda: self._confirm_cleanup(dialog), "ghostDanger")
        open_button.setEnabled(not self.preview)
        clean_button.setEnabled(not self.preview)
        close_btn = button("关闭", dialog.accept)
        for ctrl in (open_button, clean_button, close_btn):
            ctrl.setFixedHeight(34)
        controls.addWidget(open_button)
        controls.addWidget(clean_button)
        controls.addStretch(1)
        controls.addWidget(close_btn)
        dialog.body.addLayout(controls)
        dialog.exec()
        dialog.deleteLater()

    def _open_versions(self):
        try:
            open_versions_folder(self.backup_dir)
        except Exception as error:
            self._report("无法打开备份文件夹", (str(error),))

    def _open_log(self):
        if not LOG_FILE.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_FILE))):
            self._message(self, "运行日志", f"无法打开日志文件。位置为 {LOG_FILE}")

    def _message(self, parent, title, message, confirm=None, destructive=False):
        popup = RoundedDialog(parent, title)
        popup.setFixedWidth(440)
        body = label(message, "muted")
        body.setWordWrap(True)
        popup.body.addWidget(body)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 6, 0, 0)
        actions.setSpacing(8)
        actions.addStretch(1)
        default = button("取消", popup.reject) if confirm else button("关闭", popup.accept)
        default.setFixedHeight(34)
        actions.addWidget(default)
        if confirm:
            accept = button(confirm, popup.accept, "danger" if destructive else "primary")
            accept.setFixedHeight(34)
            accept.setAutoDefault(False)
            button_width = max(88, default.sizeHint().width(), accept.sizeHint().width())
            default.setFixedWidth(button_width)
            accept.setFixedWidth(button_width)
            actions.addWidget(accept)
        else:
            default.setMinimumWidth(84)
        default.setDefault(True)
        default.setFocus()
        popup.body.addLayout(actions)
        result = popup.exec()
        popup.deleteLater()
        return result == QDialog.DialogCode.Accepted

    def _confirm_cleanup(self, dialog):
        if self._message(
            dialog,
            "清理备份",
            "将已完成批次的旧版本备份移到系统废纸篓或回收站？此操作不会影响同步文件夹中的现有文件。",
            "移至回收站",
            destructive=True,
        ):
            dialog.accept()
            backup_dir = self.backup_dir
            self._start_operation(
                "清理备份",
                "正在移动备份…",
                lambda: move_versions_to_trash(backup_dir),
                self._cleanup_finished,
                self._cleanup_failed,
            )

    def _cleanup_finished(self, count):
        message = f"已将 {count:,} 批备份移到系统废纸篓或回收站。" if count else "当前没有已完成的可清理备份批次。"
        LOG.info("清理备份完成 · %s", message)
        if self.plan is None:
            self._set_status(
                "两个文件夹已就绪，点击下方按钮开始扫描差异。" if self._ready()
                else "先扫描并核对差异，覆盖前会自动备份旧版本。"
            )
        elif not self.plan.differences or self.plan_applied:
            self._set_status(message)
        self._message(self, "备份清理完成", message)

    def _cleanup_failed(self, error):
        self._set_status("备份清理未完成。")
        self._report("备份清理未完成", (str(error),))

    def _record_progress(self, text):
        with self.progress_lock:
            self.progress_text = text

    def _set_status(self, message):
        self.status.set_full_text(message)
        if self.plan is None:
            self.empty_help.set_full_text(message)

    def _start_operation(self, operation, message, work, finished, failed):
        self._record_progress(None)
        self._set_status(message)
        self.operation = operation
        self.operation_started = monotonic()
        self.next_progress_log = self.operation_started + 2
        self.last_operation_progress = message
        LOG.info("%s开始", operation)
        self.future = self.executor.submit(work)
        self.operation_finished = finished
        self.operation_failed = failed
        self._refresh_controls()
        self.poll_timer.start()

    def _poll_operation(self):
        with self.progress_lock:
            message, self.progress_text = self.progress_text, None
        if message:
            self._set_status(message)
            self.last_operation_progress = message
        if self.scan_control is not None:
            self._show_scan_progress()
        if not self.future.done():
            now = monotonic()
            if (
                not self.close_after_scan
                and now >= self.next_progress_log
                and (self.scan_view is None or self.scan_view.pause_state == "running")
            ):
                LOG.info(
                    "%s进行中 · 已用时 %.0f 秒 · %s",
                    self.operation, now - self.operation_started, self.last_operation_progress,
                )
                self.next_progress_log = now + 2
            return
        self.poll_timer.stop()
        future, self.future = self.future, None
        scan_control = self.scan_control
        self.scan_control = self.scan_view = None
        if self.close_after_scan:
            self.close()
            return
        try:
            result = future.result()
        except Exception as error:
            LOG.error("%s失败 · %s", self.operation, error, exc_info=True)
            self.operation_failed(error)
        else:
            metrics = scan_control.metrics() if scan_control is not None else None
            if metrics is not None:
                LOG.info(
                    "扫描耗时 · 清点 %.2f 秒 · 校验 %.2f 秒 · 整理 %.2f 秒 · %s 个文件 · 已读取 %s 字节",
                    metrics.listing_seconds, metrics.hashing_seconds, metrics.comparing_seconds,
                    f"{metrics.files:,}", f"{metrics.bytes_read:,}",
                )
                if os.name == "nt":
                    LOG.info(
                        "Windows 文件打开 · 直接打开 %s · 兼容方式 %s",
                        f"{metrics.windows_direct:,}", f"{metrics.windows_fallback:,}",
                    )
            self.operation_finished(result)
        self._refresh_controls()

    def closeEvent(self, event):
        if self.future is not None:
            if self.scan_control is not None:
                self.close_after_scan = True
                self.scan_control.cancel()
                self.scan_pause_button.setEnabled(False)
                self.empty_title.setText("正在停止扫描")
                self._set_status("当前读取结束后将关闭窗口。")
                LOG.info("停止扫描 · 正在关闭窗口")
            else:
                self._set_status("请等待当前操作完成后关闭窗口。")
            event.ignore()
            return
        self.executor.shutdown(wait=False)
        super().closeEvent(event)


def create_application(theme_mode=None):
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(app_icon_pixmap(size))
    app.setWindowIcon(icon)
    app.setStyle("Fusion")
    families = QFontDatabase.families()
    preferred = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"
    base_font = QFont(preferred) if preferred in families else QFont(app.font())
    base_font.setPixelSize(13)
    app.setFont(base_font)
    apply_theme(app, theme_mode if theme_mode is not None else load_theme_mode())
    app.installEventFilter(ButtonFocusFilter(app))
    return app


def preview_window(base):
    left, right, backup = base / "文件夹 ①", base / "文件夹 ②", base / "旧版本"
    left.mkdir()
    right.mkdir()
    base_time = datetime.fromisoformat("2026-11-24T16:48:00+08:00").timestamp()
    samples = (
        ("项目资料/交付清单.xlsx", ((93_168, 1800, b"L"), (90_028, 0, b"R"))),
        ("会议纪要/项目周会.md", ((12_842, 3120, b"M"), None)),
        ("项目资料/文档/操作手册.pdf", ((740_018, -10440, b"A"), (801_642, 1200, b"B"))),
        ("品牌素材/产品演示.mov", (None, (18_682_170, -15600, b"V"))),
        ("项目资料/报价单.xlsx", ((25_552, -3600, b"X"), (26_080, -3600, b"Y"))),
        ("项目资料/交付/活动图片/现场照片 03.jpg", ((3_215_088, -32400, b"P"), None)),
        ("项目资料/交付/素材清单.csv", (None, (8_124, -61020, b"C"))),
        ("项目资料/归档/合同模板.docx", ((48_320, -7200, b"T"), None)),
        ("合同模板.docx", (None, (48_320, -7200, b"T"))),
        ("归档/项目说明.txt", ((2905, -18000, b"I"), (2905, -18000, b"I"))),
        ("归档/设计说明.md", ((4620, -21900, b"D"), (4620, -21900, b"D"))),
    )
    for relative_path, versions in samples:
        for folder, version in zip((left, right), versions):
            if version is None:
                continue
            length, offset, first_byte = version
            path = folder / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as handle:
                handle.write(first_byte)
                handle.truncate(length)
            os.utime(path, (base_time + offset, base_time + offset))

    window = SyncWindow(preview=True, backup_dir=backup)
    window.left_card.set_folder(left, "~/文档/工作资料")
    window.right_card.set_folder(right, "~/归档/工作资料")
    window._show_plan(scan(left, right, backup_dir=backup), select_filename="交付清单.xlsx")
    return window


def main():
    parser = argparse.ArgumentParser(description=f"{APP_NAME}桌面应用")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    parser.add_argument("--preview", action="store_true", help="用隔离的示例文件预览同步界面")
    options = parser.parse_args()
    configure_logging()
    LOG.info(
        "应用启动 · 版本 %s · %s · 运行日志 %s",
        APP_VERSION, "示例预览" if options.preview else "等待选择文件夹", LOG_FILE,
    )
    LOG.info("运行环境 · Python %s", sys.version.split()[0])
    mode = load_theme_mode()
    app = create_application(mode)
    if options.preview:
        with TemporaryDirectory(prefix="one-sync-qt-preview-") as temporary:
            window = preview_window(Path(temporary))
            window.show()
            return app.exec()
    window = SyncWindow(theme_mode=mode)
    window.show()
    return app.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        LOG.exception("应用启动失败")
        raise
