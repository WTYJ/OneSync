"""Qt difference table for reviewing and editing a sync plan."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel, QEvent, QModelIndex, QPersistentModelIndex, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHeaderView, QStyle, QStyledItemDelegate, QTableView, QToolTip

from qt_style import RoundedMenu, T, draw_chevron, draw_sync_checkbox, interface_icon
from qt_folders import difference_paths, folder_lineage, in_folder
from sync_engine import Action, Outcome


SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_SECONDARY_ROLE = SORT_ROLE + 1
_DIFFERENCE_ROLE = SORT_ROLE + 2
_RESULT_ROLE = SORT_ROLE + 3
_INCLUDED_ROLE = SORT_ROLE + 4
_NEWER_ROLE = SORT_ROLE + 5
_PENDING_ROLE = SORT_ROLE + 6
_RELOCATED_ROLE = SORT_ROLE + 7
_IGNORED_ROLE = SORT_ROLE + 8
_EDITABLE_ROLE = SORT_ROLE + 9
_ACTION_COLUMN = 3
INCLUDE_COLUMN = 4
IGNORE_COLUMN = 5
_HEADERS = ("文件", "文件夹 ①", "文件夹 ②", "同步方式", "同步", "忽略")
_ACTION_LABELS = {
    Action.LEFT_TO_RIGHT: "用 ① 补齐 ②",
    Action.RIGHT_TO_LEFT: "用 ② 补齐 ①",
}
_VERSION_LABELS = {Action.LEFT_TO_RIGHT: "采用 ① 版本", Action.RIGHT_TO_LEFT: "采用 ② 版本"}
_ALIGN_LABELS = {Action.ALIGN_RIGHT: "按 ① 位置整理 ②", Action.ALIGN_LEFT: "按 ② 位置整理 ①"}
_MENU_HINTS = {
    Action.LEFT_TO_RIGHT: "① → ②",
    Action.RIGHT_TO_LEFT: "② → ①",
    Action.ALIGN_RIGHT: "移动 ② 文件",
    Action.ALIGN_LEFT: "移动 ① 文件",
}
_ACTION_ORDER = {action: order for order, action in enumerate(Action)}
_OUTCOME_ORDER = {result: order for order, result in enumerate(Outcome)}
_OUTCOME_LABELS = {
    Outcome.COPIED: "已同步",
    Outcome.MOVED: "已移动",
    Outcome.SKIPPED: "已跳过",
    Outcome.FAILED: "同步失败",
}

_FILE_CATEGORIES = {
    "sheet": {".xlsx", ".xls", ".csv", ".tsv", ".numbers", ".ods"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".heic", ".tiff", ".psd", ".fig"},
    "media": {".mov", ".mp4", ".mkv", ".avi", ".webm", ".mp3", ".wav", ".m4a", ".flac", ".aac"},
    "archive": {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".dmg", ".pkg"},
    "doc": {".pdf", ".doc", ".docx", ".md", ".txt", ".rtf", ".pages", ".ppt", ".pptx", ".key"},
}


@dataclass(frozen=True)
class _RowDisplay:
    folder: str
    filename: str
    filename_cf: str
    left_date: str
    left_size: str
    right_date: str
    right_size: str


def _file_category(filename):
    suffix = Path(filename).suffix.lower()
    for category, extensions in _FILE_CATEGORIES.items():
        if suffix in extensions:
            return category
    return "file"


def _badge_colors(category):
    return {
        "sheet": (T.BADGE_SHEET_BG, T.BADGE_SHEET_FG),
        "image": (T.BADGE_IMAGE_BG, T.BADGE_IMAGE_FG),
        "media": (T.BADGE_MEDIA_BG, T.BADGE_MEDIA_FG),
        "archive": (T.BADGE_ARCHIVE_BG, T.BADGE_ARCHIVE_FG),
        "doc": (T.BADGE_DOC_BG, T.BADGE_DOC_FG),
        "file": (T.BG_HOVER, T.MUTED),
    }[category]


def _action_label(difference, action):
    if difference.is_relocated:
        return _ALIGN_LABELS[action]
    labels = _VERSION_LABELS if difference.left and difference.right else _ACTION_LABELS
    return labels[action]


def _default_action(difference):
    return None if difference.suggested == Action.SKIP else difference.suggested


def _format_size(size):
    if size < 1024:
        return f"{size:,} B"
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB"):
        size /= 1024
        if size < 1024 or unit == "EB":
            return f"{size:.1f} {unit}"


def _format_date(modified_ns, format_string):
    try:
        return datetime.fromtimestamp(modified_ns // 1_000_000_000).strftime(format_string)
    except (OSError, OverflowError, ValueError):
        return "无法显示日期"


def _build_row_display(difference) -> _RowDisplay:
    left, right = difference.left, difference.right
    if difference.is_relocated:
        left_folder, _, left_name = difference.relative_path.rpartition("/")
        right_folder, _, right_name = difference.right_relative_path.rpartition("/")
        renamed = left_name != right_name
        size_text = _format_size(left.size)
        primary_name = f"① {left_name} ↔ ② {right_name}" if renamed else left_name
        subtitle = f"内容一致 · 文件名已变更 · {size_text}" if renamed else f"内容一致 · {size_text}"
        left_loc = (f"{left_folder}/{left_name}" if left_folder else left_name) if renamed else (f"{left_folder}/" if left_folder else "根目录")
        right_loc = (f"{right_folder}/{right_name}" if right_folder else right_name) if renamed else (f"{right_folder}/" if right_folder else "根目录")
        return _RowDisplay(
            folder=subtitle,
            filename=primary_name,
            filename_cf=f"{left_name.casefold()} {right_name.casefold()}" if renamed else left_name.casefold(),
            left_date=left_loc,
            left_size=_format_date(left.modified_ns, "%Y-%m-%d %H:%M"),
            right_date=right_loc,
            right_size=_format_date(right.modified_ns, "%Y-%m-%d %H:%M"),
        )
    folder, _, filename = difference.relative_path.rpartition("/")
    return _RowDisplay(
        folder=folder,
        filename=filename,
        filename_cf=filename.casefold(),
        left_date=_format_date(left.modified_ns, "%Y-%m-%d %H:%M") if left else "缺少文件",
        left_size=_format_size(left.size) if left else "",
        right_date=_format_date(right.modified_ns, "%Y-%m-%d %H:%M") if right else "缺少文件",
        right_size=_format_size(right.size) if right else "",
    )


class DifferenceModel(QAbstractTableModel):
    actions_changed = Signal()
    ignored_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.folder_headers = ("文件夹 ①", "文件夹 ②")
        self.ignore_header = "忽略"
        self._differences = ()
        self._rows = ()
        self._actions = []
        self._included = []
        self._ignored = []
        self._pre_ignore_included = []
        self._results = {}
        self._editable = True

    def set_plan(self, plan):
        self.beginResetModel()
        self._differences = plan.differences if plan is not None else ()
        self._rows = tuple(_build_row_display(difference) for difference in self._differences)
        self._actions = [_default_action(difference) for difference in self._differences]
        self._included = [action is not None for action in self._actions]
        self._ignored = [False] * len(self._differences)
        self._pre_ignore_included = list(self._included)
        self._results.clear()
        self.endResetModel()
        self.actions_changed.emit()

    def difference_at(self, row):
        if 0 <= row < len(self._differences):
            return self._differences[row]
        return None

    def set_results(self, files):
        self._results = {item.key: item for item in files}
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 1, _ACTION_COLUMN)
        if self._differences:
            self._emit_changes(0, len(self._differences) - 1)

    def keep_remaining(self, completed_keys, failed_keys=()):
        """Drop completed items and return remaining items to editable review state."""
        completed = set(completed_keys)
        failed = set(failed_keys)
        self.beginResetModel()
        new_diffs = []
        new_rows = []
        new_actions = []
        new_included = []
        new_ignored = []
        new_pre_ignore = []
        for diff, display, action, included, ignored, pre_inc in zip(
            self._differences, self._rows, self._actions,
            self._included, self._ignored, self._pre_ignore_included,
        ):
            if diff.key in completed:
                continue
            new_diffs.append(diff)
            new_rows.append(display)
            new_actions.append(action)
            if diff.key in failed:
                new_included.append(False)
                new_ignored.append(False)
                new_pre_ignore.append(False)
            else:
                new_included.append(included)
                new_ignored.append(ignored)
                new_pre_ignore.append(pre_inc)
        self._differences = tuple(new_diffs)
        self._rows = tuple(new_rows)
        self._actions = new_actions
        self._included = new_included
        self._ignored = new_ignored
        self._pre_ignore_included = new_pre_ignore
        self._results.clear()
        self.endResetModel()
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 1, IGNORE_COLUMN)
        self.ignored_changed.emit()
        self.actions_changed.emit()

    def file_result(self, row):
        return self._results.get(self._differences[row].key)

    def needs_decision(self, row):
        return self._actions[row] is None

    @property
    def editable(self):
        return self._editable

    def is_included(self, row):
        return self._included[row] and not self._ignored[row]

    def is_ignored(self, row):
        return 0 <= row < len(self._ignored) and self._ignored[row]

    def ignored_count(self):
        return sum(self._ignored)

    def active_differences(self):
        return tuple(
            difference for difference, ignored in zip(self._differences, self._ignored) if not ignored
        )

    def ignored_differences(self):
        return tuple(
            difference for difference, ignored in zip(self._differences, self._ignored) if ignored
        )

    def actions(self):
        return {
            difference.key: action if (included and not ignored) else Action.SKIP
            for difference, action, included, ignored in zip(
                self._differences, self._actions, self._included, self._ignored
            )
        }

    def counts(self):
        to_right = to_left = overwrites = unresolved = moves = 0
        for difference, action, included, ignored in zip(
            self._differences, self._actions, self._included, self._ignored
        ):
            if ignored:
                continue
            both_exist = difference.left is not None and difference.right is not None
            if action is None:
                unresolved += 1
            elif included:
                if difference.is_relocated:
                    moves += action in (Action.ALIGN_RIGHT, Action.ALIGN_LEFT)
                else:
                    to_right += action == Action.LEFT_TO_RIGHT
                    to_left += action == Action.RIGHT_TO_LEFT
                    overwrites += both_exist
        return to_right, to_left, overwrites, unresolved, moves

    def relocated_counts(self, folder=""):
        prefix = f"{folder}/" if folder else ""
        in_scope = total = 0
        for difference, ignored in zip(self._differences, self._ignored):
            if ignored or not difference.is_relocated:
                continue
            total += 1
            if in_folder(difference, prefix):
                in_scope += 1
        return in_scope, total

    def align_relocated(self, action, folder=""):
        if not self._editable or action not in (Action.ALIGN_RIGHT, Action.ALIGN_LEFT):
            return
        prefix = f"{folder}/" if folder else ""
        first_changed = last_changed = None
        for row, difference in enumerate(self._differences):
            if self._ignored[row] or not difference.is_relocated or not in_folder(difference, prefix):
                continue
            if self._actions[row] == action and self._included[row]:
                continue
            self._actions[row] = action
            self._included[row] = True
            if first_changed is None:
                first_changed = row
            last_changed = row
        if first_changed is not None:
            self._emit_changes(first_changed, last_changed)

    def set_rows_action(self, rows, action):
        """Set a direction and include all eligible source rows in `rows`."""
        if not self._editable or not isinstance(action, Action) or action == Action.SKIP:
            return
        first_changed = last_changed = None
        for row in rows:
            difference = self.difference_at(row)
            if difference is None or self._ignored[row] or action not in difference.allowed_actions:
                continue
            if self._actions[row] == action and self._included[row]:
                continue
            self._actions[row] = action
            self._included[row] = True
            first_changed = row if first_changed is None else min(first_changed, row)
            last_changed = row if last_changed is None else max(last_changed, row)
        if first_changed is not None:
            self._emit_changes(first_changed, last_changed)

    def set_rows_included(self, rows, included):
        """Check or uncheck a specific set of source rows (ignoring unresolved or session-ignored rows)."""
        if not self._editable:
            return
        first_changed = last_changed = None
        for row in rows:
            if (
                0 <= row < len(self._differences)
                and not self._ignored[row]
                and self._actions[row] is not None
                and self._included[row] != included
            ):
                self._included[row] = included
                first_changed = row if first_changed is None else min(first_changed, row)
                last_changed = row if last_changed is None else max(last_changed, row)
        if first_changed is not None:
            self._emit_changes(first_changed, last_changed)

    def set_rows_ignored(self, rows, ignored: bool):
        """Hide/skip or restore a set of source rows for the current review session."""
        if not self._editable:
            return 0
        first_changed = last_changed = None
        changed = 0
        for row in rows:
            if not (0 <= row < len(self._differences)) or self._ignored[row] == ignored:
                continue
            if ignored:
                self._pre_ignore_included[row] = self._included[row]
                self._ignored[row] = True
                self._included[row] = False
            else:
                self._ignored[row] = False
                self._included[row] = bool(self._pre_ignore_included[row]) and self._actions[row] is not None
            changed += 1
            first_changed = row if first_changed is None else min(first_changed, row)
            last_changed = row if last_changed is None else max(last_changed, row)
        if first_changed is not None:
            self._emit_changes(first_changed, last_changed, ignored_updated=True)
        return changed

    def set_folder_ignored(self, folder: str, ignored: bool) -> int:
        if not self._editable:
            return 0
        prefix = f"{folder}/" if folder else ""
        rows = [
            row for row, difference in enumerate(self._differences)
            if self._ignored[row] != ignored and (not prefix or in_folder(difference, prefix))
        ]
        return self.set_rows_ignored(rows, ignored)

    def restore_all_ignored(self) -> int:
        if not self._editable or not any(self._ignored):
            return 0
        return self.set_rows_ignored(range(len(self._differences)), False)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._differences)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(_HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(_HEADERS):
            if role == Qt.ItemDataRole.DisplayRole:
                if section == _ACTION_COLUMN and self._results:
                    return "执行结果"
                if section == IGNORE_COLUMN:
                    return self.ignore_header
                if section in (1, 2):
                    folder = self.folder_headers[section - 1]
                    return f"同步前 · {folder}" if self._results else folder
                return _HEADERS[section]
            if role == Qt.ItemDataRole.TextAlignmentRole:
                if section in (INCLUDE_COLUMN, IGNORE_COLUMN):
                    return Qt.AlignmentFlag.AlignCenter
                return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        difference = self.difference_at(row)
        if difference is None:
            return None
        if role == _DIFFERENCE_ROLE:
            return difference
        if role == _INCLUDED_ROLE:
            return self._included[row] and not self._ignored[row]
        if role == _PENDING_ROLE:
            return self._actions[row] is None and not self._results and not self._ignored[row]
        if role == _RELOCATED_ROLE:
            return difference.is_relocated
        if role == _IGNORED_ROLE:
            return self._ignored[row]
        if role == _EDITABLE_ROLE:
            return self._editable and not self._results

        display = self._rows[row]
        column = index.column()
        if column == 0:
            if role == Qt.ItemDataRole.DisplayRole:
                return display.filename
            if role == _SECONDARY_ROLE:
                return display.folder
            if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
                if difference.is_relocated:
                    return f"① {difference.relative_path}\n② {difference.right_relative_path}"
                return difference.relative_path
            if role == SORT_ROLE:
                return display.filename_cf
        elif column in (1, 2):
            snapshot = difference.left if column == 1 else difference.right
            if role == SORT_ROLE:
                return snapshot.modified_ns if snapshot else -1
            if role == Qt.ItemDataRole.DisplayRole:
                return display.left_date if column == 1 else display.right_date
            if snapshot and role == _SECONDARY_ROLE:
                return display.left_size if column == 1 else display.right_size
            if snapshot and role == _NEWER_ROLE:
                if difference.left and difference.right and not difference.is_relocated:
                    newer = Action.LEFT_TO_RIGHT if column == 1 else Action.RIGHT_TO_LEFT
                    return difference.suggested == newer
                return False
            if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
                if not snapshot:
                    return "缺少文件"
                modified = _format_date(snapshot.modified_ns, "%Y-%m-%d %H:%M:%S")
                if difference.is_relocated:
                    path = difference.relative_path if column == 1 else difference.right_relative_path
                    return f"{path}\n{modified} · {snapshot.size:,} 字节"
                return f"{modified} · {snapshot.size:,} 字节"
        elif column == _ACTION_COLUMN:
            chosen = self._actions[row]
            action = chosen or Action.SKIP
            result = self.file_result(row)
            if result is not None:
                if role == _RESULT_ROLE:
                    return result
                if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
                    if result.outcome in (Outcome.COPIED, Outcome.MOVED) and result.notes:
                        return f"{_OUTCOME_LABELS[result.outcome]} · 有提示"
                    return _OUTCOME_LABELS[result.outcome]
                if role == Qt.ItemDataRole.ToolTipRole:
                    if result.notes:
                        return " · ".join(result.notes)
                    if result.outcome == Outcome.MOVED:
                        return f"已整理位置（{_action_label(difference, action)}）"
                    if result.outcome == Outcome.COPIED:
                        backup = " · 目标旧版已备份" if difference.left and difference.right else ""
                        return f"已同步（{_action_label(difference, action)}）{backup}"
                    if self._ignored[row]:
                        return "已设为本次忽略，本次已跳过。"
                    return "未选择处理方式，本次已跳过。" if chosen is None else "未勾选同步，本次已跳过。"
                if role == SORT_ROLE:
                    return _OUTCOME_ORDER[result.outcome]
                return None
            if self._ignored[row]:
                if role == Qt.ItemDataRole.EditRole:
                    return Action.SKIP.value
                if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
                    return "本次忽略"
                if role == Qt.ItemDataRole.ToolTipRole:
                    return "已从本次决策列表隐藏，同步时自动跳过；点击「恢复」可重新纳入计划。"
                if role == SORT_ROLE:
                    return _ACTION_ORDER[Action.SKIP]
                return None
            if role == Qt.ItemDataRole.EditRole:
                return action.value
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
                return "待确认" if chosen is None else _action_label(difference, action)
            if role == Qt.ItemDataRole.ToolTipRole:
                return difference.reason
            if role == SORT_ROLE:
                return _ACTION_ORDER[action]
        elif column == INCLUDE_COLUMN:
            included = self._included[row] and not self._ignored[row]
            if role == Qt.ItemDataRole.CheckStateRole:
                return Qt.CheckState.Checked if included else Qt.CheckState.Unchecked
            if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
                if self._ignored[row]:
                    return "已本次忽略，恢复后可重新勾选"
                if self.needs_decision(row):
                    return "点击选择处理方向并勾选"
                return "已勾选同步" if included else "已取消勾选，本次跳过"
            if role == SORT_ROLE:
                return int(included)
        elif column == IGNORE_COLUMN:
            if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
                return (
                    "恢复此项到主差异列表"
                    if self._ignored[row]
                    else "本次忽略此项（同步时跳过，可在「本次忽略」标签页随时恢复）"
                )
            if role == SORT_ROLE:
                return int(self._ignored[row])
        return None

    def flags(self, index):
        flags = super().flags(index)
        if not index.isValid() or not self._editable or self._ignored[index.row()]:
            return flags
        difference = self._differences[index.row()]
        if index.column() == _ACTION_COLUMN and difference.left is not None and difference.right is not None:
            return flags | Qt.ItemFlag.ItemIsEditable
        if index.column() == INCLUDE_COLUMN and not self.needs_decision(index.row()):
            return flags | Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if not index.isValid():
            return False
        try:
            if index.column() == _ACTION_COLUMN and role == Qt.ItemDataRole.EditRole:
                return self.set_action(index.row(), Action(value))
            if index.column() == INCLUDE_COLUMN and role == Qt.ItemDataRole.CheckStateRole:
                return self.set_included(index.row(), Qt.CheckState(value) == Qt.CheckState.Checked)
        except (TypeError, ValueError):
            return False
        return False

    def set_action(self, row, action):
        difference = self.difference_at(row)
        if (
            not self._editable
            or difference is None
            or self._ignored[row]
            or not isinstance(action, Action)
            or action not in difference.allowed_actions
        ):
            return False
        if action == Action.SKIP:
            return self.set_included(row, False)
        if self._actions[row] != action:
            if self.needs_decision(row):
                self._included[row] = True
            self._actions[row] = action
            self._emit_changes(row, row)
        return True

    def set_included(self, row, included):
        if (
            not self._editable
            or self.difference_at(row) is None
            or self._ignored[row]
            or (included and self.needs_decision(row))
        ):
            return False
        if self._included[row] != included:
            self._included[row] = included
            self._emit_changes(row, row)
        return True

    def folder_check_counts(self):
        groups = {}
        for difference, action, included, ignored in zip(
            self._differences, self._actions, self._included, self._ignored
        ):
            if ignored:
                continue
            if action is not None:
                parents = tuple(key.rpartition("/")[0] for key, _ in difference_paths(difference))
                checked, ready = groups.get(parents, (0, 0))
                groups[parents] = checked + included, ready + 1
        counts = {}
        for parents, (checked, ready) in groups.items():
            # A relocation belongs to both subtrees but counts only once in a common ancestor.
            for key in {key for parent in parents for key in folder_lineage(parent)}:
                previous_checked, previous_ready = counts.get(key, (0, 0))
                counts[key] = previous_checked + checked, previous_ready + ready
        return counts

    def set_folder_included(self, folder, included):
        if not self._editable:
            return
        prefix = f"{folder}/" if folder else ""
        rows = [
            row for row, difference in enumerate(self._differences)
            if not self._ignored[row] and in_folder(difference, prefix)
        ]
        self.set_rows_included(rows, included)

    def _emit_changes(self, first, last, *, ignored_updated: bool = False):
        self.dataChanged.emit(self.index(first, 0), self.index(last, IGNORE_COLUMN))
        if ignored_updated:
            self.ignored_changed.emit()
        self.actions_changed.emit()

    def skip_all(self):
        if self._editable and any(self._included):
            self._included = [False] * len(self._included)
            self._emit_changes(0, len(self._actions) - 1)

    def reset_actions(self):
        if not self._editable or not self._differences:
            return
        had_ignored = any(self._ignored)
        self._actions = [_default_action(difference) for difference in self._differences]
        self._included = [action is not None for action in self._actions]
        self._ignored = [False] * len(self._differences)
        self._pre_ignore_included = list(self._included)
        self._emit_changes(0, len(self._actions) - 1, ignored_updated=had_ignored)

    def set_editable(self, editable):
        if self._editable != editable:
            self._editable = editable
            if self._differences:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self._differences) - 1, IGNORE_COLUMN))

    def set_ignore_header(self, text: str):
        if self.ignore_header != text:
            self.ignore_header = text
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, IGNORE_COLUMN, IGNORE_COLUMN)


class SideHeaderView(QHeaderView):
    """Table header with a visible-scope tri-state checkbox, side identity dots, and sort arrows."""

    toggle_visible_requested = Signal()

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self._hovered_section = -1
        self._check_state = Qt.CheckState.Unchecked
        self._check_enabled = False
        self._check_pending = False
        self._check_tooltip = "勾选或取消勾选当前列表中的可同步文件"
        self.setMouseTracking(True)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setHighlightSections(False)

    def set_header_check(
        self, state: Qt.CheckState, enabled: bool, *, pending: bool = False, tooltip: str = ""
    ) -> None:
        self._check_state = state
        self._check_enabled = enabled
        self._check_pending = pending
        self._check_tooltip = tooltip or "勾选或取消勾选当前列表中的可同步文件"
        if self._hovered_section == INCLUDE_COLUMN:
            self.setToolTip(self._check_tooltip if enabled else "")
            if enabled:
                self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.viewport().unsetCursor()
        self.viewport().update()

    def mouseMoveEvent(self, event):
        section = self.logicalIndexAt(event.position().toPoint())
        if section != self._hovered_section:
            self._hovered_section = section
            if section == INCLUDE_COLUMN and self._check_enabled:
                self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
                self.setToolTip(self._check_tooltip)
            else:
                self.viewport().unsetCursor()
                self.setToolTip("")
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hovered_section != -1:
            self._hovered_section = -1
            self.viewport().unsetCursor()
            self.setToolTip("")
            self.viewport().update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        section = self.logicalIndexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and section in (INCLUDE_COLUMN, IGNORE_COLUMN):
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        section = self.logicalIndexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and section in (INCLUDE_COLUMN, IGNORE_COLUMN):
            if section == INCLUDE_COLUMN and self._check_enabled:
                self.toggle_visible_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintSection(self, painter, rect, logical_index):
        painter.save()
        hovered = logical_index == self._hovered_section and logical_index != IGNORE_COLUMN
        painter.fillRect(rect, QColor(T.BG_HOVER if hovered else T.BG_SUBTLE))
        painter.fillRect(QRect(rect.left(), rect.bottom(), rect.width(), 1), QColor(T.BORDER_SUBTLE))

        if logical_index == INCLUDE_COLUMN:
            draw_sync_checkbox(
                painter, rect.center(), self._check_state, self._check_enabled,
                hovered=hovered and self._check_enabled,
                pending=self._check_pending and self._check_enabled,
            )
            painter.restore()
            return

        text = self.model().headerData(logical_index, self.orientation(), Qt.ItemDataRole.DisplayRole) or ""
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)

        if logical_index == IGNORE_COLUMN:
            painter.setPen(QColor(T.MUTED))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
            painter.restore()
            return

        is_sorted = self.isSortIndicatorShown() and self.sortIndicatorSection() == logical_index
        sort_space = 18 if is_sorted else 0

        left = rect.left() + 14
        if logical_index in (1, 2):
            dot_color = T.ACCENT if logical_index == 1 else T.SIDE2
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_color))
            painter.drawEllipse(QPointF(left + 3.5, rect.center().y() + 0.5), 3.3, 3.3)
            left += 12

        text_rect = QRect(left, rect.top(), max(0, rect.right() - left - 10 - sort_space), rect.height())
        clipped = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.setPen(QColor(T.INK_SECONDARY if is_sorted else T.MUTED))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, clipped)

        if is_sorted:
            direction = "up" if self.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder else "down"
            draw_chevron(painter, rect.right() - 14, rect.center().y() + 0.5, direction, T.ACCENT, size=3.2, width=1.5)

        painter.restore()


class DiffTableView(QTableView):
    """Table view with smooth full-row hover highlights, multi-select Space toggle, and quick ignore."""

    space_toggle_requested = Signal()
    quick_ignore_requested = Signal(QModelIndex)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hovered_row = -1
        self.hovered_col = -1
        self.setMouseTracking(True)
        self.setHorizontalHeader(SideHeaderView(Qt.Orientation.Horizontal, self))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            selected = self.selectionModel().selectedRows() if self.selectionModel() is not None else []
            if len(selected) > 1 or (
                len(selected) == 1 and self.currentIndex().column() not in (_ACTION_COLUMN, INCLUDE_COLUMN, IGNORE_COLUMN)
            ):
                self.space_toggle_requested.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def _refresh_row(self, row):
        if row >= 0 and self.model() is not None and row < self.model().rowCount():
            top = self.rowViewportPosition(row)
            height = self.rowHeight(row)
            self.viewport().update(0, top, self.viewport().width(), height + 1)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        new_row = index.row() if index.isValid() else -1
        new_col = index.column() if index.isValid() else -1

        if new_row != self.hovered_row or new_col != self.hovered_col:
            old_row = self.hovered_row
            self.hovered_row, self.hovered_col = new_row, new_col
            self._refresh_row(old_row)
            if new_row != old_row:
                self._refresh_row(new_row)

        interactive = False
        if index.isValid():
            flags = index.flags()
            if new_col == INCLUDE_COLUMN and (
                bool(flags & Qt.ItemFlag.ItemIsUserCheckable)
                or (bool(index.data(_PENDING_ROLE)) and bool(index.siblingAtColumn(_ACTION_COLUMN).flags() & Qt.ItemFlag.ItemIsEditable))
            ):
                interactive = True
            elif new_col == _ACTION_COLUMN and bool(flags & Qt.ItemFlag.ItemIsEditable):
                interactive = True
            elif new_col == IGNORE_COLUMN and bool(index.data(_EDITABLE_ROLE)):
                interactive = True
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if interactive else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self.hovered_row != -1:
            old_row = self.hovered_row
            self.hovered_row = self.hovered_col = -1
            self._refresh_row(old_row)
        self.viewport().unsetCursor()
        super().leaveEvent(event)


def _row_hovered(option, index):
    widget = option.widget
    return isinstance(widget, DiffTableView) and widget.hovered_row == index.row()


def _cell_hovered(option, index):
    widget = option.widget
    return (
        isinstance(widget, DiffTableView)
        and widget.hovered_row == index.row()
        and widget.hovered_col == index.column()
    )


def _paint_background(painter, option, index):
    selected = bool(option.state & QStyle.StateFlag.State_Selected)
    hovered = _row_hovered(option, index)
    pending = bool(index.data(_PENDING_ROLE))

    # Always preserve the row's own semantic base tint (e.g. warm amber for pending rows).
    base_bg = T.AMBER_ROW_TINT if pending else T.BG_SURFACE
    painter.fillRect(option.rect, QColor(base_bg))

    if selected:
        if pending:
            overlay = QColor(245, 158, 11, 34) if T.is_dark else QColor(217, 119, 6, 26)
        else:
            overlay = QColor(226, 232, 240, 28) if T.is_dark else QColor(15, 23, 42, 16)
        painter.fillRect(option.rect, overlay)
    elif hovered:
        if pending:
            overlay = QColor(245, 158, 11, 16) if T.is_dark else QColor(217, 119, 6, 12)
            painter.fillRect(option.rect, overlay)
        else:
            painter.fillRect(option.rect, QColor(T.BG_HOVER if T.is_dark else T.BG_SUBTLE))

    painter.fillRect(
        QRect(option.rect.left(), option.rect.bottom(), option.rect.width(), 1),
        QColor(T.DIVIDER),
    )

    if selected:
        widget = option.widget
        sel_model = widget.selectionModel() if isinstance(widget, QTableView) else None
        row = index.row()
        parent = index.parent()
        prev_selected = bool(sel_model is not None and row > 0 and sel_model.isRowSelected(row - 1, parent))
        next_selected = bool(
            sel_model is not None
            and index.model() is not None
            and row + 1 < index.model().rowCount(parent)
            and sel_model.isRowSelected(row + 1, parent)
        )
        if pending:
            bar_color = QColor(T.AMBER)
            ring_color = QColor(245, 158, 11, 195) if T.is_dark else QColor(217, 119, 6, 175)
        else:
            bar_color = QColor("#E2E8F0") if T.is_dark else QColor("#334155")
            ring_color = QColor(226, 232, 240, 155) if T.is_dark else QColor(51, 65, 85, 135)

        if not prev_selected:
            painter.fillRect(QRect(option.rect.left(), option.rect.top(), option.rect.width(), 2), ring_color)
        if not next_selected:
            painter.fillRect(QRect(option.rect.left(), option.rect.bottom() - 1, option.rect.width(), 2), ring_color)
        if option.rect.left() == 0:
            painter.fillRect(QRect(0, option.rect.top(), 4, option.rect.height()), bar_color)
        if isinstance(widget, QTableView) and option.rect.right() >= widget.viewport().width() - 2:
            painter.fillRect(QRect(option.rect.right() - 1, option.rect.top(), 2, option.rect.height()), ring_color)


def _draw_text(painter, box, text, font, color, elide=Qt.TextElideMode.ElideRight):
    painter.setFont(font)
    painter.setPen(QColor(color))
    clipped = QFontMetrics(font).elidedText(text, elide, max(box.width(), 0))
    painter.drawText(box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, clipped)


def _draw_file_badge(painter, x, y, filename, dimmed=False):
    category = _file_category(filename)
    bg_hex, fg_hex = (T.BG_HOVER, T.SUBTLE_TEXT) if dimmed else _badge_colors(category)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(bg_hex))
    painter.drawRoundedRect(QRectF(x, y, 32, 32), 8, 8)

    pen = QPen(QColor(fg_hex), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if category == "sheet":
        painter.drawRoundedRect(QRectF(x + 9, y + 9, 14, 14), 2, 2)
        painter.drawLine(QPointF(x + 9, y + 14), QPointF(x + 23, y + 14))
        painter.drawLine(QPointF(x + 15, y + 14), QPointF(x + 15, y + 23))
    elif category == "image":
        painter.drawRoundedRect(QRectF(x + 9, y + 9.5, 14, 13), 2.2, 2.2)
        painter.drawEllipse(QPointF(x + 13, y + 13.5), 1.1, 1.1)
        mountain = QPainterPath(QPointF(x + 10.2, y + 20.5))
        mountain.lineTo(x + 14.5, y + 16.5)
        mountain.lineTo(x + 17, y + 19)
        mountain.lineTo(x + 19.5, y + 16)
        mountain.lineTo(x + 22, y + 20.5)
        painter.drawPath(mountain)
    elif category == "media":
        painter.drawRoundedRect(QRectF(x + 9, y + 9.5, 14, 13), 2.5, 2.5)
        play = QPainterPath(QPointF(x + 14.2, y + 13.3))
        play.lineTo(x + 19, y + 16)
        play.lineTo(x + 14.2, y + 18.7)
        play.closeSubpath()
        painter.setBrush(QColor(fg_hex))
        painter.drawPath(play)
    elif category == "archive":
        painter.drawRoundedRect(QRectF(x + 9, y + 9, 14, 4), 1.2, 1.2)
        painter.drawRoundedRect(QRectF(x + 10.2, y + 13, 11.6, 10), 1.2, 1.2)
        painter.drawLine(QPointF(x + 14, y + 16.5), QPointF(x + 18, y + 16.5))
    else:
        doc = QPainterPath()
        doc.moveTo(x + 10.5, y + 8)
        doc.lineTo(x + 17.5, y + 8)
        doc.lineTo(x + 21.5, y + 12)
        doc.lineTo(x + 21.5, y + 24)
        doc.lineTo(x + 10.5, y + 24)
        doc.closeSubpath()
        doc.moveTo(x + 17, y + 8.5)
        doc.lineTo(x + 17, y + 12.5)
        doc.lineTo(x + 21, y + 12.5)
        doc.moveTo(x + 13.5, y + 16.8)
        doc.lineTo(x + 18.5, y + 16.8)
        doc.moveTo(x + 13.5, y + 20)
        doc.lineTo(x + 17.5, y + 20)
        painter.drawPath(doc)
    painter.restore()


class DifferenceDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        painter.save()
        _paint_background(painter, option, index)

        box = option.rect.adjusted(14, 0, -10, 0)
        primary = index.data(Qt.ItemDataRole.DisplayRole) or ""
        secondary = index.data(_SECONDARY_ROLE)
        included = index.data(_INCLUDED_ROLE)
        pending = bool(index.data(_PENDING_ROLE))
        relocated = bool(index.data(_RELOCATED_ROLE))
        has_result = index.siblingAtColumn(_ACTION_COLUMN).data(_RESULT_ROLE) is not None
        dimmed = (included is False) and not pending and not has_result

        main_font = QFont(option.font)
        main_font.setPixelSize(13 if index.column() == 0 else 12)
        little = QFont(option.font)
        little.setPixelSize(11)

        if index.column() == 0:
            _draw_file_badge(painter, box.x(), box.y() + (box.height() - 32) / 2, primary, dimmed=dimmed)
            box.adjust(42, 0, 0, 0)
            main_font.setWeight(QFont.Weight.DemiBold)
            primary_color = T.MUTED if dimmed else T.INK
            secondary_color = T.SUBTLE_TEXT if dimmed else T.MUTED
            if secondary:
                center = box.center().y()
                top_rect = QRect(box.x(), center - 18, box.width(), 19)
                if relocated:
                    badge_font = QFont(option.font)
                    badge_font.setPixelSize(10)
                    badge_font.setWeight(QFont.Weight.DemiBold)
                    badge_w = QFontMetrics(badge_font).horizontalAdvance("位置不同") + 10
                    name_limit = max(0, top_rect.width() - badge_w - 8)
                    clipped = QFontMetrics(main_font).elidedText(primary, Qt.TextElideMode.ElideRight, name_limit)
                    name_w = QFontMetrics(main_font).horizontalAdvance(clipped)
                    painter.setFont(main_font)
                    painter.setPen(QColor(primary_color))
                    painter.drawText(
                        QRect(top_rect.x(), top_rect.y(), name_w + 2, top_rect.height()),
                        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                        clipped,
                    )
                    badge_x = top_rect.x() + name_w + 7
                    if badge_x + badge_w <= top_rect.right() + 2:
                        badge_rect = QRectF(badge_x, top_rect.y() + 2, badge_w, 15)
                        bg, fg = (T.BG_TRACK, T.SUBTLE_TEXT) if dimmed else (T.VIOLET_SOFT, T.VIOLET_TEXT)
                        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(QColor(bg))
                        painter.drawRoundedRect(badge_rect, 4, 4)
                        painter.setFont(badge_font)
                        painter.setPen(QColor(fg))
                        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "位置不同")
                else:
                    _draw_text(painter, top_rect, primary, main_font, primary_color)
                _draw_text(painter, QRect(box.x(), center + 2, box.width(), 16), secondary, little, secondary_color)
            else:
                _draw_text(painter, box, primary, main_font, primary_color)
        elif primary == "缺少文件":
            _draw_text(painter, box, "—  缺少文件", main_font, T.SUBTLE_TEXT)
        elif secondary:
            center = box.center().y()
            main_font.setWeight(QFont.Weight.Medium)
            primary_color = T.SUBTLE_TEXT if dimmed else T.INK_SECONDARY
            secondary_color = T.SUBTLE_TEXT if dimmed else T.MUTED
            elide = Qt.TextElideMode.ElideMiddle if relocated else Qt.TextElideMode.ElideRight
            _draw_text(painter, QRect(box.x(), center - 17, box.width(), 18), primary, main_font, primary_color, elide=elide)

            sub_rect = QRect(box.x(), center + 2, box.width(), 17)
            if index.data(_NEWER_ROLE):
                badge_font = QFont(option.font)
                badge_font.setPixelSize(10)
                badge_font.setWeight(QFont.Weight.DemiBold)
                badge_w = QFontMetrics(badge_font).horizontalAdvance("较新") + 10
                size_w = QFontMetrics(little).horizontalAdvance(secondary)
                _draw_text(
                    painter,
                    QRect(sub_rect.x(), sub_rect.y(), min(size_w + 4, sub_rect.width()), sub_rect.height()),
                    secondary,
                    little,
                    secondary_color,
                )
                badge_x = sub_rect.x() + size_w + 7
                if badge_x + badge_w <= sub_rect.right() + 2:
                    badge_rect = QRectF(badge_x, sub_rect.y() + 1, badge_w, 15)
                    if dimmed:
                        bg, fg = T.BG_TRACK, T.SUBTLE_TEXT
                    elif index.column() == 1:
                        bg, fg = T.ACCENT_SOFT, T.ACCENT_TEXT
                    else:
                        bg, fg = T.SIDE2_SOFT, T.SIDE2_TEXT
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(bg))
                    painter.drawRoundedRect(badge_rect, 4, 4)
                    painter.setFont(badge_font)
                    painter.setPen(QColor(fg))
                    painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "较新")
            else:
                _draw_text(painter, sub_rect, secondary, little, secondary_color)
        else:
            _draw_text(painter, box, primary, main_font, T.SUBTLE_TEXT if dimmed else T.INK_SECONDARY)

        painter.restore()


def _open_action_menu(parent, anchor, model, action_index):
    difference = action_index.data(_DIFFERENCE_ROLE)
    if difference is None:
        return
    pending = action_index.data(Qt.ItemDataRole.DisplayRole) == "待确认"
    current = None if pending else action_index.data(Qt.ItemDataRole.EditRole)
    menu = RoundedMenu(parent)
    selected_index = QPersistentModelIndex(action_index)
    for action in difference.allowed_actions:
        if action == Action.SKIP:
            continue
        caption = f"{_action_label(difference, action)}  （{_MENU_HINTS[action]}）"
        entry = menu.addAction(caption)
        entry.setData(action.value)
        entry.setCheckable(True)
        entry.setChecked(action.value == current)
    chosen = menu.exec(anchor)
    if chosen is not None and selected_index.isValid():
        model.setData(QModelIndex(selected_index), chosen.data(), Qt.ItemDataRole.EditRole)
    menu.deleteLater()


class SyncCheckDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        painter.save()
        _paint_background(painter, option, index)
        painter.restore()
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        action_editable = bool(index.siblingAtColumn(_ACTION_COLUMN).flags() & Qt.ItemFlag.ItemIsEditable)
        pending_clickable = bool(index.data(_PENDING_ROLE)) and action_editable
        hovered = (enabled or pending_clickable) and _cell_hovered(option, index)
        draw_sync_checkbox(painter, option.rect.center(), state, enabled, hovered=hovered, pending=pending_clickable)

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() != Qt.MouseButton.LeftButton or not option.rect.contains(event.position().toPoint()):
                return False
        elif event.type() != QEvent.Type.KeyPress or event.key() != Qt.Key.Key_Space or event.isAutoRepeat():
            return False

        if index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
            state = Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
            return model.setData(index, state, Qt.ItemDataRole.CheckStateRole)

        action_index = index.siblingAtColumn(_ACTION_COLUMN)
        if bool(index.data(_PENDING_ROLE)) and bool(action_index.flags() & Qt.ItemFlag.ItemIsEditable):
            anchor = option.widget.viewport().mapToGlobal(option.rect.bottomLeft() + QPoint(8, 2))
            _open_action_menu(option.widget, anchor, model, action_index)
            return True
        return False


class ActionDelegate(QStyledItemDelegate):
    def _pill_rect(self, option, text, editable, has_dot):
        font = QFont(option.font)
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        left_pad = 10 + (10 if has_dot else 0)
        right_pad = 24 if editable else 10
        text_width = QFontMetrics(font).horizontalAdvance(text) + 2
        pill_width = min(option.rect.width() - 20, text_width + left_pad + right_pad)
        pill_height = 28 if editable else 26
        return QRect(option.rect.x() + 14, option.rect.center().y() - pill_height // 2, max(0, pill_width), pill_height), font

    def paint(self, painter, option, index):
        painter.save()
        _paint_background(painter, option, index)

        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        action = index.data(Qt.ItemDataRole.EditRole)
        result = index.data(_RESULT_ROLE)
        editable = bool(index.flags() & Qt.ItemFlag.ItemIsEditable)
        hovered = editable and _cell_hovered(option, index)

        border = ""
        dot_color = ""
        if result and (result.outcome == Outcome.FAILED or result.notes):
            fill, ink, dot_color = T.ROSE_SOFT, T.ROSE_TEXT, T.ROSE
        elif result and result.outcome in (Outcome.COPIED, Outcome.MOVED):
            fill, ink, dot_color = T.EMERALD_SOFT, T.EMERALD_TEXT, T.EMERALD
        elif text == "待确认":
            fill = T.AMBER_SOFT_HOVER if hovered else T.AMBER_SOFT
            ink = T.AMBER_TEXT
            border = T.AMBER if hovered else T.AMBER_BORDER_STRONG
            dot_color = T.AMBER
        elif not index.data(_INCLUDED_ROLE):
            fill = T.BORDER_SUBTLE if hovered else T.BG_TRACK
            ink = T.MUTED
            border = T.BORDER_SUBTLE if editable else ""
        elif action in (Action.LEFT_TO_RIGHT.value, Action.ALIGN_RIGHT.value):
            fill = T.ACCENT_SOFT_HOVER if hovered else T.ACCENT_SOFT
            ink = T.ACCENT_TEXT
            border = T.ACCENT_SOFT_BORDER_HOVER if hovered else (T.ACCENT_SOFT_BORDER if editable else "")
        elif action in (Action.RIGHT_TO_LEFT.value, Action.ALIGN_LEFT.value):
            fill = T.SIDE2_SOFT_HOVER if hovered else T.SIDE2_SOFT
            ink = T.SIDE2_TEXT
            border = T.SIDE2_SOFT_BORDER_HOVER if hovered else (T.SIDE2_SOFT_BORDER if editable else "")
        else:
            fill, ink = T.BG_TRACK, T.MUTED

        pill, font = self._pill_rect(option, text, editable, bool(dot_color))
        if pill.width() <= 0:
            painter.restore()
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(border), 1.0) if border else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(QRectF(pill).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)

        text_left = pill.left() + 10
        if dot_color:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_color))
            painter.drawEllipse(QPointF(text_left + 3, pill.center().y() + 0.5), 2.8, 2.8)
            text_left += 10

        text_right = pill.right() - (22 if editable else 9)
        _draw_text(painter, QRect(text_left, pill.top(), max(0, text_right - text_left), pill.height()), text, font, ink)

        if editable:
            draw_chevron(painter, pill.right() - 11.5, pill.center().y() + 0.5, "down", ink, size=2.8, width=1.35)

        painter.restore()

    def editorEvent(self, event, model, option, index):
        if not index.isValid() or not index.flags() & Qt.ItemFlag.ItemIsEditable:
            return False
        if event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() != Qt.MouseButton.LeftButton or not option.rect.contains(event.position().toPoint()):
                return False
        elif event.type() == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F2,
        ):
            pass
        else:
            return False

        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        pill, _ = self._pill_rect(option, text, True, text == "待确认")
        anchor = option.widget.viewport().mapToGlobal(pill.bottomLeft() + QPoint(0, 4))
        _open_action_menu(option.widget, anchor, model, index)
        return True


class IgnoreActionDelegate(QStyledItemDelegate):
    """Dedicated rightmost column for one-click session ignore / restore."""

    def paint(self, painter, option, index):
        painter.save()
        _paint_background(painter, option, index)

        if not bool(index.data(_EDITABLE_ROLE)):
            painter.restore()
            return

        ignored = bool(index.data(_IGNORED_ROLE))
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        cell_hover = _cell_hovered(option, index)
        row_hover = _row_hovered(option, index)

        btn_rect = QRect(option.rect.center().x() - 14, option.rect.center().y() - 14, 28, 28)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if cell_hover:
            bg_color = T.ACCENT_SOFT_HOVER if ignored else T.BG_TRACK
            bd_color = T.ACCENT_SOFT_BORDER_HOVER if ignored else T.BORDER_STRONG
            fg_color = T.ACCENT_TEXT if ignored else T.INK
            painter.setPen(QPen(QColor(bd_color), 1.0))
            painter.setBrush(QColor(bg_color))
            painter.drawRoundedRect(QRectF(btn_rect).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
        elif ignored or row_hover or selected:
            fg_color = T.ACCENT_TEXT if ignored else T.INK_SECONDARY
            if ignored:
                painter.setPen(QPen(QColor(T.ACCENT_SOFT_BORDER), 1.0))
                painter.setBrush(QColor(T.ACCENT_SOFT))
                painter.drawRoundedRect(QRectF(btn_rect).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
        else:
            fg_color = T.SUBTLE_TEXT

        icon = interface_icon("restore" if ignored else "eye_off", 15, fg_color)
        pix = icon.pixmap(QSize(15, 15), 2.0)
        painter.drawPixmap(
            btn_rect.x() + (btn_rect.width() - 15) // 2,
            btn_rect.y() + (btn_rect.height() - 15) // 2,
            15, 15, pix,
        )
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if (
            index.isValid()
            and bool(index.data(_EDITABLE_ROLE))
            and event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
            and option.rect.contains(event.position().toPoint())
        ):
            if isinstance(option.widget, DiffTableView):
                option.widget.quick_ignore_requested.emit(index)
                return True
        return False
