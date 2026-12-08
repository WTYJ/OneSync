"""Reusable Qt widgets and feature dialogs (logs, version restore, ignore rules, confirmations)."""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSizePolicy, QSplitter,
    QSplitterHandle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from app_runtime import LOG_DIR, LOG_FILE
from app_updater import format_size, reveal_in_file_manager
from qt_style import IGNORE_PRESETS, RoundedDialog, T, interface_icon, repolish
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
    """Thread-safe signal bridge delivering worker progress and completion to `SyncWindow`."""

    progress = Signal(str)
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
        self.clean_button = button("清理备份…", lambda: on_request_cleanup(self), "ghostDanger")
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
        cleaned = []
        seen = set()
        for raw in self.editor.toPlainText().splitlines():
            text = raw.strip()
            if text and not text.startswith("#") and text not in seen:
                seen.add(text)
                cleaned.append(text)
        self.result_patterns = tuple(cleaned)
        self.accept()
