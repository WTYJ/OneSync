"""A directory tree derived from the file differences in a sync plan."""

from dataclasses import dataclass

from PySide6.QtCore import QModelIndex, QRect, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QRegion
from PySide6.QtWidgets import (
    QHeaderView, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTreeWidget, QTreeWidgetItem,
)

from qt_style import T, draw_chevron, draw_sync_checkbox, interface_icon


_PENDING_ROLE = Qt.ItemDataRole.UserRole + 1


@dataclass
class FolderSummary:
    path: str
    direct: int = 0
    first_only: int = 0
    second_only: int = 0
    different: int = 0
    relocated: int = 0

    @property
    def total(self):
        return self.first_only + self.second_only + self.different + self.relocated


def difference_paths(difference):
    paths = ((difference.key, difference.relative_path),)
    if difference.is_relocated:
        return paths + ((difference.right_key, difference.right_relative_path),)
    return paths


def folder_lineage(folder):
    """Yield the current directory and each ancestor up to the sync root."""
    while folder:
        yield folder
        folder = folder.rpartition("/")[0]
    yield ""


def in_folder(difference, prefix):
    return difference.key.startswith(prefix) or (
        difference.right_key is not None and difference.right_key.startswith(prefix)
    )


def summarize_folders(differences):
    folders = {"": FolderSummary("")}
    for difference in differences:
        if difference.is_relocated:
            kind = "relocated"
        elif difference.right is None:
            kind = "first_only"
        elif difference.left is None:
            kind = "second_only"
        else:
            kind = "different"
        direct = set()
        counted = set()
        for file_key, file_path in difference_paths(difference):
            folder = file_key.rpartition("/")[0]
            display = file_path.rpartition("/")[0]
            for key, path in zip(folder_lineage(folder), folder_lineage(display)):
                if key in counted:
                    break
                counted.add(key)
                if key not in folders:
                    folders[key] = FolderSummary(path)
                summary = folders[key]
                setattr(summary, kind, getattr(summary, kind) + 1)
            if folder not in direct:
                folders[folder].direct += 1
                direct.add(folder)
    return folders


def _tree_row_bg(tree, index, selected):
    if selected:
        return QColor(T.SELECTION_BG)
    if (
        tree is not None
        and tree.hovered_index.isValid()
        and index.siblingAtColumn(0) == tree.hovered_index.siblingAtColumn(0)
    ):
        return QColor(T.BG_HOVER)
    return QColor(T.BG_SUBTLE)


class FolderNameDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        widget = styled.widget or self.parent()
        style = widget.style()
        selected = bool(styled.state & QStyle.StateFlag.State_Selected)
        bg = _tree_row_bg(widget if isinstance(widget, FolderTree) else None, index, selected)

        painter.save()
        painter.fillRect(option.rect, bg)
        if selected and option.rect.left() == 0:
            painter.fillRect(QRect(0, option.rect.top(), 3, option.rect.height()), QColor(T.ACCENT))
        painter.restore()

        state = index.data(Qt.ItemDataRole.CheckStateRole)
        styled.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus)
        if selected:
            styled.palette.setColor(styled.palette.ColorRole.Text, QColor(T.ACCENT_TEXT))
        else:
            key = index.data(Qt.ItemDataRole.UserRole)
            styled.palette.setColor(styled.palette.ColorRole.Text, QColor(T.INK if not key else T.INK_SECONDARY))

        if state is None:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, widget)
            return

        indicator = style.subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, styled, widget)
        # Preserve native tree layout and checkbox hit area while painting our custom checkbox.
        painter.save()
        painter.setClipRegion(QRegion(styled.rect).subtracted(QRegion(indicator)), Qt.ClipOperation.IntersectClip)
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, widget)
        painter.restore()

        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsUserCheckable and styled.state & QStyle.StateFlag.State_Enabled)
        pending = bool(index.data(_PENDING_ROLE)) and bool(styled.state & QStyle.StateFlag.State_Enabled)
        hovered = (
            enabled
            and isinstance(widget, FolderTree)
            and widget.hovered_index.isValid()
            and index.siblingAtColumn(0) == widget.hovered_index.siblingAtColumn(0)
        )
        draw_sync_checkbox(painter, indicator.center(), Qt.CheckState(state), enabled, hovered=hovered, pending=pending)


class FolderCountDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        text = styled.text
        widget = styled.widget or self.parent()
        selected = bool(styled.state & QStyle.StateFlag.State_Selected)
        bg = _tree_row_bg(widget if isinstance(widget, FolderTree) else None, index, selected)

        painter.save()
        painter.fillRect(option.rect, bg)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(styled.font)
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        width = min(option.rect.width() - 10, max(22, QFontMetrics(font).horizontalAdvance(text) + 12))
        rect = QRectF(option.rect.right() - width - 12, option.rect.center().y() - 9.5, width, 19)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(T.COUNT_SELECTED_BG if selected else T.COUNT_BG))
        painter.drawRoundedRect(rect, 9.5, 9.5)
        painter.setFont(font)
        painter.setPen(QColor(T.ACCENT_TEXT if selected else T.COUNT_FG))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class FolderTree(QTreeWidget):
    directory_toggled = Signal(str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("folderTree")
        self.setAccessibleName("按目录查看文件差异")
        self.setHeaderLabels(("目录", "差异"))
        self.setUniformRowHeights(True)
        self.setMouseTracking(True)
        self.setIndentation(22)
        self.setIconSize(QSize(16, 16))
        self.setAnimated(False)
        self._build_icons()
        self.setMinimumWidth(168)
        self.header().setFixedHeight(34)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.setColumnWidth(1, 58)
        self.headerItem().setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setItemDelegateForColumn(0, FolderNameDelegate(self))
        self.setItemDelegateForColumn(1, FolderCountDelegate(self))
        self.hovered_index = QModelIndex()
        self.items_by_key = {}
        self.summaries = {}
        self.subtree_checks = None
        self.itemChanged.connect(self._item_changed)
        self.currentItemChanged.connect(self._update_selected_icons)
        self.set_differences(())

    def _build_icons(self):
        self.folder_icon = interface_icon("folder", 16, T.MUTED)
        self.folder_selected_icon = interface_icon("folder", 16, T.ACCENT)
        self.root_icon = interface_icon("folders", 16, T.ACCENT)

    def refresh_theme(self):
        self._build_icons()
        current = self.currentItem()
        with QSignalBlocker(self):
            for key, item in self.items_by_key.items():
                if not key:
                    item.setIcon(0, self.root_icon)
                else:
                    item.setIcon(0, self.folder_selected_icon if item is current else self.folder_icon)
        self.viewport().update()
        self.header().viewport().update()

    def mouseMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index != self.hovered_index:
            self.hovered_index = index
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self.hovered_index.isValid():
            self.hovered_index = QModelIndex()
            self.viewport().update()
        super().leaveEvent(event)

    def drawBranches(self, painter, rect, index):
        selected = self.selectionModel().isSelected(index)
        bg = _tree_row_bg(self, index, selected)
        painter.save()
        painter.fillRect(rect, bg)
        if selected:
            painter.fillRect(QRect(0, rect.top(), 3, rect.height()), QColor(T.ACCENT))
        if self.model().hasChildren(index):
            direction = "down" if self.isExpanded(index) else "right"
            draw_chevron(painter, rect.right() - 8.5, rect.center().y() + 0.5, direction, T.ACCENT if selected else T.MUTED, size=3.2, width=1.5)
        painter.restore()

    def _update_selected_icons(self, current, previous):
        with QSignalBlocker(self):
            for item, active in ((previous, False), (current, True)):
                if item is None:
                    continue
                if item.data(0, Qt.ItemDataRole.UserRole):
                    item.setIcon(0, self.folder_selected_icon if active else self.folder_icon)

    @property
    def scope(self):
        selected = self.currentItem()
        return selected.data(0, Qt.ItemDataRole.UserRole) if selected is not None else ""

    @property
    def summary(self):
        return self.summaries[self.scope]

    def set_differences(self, differences):
        selected = self.scope
        expanded = {key for key, item in self.items_by_key.items() if item.isExpanded()}
        self.summaries = summarize_folders(differences)
        self.subtree_checks = None
        self.hovered_index = QModelIndex()
        self.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self):
                self.clear()
                self.items_by_key.clear()
                for key in sorted(self.summaries, key=lambda path: (path.count("/") + bool(path), path)):
                    summary = self.summaries[key]
                    name = summary.path.rpartition("/")[2] or "全部目录"
                    parent = self.items_by_key[key.rpartition("/")[0]] if key else self
                    item = QTreeWidgetItem(parent, (name, f"{summary.total:,}"))
                    item.setIcon(0, self.folder_icon if key else self.root_icon)
                    if not key:
                        title_font = QFont(self.font())
                        title_font.setWeight(QFont.Weight.DemiBold)
                        item.setFont(0, title_font)
                    item.setData(0, Qt.ItemDataRole.UserRole, key)
                    item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    item.setToolTip(0, summary.path or "查看整个同步计划")
                    item.setToolTip(1, f"本层 {summary.direct:,} 项，含子目录共 {summary.total:,} 项")
                    self.items_by_key[key] = item
                    item.setExpanded(not key or key in expanded)
                current = self.items_by_key.get(selected, self.items_by_key[""])
                if current.data(0, Qt.ItemDataRole.UserRole):
                    current.setIcon(0, self.folder_selected_icon)
                self.setCurrentItem(current)
                self.scrollToItem(current)
        finally:
            self.setUpdatesEnabled(True)

    def set_check_counts(self, counts):
        previous = self.subtree_checks
        if counts is None and previous is None:
            return

        with QSignalBlocker(self):
            for key, item in self.items_by_key.items():
                path = self.summaries[key].path or "查看整个同步计划"
                if counts is None:
                    item.setData(0, Qt.ItemDataRole.CheckStateRole, None)
                    item.setData(0, _PENDING_ROLE, False)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                    item.setToolTip(0, path)
                    continue

                checked, ready = counts.get(key, (0, 0))
                if previous is not None and previous.get(key, (0, 0)) == (checked, ready):
                    continue

                state = Qt.CheckState.Unchecked
                flags = item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable
                if ready:
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
                    if checked == ready:
                        state = Qt.CheckState.Checked
                    elif checked:
                        state = Qt.CheckState.PartiallyChecked
                pending = self.summaries[key].total - ready
                all_pending = ready == 0 and pending > 0
                item.setData(0, _PENDING_ROLE, all_pending)
                item.setFlags(flags)
                item.setCheckState(0, state)
                if all_pending:
                    item.setToolTip(0, f"{path}\n含子目录 · 共 {pending:,} 项待确认（选中目录后可在右侧统一选方向）")
                else:
                    tip = f"{path}\n含子目录 · 已勾选 {checked:,} / 可勾选 {ready:,} 项"
                    item.setToolTip(0, tip + (f"，待确认 {pending:,} 项" if pending else ""))
        self.subtree_checks = counts

    def _item_changed(self, item, column):
        if column == 0 and self.subtree_checks is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            folder = item.data(0, Qt.ItemDataRole.UserRole)
            self.directory_toggled.emit(folder, item.checkState(0) == Qt.CheckState.Checked)
