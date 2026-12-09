"""Reusable Qt widgets and feature dialogs (about/updates, logs, version restore, ignore rules, confirmations)."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from typing import Callable, Optional

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import QObject, QRect, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSplitter,
    QSplitterHandle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from app_runtime import (
    APP_NAME, APP_RELEASES_URL, APP_REPO, APP_REPO_URL, APP_VERSION, LOG, LOG_DIR, LOG_FILE,
    format_size, runtime_mode_label,
)
from app_updater import (
    UpdateCancelled, apply_windows_portable_update, default_download_dir, download_asset,
    fetch_latest_release, find_portable_launcher, format_release_notes, is_newer_version,
    reveal_in_file_manager, select_asset,
)
from qt_style import (
    IGNORE_PRESETS, RoundedDialog, T, app_icon_pixmap, interface_icon,
    normalize_ignore_patterns, set_dynamic_property,
)
from sync_versions import BackupEntry, list_backup_entries, open_local_folder, open_versions_folder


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


class OperationSignals(QObject):
    """Thread-safe signal bridge delivering worker completion and errors to `SyncWindow`."""

    completed = Signal(object, object)
    failed = Signal(object)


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
        set_dynamic_property(self.path_label, "role", "path")
        self.path_label.set_full_text(shown)
        self.pick_button.setText("更换")
        self._sync_cursor()
        self.changed.emit()

    def clear_folder(self):
        self.folder = None
        self.display_name = self.title
        self.heading.set_full_text("未选择文件夹")
        set_dynamic_property(self.path_label, "role", "pathEmpty")
        self.path_label.set_full_text("点击选择，或拖入文件夹")
        self.pick_button.setText("选择")
        self._sync_cursor()

    def _set_card_state(self, key, value):
        set_dynamic_property(self, key, bool(value))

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


def show_message_dialog(parent, title: str, message: str, confirm=None, destructive: bool = False) -> bool:
    popup = RoundedDialog(parent, title)
    popup.setFixedWidth(452)
    body = label(message, "muted")
    body.setWordWrap(True)
    body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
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


def show_report_dialog(
    parent, title: str, lines, *, extra_action: Optional[tuple[str, Callable[[], None]]] = None
) -> None:
    dialog = RoundedDialog(parent, title)
    dialog.resize(620, 350)
    dialog.body.addWidget(QPlainTextEdit("\n\n".join(lines), readOnly=True), 1)
    footer = QHBoxLayout()
    footer.setContentsMargins(0, 2, 0, 0)
    footer.setSpacing(8)
    if extra_action is not None:
        caption, callback = extra_action
        extra_btn = button(caption, callback, "", "folder_open", T.INK_SECONDARY, 14)
        extra_btn.setFixedHeight(34)
        footer.addWidget(extra_btn)
    footer.addStretch(1)
    close_btn = button("关闭", dialog.accept)
    close_btn.setFixedHeight(34)
    footer.addWidget(close_btn)
    dialog.body.addLayout(footer)
    dialog.exec()
    dialog.deleteLater()


class LogDialog(RoundedDialog):
    """Built-in session log viewer with live refresh and log-folder shortcut."""

    def __init__(self, parent=None, *, log_file: Path = LOG_FILE, log_dir: Path = LOG_DIR):
        super().__init__(parent, "运行日志")
        self.resize(660, 420)
        self._log_file = Path(log_file)
        self._log_dir = Path(log_dir)

        path_label = SingleLineLabel(f"当前日志：{self._log_file}", "quiet", elide=Qt.TextElideMode.ElideMiddle)
        self.body.addWidget(path_label)

        self.viewer = QPlainTextEdit(readOnly=True)
        self.body.addWidget(self.viewer, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)
        refresh_btn = button("刷新", self.reload_log, "", "refresh", T.INK_SECONDARY, 14)
        folder_btn = button("打开日志文件夹", self._open_log_dir, "", "folder_open", T.INK_SECONDARY, 14)
        close_btn = button("关闭", self.accept)
        for ctrl in (refresh_btn, folder_btn, close_btn):
            ctrl.setFixedHeight(34)
        footer.addWidget(refresh_btn)
        footer.addWidget(folder_btn)
        footer.addStretch(1)
        footer.addWidget(close_btn)
        self.body.addLayout(footer)
        self.reload_log()

    def reload_log(self) -> None:
        try:
            text = self._log_file.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            text = f"尚未生成或无法读取当前日志文件（{error}）。\n路径：{self._log_file}"
        self.viewer.setPlainText(text)
        self.viewer.moveCursor(QTextCursor.MoveOperation.End)

    def _open_log_dir(self) -> None:
        try:
            open_local_folder(self._log_dir)
        except Exception as error:
            show_message_dialog(self, "无法打开日志文件夹", str(error))


class VersionsDialog(RoundedDialog):
    """Backup manager listing backed-up files with one-click verified restore and trash cleanup."""

    def __init__(
        self, parent, *, backup_dir: Path, preview: bool, on_request_cleanup: Callable[["VersionsDialog"], None],
        on_restore: Callable[[BackupEntry], None],
    ):
        super().__init__(parent, "文件备份")
        self.resize(680, 430)
        self._backup_dir = Path(backup_dir)
        self._preview = preview
        self._on_restore = on_restore
        self._entries: tuple[BackupEntry, ...] = ()

        hint = label(
            "覆盖前保存的旧版本文件如下。选中任一记录可经 SHA-256 校验后安全还原回原位置（若原位置当前文件不同，会先自动归档当前版本）。",
            "muted",
        )
        hint.setWordWrap(True)
        self.body.addWidget(hint)

        shown_path = "示例文件的备份保存在临时文件夹中。" if preview else str(self._backup_dir)
        path_box = QLineEdit(shown_path, readOnly=True)
        path_box.setFixedHeight(32)
        self.body.addWidget(path_box)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(("备份时间", "原侧", "文件相对路径", "大小"))
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemSelectionChanged.connect(self._sync_buttons)
        self.body.addWidget(self.tree, 1)

        self.empty_label = label("当前暂无旧版本备份记录。", "quiet")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.body.addWidget(self.empty_label)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 4, 0, 0)
        controls.setSpacing(8)
        self.restore_button = button("还原选中备份", self._restore_selected, "primary", "restore", "#FFFFFF", 14)
        self.reveal_button = button("定位备份文件", self._reveal_selected, "", "folder_open", T.INK_SECONDARY, 14)
        self.open_button = button("打开备份文件夹", self._open_folder, "", "folder_open", T.INK_SECONDARY, 14)
        self.clean_button = button("清理备份…", lambda: on_request_cleanup(self), "stopDanger")
        close_btn = button("关闭", self.accept)
        for ctrl in (self.restore_button, self.reveal_button, self.open_button, self.clean_button, close_btn):
            ctrl.setFixedHeight(34)
        self.open_button.setEnabled(not preview)
        self.clean_button.setEnabled(not preview)
        controls.addWidget(self.restore_button)
        controls.addWidget(self.reveal_button)
        controls.addWidget(self.open_button)
        controls.addWidget(self.clean_button)
        controls.addStretch(1)
        controls.addWidget(close_btn)
        self.body.addLayout(controls)
        self.reload_entries()

    def reload_entries(self) -> None:
        warnings = []
        self._entries = list_backup_entries(self._backup_dir, warnings=warnings)
        self.tree.clear()
        side_names = {"left": "文件夹 ①", "right": "文件夹 ②", "restored": "还原前归档"}
        for idx, entry in enumerate(self._entries):
            side_label = side_names.get(entry.side, entry.side)
            item = QTreeWidgetItem((
                entry.created_at,
                side_label,
                entry.relative_path,
                format_size(entry.size),
            ))
            item.setData(0, Qt.ItemDataRole.UserRole, idx)
            status_note = "" if entry.complete else "\n（此批次存在未完成记录，不会被自动清理）"
            item.setToolTip(2, f"原位置：{entry.source_path}\n备份文件：{entry.backup_file}{status_note}")
            self.tree.addTopLevelItem(item)
        has_items = bool(self._entries)
        self.tree.setVisible(has_items)
        if warnings:
            prefix = "" if has_items else "当前暂无可用旧版本备份记录。"
            self.empty_label.setText(f"{prefix}已跳过 {len(warnings)} 条异常记录（{warnings[0]}）")
            self.empty_label.setAlignment(Qt.AlignmentFlag.AlignLeft if has_items else Qt.AlignmentFlag.AlignCenter)
        else:
            self.empty_label.setText("当前暂无旧版本备份记录。")
            self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setToolTip("\n".join(warnings))
        self.empty_label.setVisible(bool(warnings) or not has_items)
        if has_items:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._sync_buttons()

    def _selected_entry(self) -> Optional[BackupEntry]:
        current = self.tree.currentItem()
        if current is None:
            return None
        idx = current.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None and 0 <= idx < len(self._entries):
            return self._entries[idx]
        return None

    def _sync_buttons(self) -> None:
        has_sel = self._selected_entry() is not None and not self._preview
        self.restore_button.setEnabled(has_sel)
        self.reveal_button.setEnabled(has_sel)

    def _open_folder(self) -> None:
        try:
            open_versions_folder(self._backup_dir)
        except Exception as error:
            show_report_dialog(self, "无法打开备份文件夹", (str(error),))

    def _reveal_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        try:
            reveal_in_file_manager(entry.backup_file)
        except Exception as error:
            show_message_dialog(self, "无法定位备份文件", str(error))

    def _restore_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        if not show_message_dialog(
            self,
            "还原旧版本文件",
            f"确认将备份「{entry.relative_path}」还原到原路径？\n{entry.source_path}\n\n若原路径当前存在不同内容的文件，将先自动归档到新备份批次。",
            confirm="确认还原",
        ):
            return
        self.accept()
        self._on_restore(entry)



class IgnoreRulesDialog(RoundedDialog):
    """Dialog for editing custom ignore patterns and toggling common ignore presets."""

    def __init__(self, parent, patterns: tuple[str, ...]):
        super().__init__(parent, "忽略规则")
        self.resize(500, 390)
        self.result_patterns: Optional[tuple[str, ...]] = None

        desc = label(
            "匹配规则的文件或文件夹将在扫描时自动跳过（不区分大小写，每行一条；支持 * 通配符，以 / 结尾仅匹配文件夹）。",
            "muted",
        )
        desc.setWordWrap(True)
        self.body.addWidget(desc)

        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(6)
        preset_row.addWidget(label("快捷添加：", "quiet"))
        for title, items in IGNORE_PRESETS:
            btn = button(f"+ {title}", lambda _=False, rules=items: self._append_preset(rules), "small")
            btn.setFixedHeight(28)
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        self.body.addLayout(preset_row)

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("例如：\n~$*\n.git/\nnode_modules/\n*.tmp")
        self.editor.setPlainText("\n".join(patterns))
        self.body.addWidget(self.editor, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.setSpacing(8)
        clear_btn = button("清空规则", self.editor.clear, "ghostDanger")
        cancel_btn = button("取消", self.reject)
        save_btn = button("保存规则", self._save, "primary", "check", "#FFFFFF", 14)
        for ctrl in (clear_btn, cancel_btn, save_btn):
            ctrl.setFixedHeight(34)
        footer.addWidget(clear_btn)
        footer.addStretch(1)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        self.body.addLayout(footer)

    def _append_preset(self, rules: tuple[str, ...]) -> None:
        existing = [line.strip() for line in self.editor.toPlainText().splitlines() if line.strip()]
        seen = set(existing)
        for rule in rules:
            if rule not in seen:
                existing.append(rule)
                seen.add(rule)
        self.editor.setPlainText("\n".join(existing))

    def _save(self) -> None:
        self.result_patterns = normalize_ignore_patterns(self.editor.toPlainText().splitlines())
        self.accept()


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

    def _host_busy(self) -> bool:
        host = self.parentWidget()
        return bool(host is not None and getattr(host, "future", None) is not None)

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
        set_dynamic_property(self.status_badge, "tone", tone)

    def _set_primary_style(self, text: str, role: str, icon_name: str = "") -> None:
        self.primary_action_button.setText(text)
        set_dynamic_property(self.primary_action_button, "role", role)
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
        self.primary_action_button.setEnabled(True)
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
                if self._host_busy():
                    self.primary_action_button.setEnabled(False)
                    self.primary_action_button.setToolTip("请等待当前扫描或同步完成后再应用更新")
                else:
                    self.primary_action_button.setToolTip("")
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
            self._set_primary_style("立即重启生效", "primary", "refresh")
            if self._host_busy():
                self.primary_action_button.setEnabled(False)
                self.primary_action_button.setToolTip("请等待当前扫描或同步完成后再重启")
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
            if self._host_busy():
                return
            launcher = self._portable_launcher
            self.accept()
            host = self.parentWidget()
            if host is not None and host.close() and launcher is not None and launcher.is_file():
                try:
                    subprocess.Popen([str(launcher)], cwd=str(launcher.parent))
                except OSError as error:
                    LOG.warning("自动重启免安装版失败 · %s", error)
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
        if self._can_apply_portable_update() and self._host_busy():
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
