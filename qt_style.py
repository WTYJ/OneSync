"""Visual design system, light/dark themes, dialogs, and vector icons for the Qt desktop window."""

import json
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget, QWidgetAction,
)

from app_runtime import SETTINGS_FILE


THEME_MODES = ("system", "light", "dark")
IGNORE_PRESETS = (
    ("Office 临时锁文件", ("~$*", ".~lock.*")),
    ("开发与构建缓存", (".git/", "node_modules/", "__pycache__/", ".venv/", "venv/")),
    ("临时与交换文件", ("*.tmp", "*.temp", "*.bak", "*.swp")),
)


@dataclass(frozen=True)
class Theme:
    is_dark: bool
    BG_CANVAS: str
    BG_SURFACE: str
    BG_SUBTLE: str
    BG_HOVER: str
    BG_TRACK: str
    CARD_HOVER_BG: str
    BORDER_SUBTLE: str
    BORDER_STRONG: str
    DIVIDER: str

    INK: str
    INK_SECONDARY: str
    MUTED: str
    SUBTLE_TEXT: str

    ACCENT: str
    ACCENT_HOVER: str
    ACCENT_PRESSED: str
    ACCENT_SOFT: str
    ACCENT_SOFT_HOVER: str
    ACCENT_SOFT_BORDER: str
    ACCENT_SOFT_BORDER_HOVER: str
    ACCENT_TEXT: str
    SELECTION_BG: str
    ROW_SELECT_BG: str
    ROW_SELECT_BAR: str
    COUNT_BG: str
    COUNT_FG: str
    COUNT_SELECTED_BG: str
    CHECK_DISABLED_MARK: str

    SIDE2: str
    SIDE2_BTN: str
    SIDE2_BTN_HOVER: str
    SIDE2_BTN_PRESSED: str
    SIDE2_SOFT: str
    SIDE2_SOFT_HOVER: str
    SIDE2_SOFT_BORDER: str
    SIDE2_SOFT_BORDER_HOVER: str
    SIDE2_TEXT: str

    AMBER: str
    AMBER_SOFT: str
    AMBER_SOFT_HOVER: str
    AMBER_BORDER: str
    AMBER_BORDER_STRONG: str
    AMBER_TEXT: str
    AMBER_ROW_TINT: str

    EMERALD: str
    EMERALD_SOFT: str
    EMERALD_TEXT: str

    ROSE: str
    ROSE_HOVER: str
    ROSE_SOFT: str
    ROSE_BORDER: str
    ROSE_TEXT: str

    VIOLET: str
    VIOLET_SOFT: str
    VIOLET_SOFT_HOVER: str
    VIOLET_BORDER: str
    VIOLET_BORDER_HOVER: str
    VIOLET_TEXT: str

    FILTER_ACTIVE_BG: str
    FILTER_ACTIVE_BORDER: str
    FILTER_HOVER_RGBA: tuple[int, int, int, int]
    FILTER_EMPTY_COUNT_BG: str
    SCRIM_RGBA: tuple[int, int, int, int]

    BADGE_SHEET_BG: str
    BADGE_SHEET_FG: str
    BADGE_IMAGE_BG: str
    BADGE_IMAGE_FG: str
    BADGE_MEDIA_BG: str
    BADGE_MEDIA_FG: str
    BADGE_ARCHIVE_BG: str
    BADGE_ARCHIVE_FG: str
    BADGE_DOC_BG: str
    BADGE_DOC_FG: str


LIGHT_THEME = Theme(
    is_dark=False,
    BG_CANVAS="#F5F7FA",
    BG_SURFACE="#FFFFFF",
    BG_SUBTLE="#F8FAFC",
    BG_HOVER="#F1F5F9",
    BG_TRACK="#EEF2F6",
    CARD_HOVER_BG="#FCFDFE",
    BORDER_SUBTLE="#E2E8F0",
    BORDER_STRONG="#CBD5E1",
    DIVIDER="#EEF2F6",

    INK="#0F172A",
    INK_SECONDARY="#334155",
    MUTED="#64748B",
    SUBTLE_TEXT="#94A3B8",

    ACCENT="#2563EB",
    ACCENT_HOVER="#1D4ED8",
    ACCENT_PRESSED="#1E40AF",
    ACCENT_SOFT="#EFF6FF",
    ACCENT_SOFT_HOVER="#DBEAFE",
    ACCENT_SOFT_BORDER="#BFDBFE",
    ACCENT_SOFT_BORDER_HOVER="#93C5FD",
    ACCENT_TEXT="#1D4ED8",
    SELECTION_BG="#EEF4FF",
    ROW_SELECT_BG="#EEF2F6",
    ROW_SELECT_BAR="#64748B",
    COUNT_BG="#E2E8F0",
    COUNT_FG="#475569",
    COUNT_SELECTED_BG="#DBEAFE",
    CHECK_DISABLED_MARK="#93C5FD",

    SIDE2="#0D9488",
    SIDE2_BTN="#0D9488",
    SIDE2_BTN_HOVER="#0F766E",
    SIDE2_BTN_PRESSED="#115E59",
    SIDE2_SOFT="#E6F7F5",
    SIDE2_SOFT_HOVER="#CCFBF1",
    SIDE2_SOFT_BORDER="#99F6E4",
    SIDE2_SOFT_BORDER_HOVER="#5EEAD4",
    SIDE2_TEXT="#0F766E",

    AMBER="#D97706",
    AMBER_SOFT="#FEF3C7",
    AMBER_SOFT_HOVER="#FDE68A",
    AMBER_BORDER="#FDE68A",
    AMBER_BORDER_STRONG="#F59E0B",
    AMBER_TEXT="#B45309",
    AMBER_ROW_TINT="#FFFDF5",

    EMERALD="#059669",
    EMERALD_SOFT="#ECFDF5",
    EMERALD_TEXT="#047857",

    ROSE="#DC2626",
    ROSE_HOVER="#B91C1C",
    ROSE_SOFT="#FEF2F2",
    ROSE_BORDER="#FECACA",
    ROSE_TEXT="#B91C1C",

    VIOLET="#7C3AED",
    VIOLET_SOFT="#F5F3FF",
    VIOLET_SOFT_HOVER="#EDE9FE",
    VIOLET_BORDER="#DDD6FE",
    VIOLET_BORDER_HOVER="#C4B5FD",
    VIOLET_TEXT="#6D28D9",

    FILTER_ACTIVE_BG="#FFFFFF",
    FILTER_ACTIVE_BORDER="#D2DCE8",
    FILTER_HOVER_RGBA=(255, 255, 255, 180),
    FILTER_EMPTY_COUNT_BG="#E6ECF3",
    SCRIM_RGBA=(15, 23, 42, 46),

    BADGE_SHEET_BG="#ECFDF5",
    BADGE_SHEET_FG="#059669",
    BADGE_IMAGE_BG="#F5F3FF",
    BADGE_IMAGE_FG="#7C3AED",
    BADGE_MEDIA_BG="#FEF2F2",
    BADGE_MEDIA_FG="#E11D48",
    BADGE_ARCHIVE_BG="#FFFBEB",
    BADGE_ARCHIVE_FG="#D97706",
    BADGE_DOC_BG="#EFF6FF",
    BADGE_DOC_FG="#2563EB",
)


DARK_THEME = Theme(
    is_dark=True,
    BG_CANVAS="#0E131D",
    BG_SURFACE="#161D2B",
    BG_SUBTLE="#121824",
    BG_HOVER="#1E293B",
    BG_TRACK="#0B1018",
    CARD_HOVER_BG="#1B2435",
    BORDER_SUBTLE="#253147",
    BORDER_STRONG="#364663",
    DIVIDER="#1E293B",

    INK="#F1F5F9",
    INK_SECONDARY="#CBD5E1",
    MUTED="#94A3B8",
    SUBTLE_TEXT="#64748B",

    ACCENT="#3B82F6",
    ACCENT_HOVER="#2563EB",
    ACCENT_PRESSED="#1D4ED8",
    ACCENT_SOFT="#182847",
    ACCENT_SOFT_HOVER="#1E345E",
    ACCENT_SOFT_BORDER="#2B4982",
    ACCENT_SOFT_BORDER_HOVER="#3B63B0",
    ACCENT_TEXT="#60A5FA",
    SELECTION_BG="#1A2B48",
    ROW_SELECT_BG="#202B3D",
    ROW_SELECT_BAR="#94A3B8",
    COUNT_BG="#243146",
    COUNT_FG="#CBD5E1",
    COUNT_SELECTED_BG="#1E3A6E",
    CHECK_DISABLED_MARK="#3B5C96",

    SIDE2="#14B8A6",
    SIDE2_BTN="#0D9488",
    SIDE2_BTN_HOVER="#0F766E",
    SIDE2_BTN_PRESSED="#115E59",
    SIDE2_SOFT="#112E2E",
    SIDE2_SOFT_HOVER="#163E3D",
    SIDE2_SOFT_BORDER="#1E5452",
    SIDE2_SOFT_BORDER_HOVER="#2A7470",
    SIDE2_TEXT="#2DD4BF",

    AMBER="#F59E0B",
    AMBER_SOFT="#2E2210",
    AMBER_SOFT_HOVER="#3D2D14",
    AMBER_BORDER="#5E4114",
    AMBER_BORDER_STRONG="#D97706",
    AMBER_TEXT="#FBBF24",
    AMBER_ROW_TINT="#1C1914",

    EMERALD="#10B981",
    EMERALD_SOFT="#0E2B22",
    EMERALD_TEXT="#34D399",

    ROSE="#EF4444",
    ROSE_HOVER="#DC2626",
    ROSE_SOFT="#2E161B",
    ROSE_BORDER="#662732",
    ROSE_TEXT="#F87171",

    VIOLET="#A78BFA",
    VIOLET_SOFT="#231B3D",
    VIOLET_SOFT_HOVER="#2F2452",
    VIOLET_BORDER="#473482",
    VIOLET_BORDER_HOVER="#6449B5",
    VIOLET_TEXT="#C4B5FD",

    FILTER_ACTIVE_BG="#222E44",
    FILTER_ACTIVE_BORDER="#3A4C6B",
    FILTER_HOVER_RGBA=(255, 255, 255, 22),
    FILTER_EMPTY_COUNT_BG="#1B2434",
    SCRIM_RGBA=(0, 0, 0, 128),

    BADGE_SHEET_BG="#0F2D24",
    BADGE_SHEET_FG="#34D399",
    BADGE_IMAGE_BG="#251C42",
    BADGE_IMAGE_FG="#C4B5FD",
    BADGE_MEDIA_BG="#301620",
    BADGE_MEDIA_FG="#FB7185",
    BADGE_ARCHIVE_BG="#2E2210",
    BADGE_ARCHIVE_FG="#FBBF24",
    BADGE_DOC_BG="#172747",
    BADGE_DOC_FG="#60A5FA",
)


class _ThemeProxy:
    """Mutable proxy exposing active Theme tokens dynamically across all widgets."""

    def __init__(self, initial: Theme):
        self._current = initial

    def set(self, theme: Theme) -> None:
        self._current = theme

    def __getattr__(self, name: str):
        return getattr(self._current, name)


T = _ThemeProxy(LIGHT_THEME)


def _read_settings() -> dict:
    try:
        if SETTINGS_FILE.is_file():
            loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
    except (OSError, ValueError):
        pass
    return {}


def _write_settings(updates: dict) -> None:
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        existing = _read_settings()
        existing.update(updates)
        SETTINGS_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def load_theme_mode() -> str:
    mode = _read_settings().get("theme")
    return mode if mode in THEME_MODES else "system"


def save_theme_mode(mode: str) -> None:
    if mode not in THEME_MODES:
        return
    _write_settings({"theme": mode})


def load_recent_pairs(limit: int = 6) -> list[tuple[str, str]]:
    raw = _read_settings().get("recent_pairs")
    if not isinstance(raw, list):
        return []
    pairs: list[tuple[str, str]] = []
    seen = set()
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        left, right = str(item[0]).strip(), str(item[1]).strip()
        if not left or not right or left == right or (left, right) in seen:
            continue
        seen.add((left, right))
        pairs.append((left, right))
        if len(pairs) >= limit:
            break
    return pairs


def save_recent_pair(left: str, right: str, *, limit: int = 6) -> None:
    left_s, right_s = str(left).strip(), str(right).strip()
    if not left_s or not right_s or left_s == right_s:
        return
    current = [(l_path, r_path) for l_path, r_path in load_recent_pairs(limit=limit * 2)
               if (l_path, r_path) != (left_s, right_s)]
    updated = [(left_s, right_s), *current][:limit]
    _write_settings({"recent_pairs": [[a, b] for a, b in updated]})


def clear_recent_pairs() -> None:
    _write_settings({"recent_pairs": []})


def load_ignore_patterns() -> tuple[str, ...]:
    raw = _read_settings().get("ignore_patterns")
    if not isinstance(raw, list):
        return ()
    cleaned = []
    seen = set()
    for item in raw:
        text = str(item).strip()
        if text and not text.startswith("#") and text not in seen:
            seen.add(text)
            cleaned.append(text)
    return tuple(cleaned)


def save_ignore_patterns(patterns) -> None:
    cleaned = []
    seen = set()
    for item in patterns or ():
        text = str(item).strip()
        if text and not text.startswith("#") and text not in seen:
            seen.add(text)
            cleaned.append(text)
    _write_settings({"ignore_patterns": cleaned})


def resolve_dark_mode(app: QApplication, mode: str) -> bool:
    if mode == "dark":
        return True
    if mode == "light":
        return False
    return app.styleHints().colorScheme() == Qt.ColorScheme.Dark


def apply_theme(app: QApplication, mode: str = "system") -> bool:
    """Apply 'system', 'light', or 'dark' theme to QApplication and active tokens."""
    hints = app.styleHints()
    if mode == "system":
        if hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
        else:
            hints.setColorScheme(Qt.ColorScheme.Unknown)
        dark = hints.colorScheme() == Qt.ColorScheme.Dark
    elif mode == "dark":
        hints.setColorScheme(Qt.ColorScheme.Dark)
        dark = True
    else:
        hints.setColorScheme(Qt.ColorScheme.Light)
        dark = False

    T.set(DARK_THEME if dark else LIGHT_THEME)
    palette = app.palette()
    for role, color in (
        (QPalette.ColorRole.Window, T.BG_CANVAS),
        (QPalette.ColorRole.Base, T.BG_SURFACE),
        (QPalette.ColorRole.AlternateBase, T.BG_SUBTLE),
        (QPalette.ColorRole.Text, T.INK),
        (QPalette.ColorRole.WindowText, T.INK),
        (QPalette.ColorRole.Button, T.BG_SURFACE),
        (QPalette.ColorRole.ButtonText, T.INK_SECONDARY),
        (QPalette.ColorRole.PlaceholderText, T.SUBTLE_TEXT),
        (QPalette.ColorRole.Highlight, T.SELECTION_BG),
        (QPalette.ColorRole.HighlightedText, T.INK),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(build_stylesheet())
    return dark


def repolish(widget) -> None:
    """Re-apply QSS rules after a dynamic property changes."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class ButtonFocusFilter(QObject):
    """Show button focus rings only during keyboard navigation."""

    def __init__(self, parent):
        super().__init__(parent)
        self.keyboard_input = False

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.TouchBegin):
            self.keyboard_input = False
            self._set_ring(QApplication.focusWidget(), False)
            self._set_ring(widget, False)
        elif kind in (QEvent.Type.KeyPress, QEvent.Type.Shortcut):
            self.keyboard_input = True
            self._set_ring(QApplication.focusWidget(), True)
        elif kind == QEvent.Type.FocusIn:
            self._set_ring(widget, self.keyboard_input)
        elif kind == QEvent.Type.FocusOut:
            self._set_ring(widget, False)
        return False

    @staticmethod
    def _set_ring(widget, visible):
        if not isinstance(widget, QPushButton) or bool(widget.property("keyboardFocus")) == visible:
            return
        widget.setProperty("keyboardFocus", visible)
        repolish(widget)


class RoundedMenu(QMenu):
    """Crisp frameless popup menu with clean anti-aliased rounded borders and semantic headers."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumWidth(212)

    def add_header(self, title: str, subtitle: str = "") -> None:
        container = QWidget(self)
        box = QVBoxLayout(container)
        box.setContentsMargins(12, 8, 12, 6)
        box.setSpacing(2)
        title_lbl = QLabel(title, container)
        title_lbl.setProperty("role", "menuHeaderTitle")
        box.addWidget(title_lbl)
        if subtitle:
            sub_lbl = QLabel(subtitle, container)
            sub_lbl.setProperty("role", "menuHeaderSub")
            box.addWidget(sub_lbl)
        action = QWidgetAction(self)
        action.setDefaultWidget(container)
        action.setEnabled(False)
        self.addAction(action)
        self.addSeparator()

    def add_section(self, title: str) -> None:
        if self.actions() and not self.actions()[-1].isSeparator():
            self.addSeparator()
        container = QWidget(self)
        box = QHBoxLayout(container)
        box.setContentsMargins(12, 4, 12, 2)
        lbl = QLabel(title, container)
        lbl.setProperty("role", "menuSection")
        box.addWidget(lbl)
        action = QWidgetAction(self)
        action.setDefaultWidget(container)
        action.setEnabled(False)
        self.addAction(action)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QPen(QColor(T.BORDER_STRONG), 1))
            painter.setBrush(QColor(T.BG_SURFACE))
            painter.drawRoundedRect(rect, 10, 10)
        super().paintEvent(event)


class _DialogScrim(QWidget):
    """Translucent backdrop placed over a parent window while a modal dialog is open."""

    def __init__(self, host, rounded=False):
        super().__init__(host)
        self._rounded = rounded
        self.setGeometry(host.rect())
        host.installEventFilter(self)
        self.show()
        self.raise_()

    def eventFilter(self, watched, event):
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
        return False

    def paintEvent(self, event):
        with QPainter(self) as painter:
            color = QColor(*T.SCRIM_RGBA)
            if self._rounded:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(QRectF(self.rect()), 14, 14)
            else:
                painter.fillRect(self.rect(), color)


class RoundedDialog(QDialog):
    """Frameless modal dialog with draggable surface, rounded backdrop scrim, and header."""

    def __init__(self, parent, title):
        super().__init__(
            parent,
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag_offset = None
        self._scrim = None
        self._positioned = False

        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(20, 18, 20, 18)
        self.body.setSpacing(12)
        self.body.addLayout(self._build_header(title))

    def _build_header(self, title_text):
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 4)
        header.setSpacing(8)
        title = QLabel(title_text)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setProperty("role", "dialogTitle")
        header.addWidget(title)
        header.addStretch(1)
        close_btn = QPushButton()
        close_btn.setProperty("role", "iconClose")
        close_btn.setIcon(interface_icon("close", 14, T.MUTED))
        close_btn.setIconSize(QSize(14, 14))
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("关闭")
        close_btn.setAccessibleName("关闭窗口")
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.clicked.connect(self.reject)
        self._header_close_btn = close_btn
        header.addWidget(close_btn)
        return header

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "_header_close_btn"):
            self._header_close_btn.setIcon(interface_icon("close", 14, T.MUTED))

    def showEvent(self, event):
        super().showEvent(event)
        host = self.parentWidget()
        if event.spontaneous() or host is None or not host.isVisible():
            return
        if self._scrim is None:
            self._scrim = _DialogScrim(host, rounded=isinstance(host, RoundedDialog))
        if not self._positioned:
            center = host.mapToGlobal(host.rect().center())
            x = center.x() - self.width() // 2
            y = center.y() - self.height() // 2
            screen = host.screen() or QApplication.primaryScreen()
            if screen is not None:
                bounds = screen.availableGeometry()
                x = max(bounds.left() + 8, min(x, bounds.right() - self.width() - 8))
                y = max(bounds.top() + 8, min(y, bounds.bottom() - self.height() - 8))
            self.move(x, y)
            self._positioned = True

    def _clear_scrim(self):
        if self._scrim is not None:
            host = self._scrim.parent()
            if host is not None:
                host.removeEventFilter(self._scrim)
            self._scrim.hide()
            self._scrim.deleteLater()
            self._scrim = None

    def hideEvent(self, event):
        self._clear_scrim()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._clear_scrim()
        super().closeEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QPen(QColor(T.BORDER_STRONG), 1))
            painter.setBrush(QColor(T.BG_SURFACE))
            painter.drawRoundedRect(outer, 14, 14)


class FilterTab(QPushButton):
    """Segmented filter tab with optional semantic color token and tabular count badge."""

    def __init__(self, caption, category, dot_token=""):
        super().__init__(caption)
        self._caption = caption
        self._count = None
        self._dot_token = dot_token
        self.setProperty("role", "filterTab")
        self.setProperty("category", category)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(30)

    def set_caption(self, caption):
        self._caption = caption
        self._sync_text()

    def set_count(self, count):
        self._count = count
        self._sync_text()

    def _dot_hex(self) -> str:
        if not self._dot_token:
            return ""
        return getattr(T, self._dot_token, self._dot_token)

    def _sync_text(self):
        label_text = f"{self._caption} {self._count:,}" if self._count is not None else self._caption
        self.setAccessibleName(label_text)
        super().setText(label_text)
        self.updateGeometry()
        self.update()

    def _fonts(self, bold=True):
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
        count_font = QFont(self.font())
        count_font.setPixelSize(11)
        count_font.setWeight(QFont.Weight.DemiBold)
        return font, count_font

    def sizeHint(self):
        font, count_font = self._fonts(bold=True)
        width = 20 + QFontMetrics(font).horizontalAdvance(self._caption)
        if self._dot_token:
            width += 12
        if self._count is not None:
            width += 6 + max(20, QFontMetrics(count_font).horizontalAdvance(f"{self._count:,}") + 10)
        return QSize(width, 30)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        checked = self.isChecked()
        hovered = self.underMouse() and self.isEnabled()
        focused = bool(self.property("keyboardFocus")) and self.hasFocus()
        empty_count = self._count == 0 and not checked

        if checked:
            bg, border = QColor(T.FILTER_ACTIVE_BG), QColor(T.ACCENT if focused else T.FILTER_ACTIVE_BORDER)
        elif hovered:
            bg = QColor(*T.FILTER_HOVER_RGBA)
            border = QColor(T.ACCENT) if focused else QColor(Qt.GlobalColor.transparent)
        else:
            bg = QColor(Qt.GlobalColor.transparent)
            border = QColor(T.ACCENT) if focused else QColor(Qt.GlobalColor.transparent)

        painter.setPen(QPen(border, 1.0) if border.alpha() else Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 7, 7)

        font, count_font = self._fonts(bold=checked)
        text_w = QFontMetrics(font).horizontalAdvance(self._caption)
        count_str = f"{self._count:,}" if self._count is not None else ""
        count_w = max(18, QFontMetrics(count_font).horizontalAdvance(count_str) + 10) if count_str else 0

        dot_hex = self._dot_hex()
        dot_space = 12 if dot_hex else 0
        total_w = dot_space + text_w + ((6 + count_w) if count_str else 0)
        x = (self.width() - total_w) / 2
        cy = self.height() / 2

        if dot_hex:
            dot = QColor(dot_hex)
            if empty_count:
                dot.setAlpha(110)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot)
            painter.drawEllipse(QPointF(x + 3.5, cy), 3.2, 3.2)
            x += dot_space

        text_color = T.INK if checked else (T.SUBTLE_TEXT if empty_count else T.INK_SECONDARY)
        painter.setFont(font)
        painter.setPen(QColor(text_color))
        painter.drawText(
            QRectF(x, 0, text_w + 2, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._caption,
        )
        x += text_w

        if count_str:
            pill = QRectF(x + 6, cy - 9, count_w, 18)
            if checked:
                pill_bg, pill_fg = T.ACCENT_SOFT, T.ACCENT_TEXT
            elif self._dot_token == "AMBER" and self._count:
                pill_bg, pill_fg = T.AMBER_SOFT, T.AMBER_TEXT
            elif self._dot_token == "ROSE" and self._count:
                pill_bg, pill_fg = T.ROSE_SOFT, T.ROSE_TEXT
            elif empty_count:
                pill_bg, pill_fg = T.FILTER_EMPTY_COUNT_BG, T.SUBTLE_TEXT
            else:
                pill_bg, pill_fg = T.COUNT_BG, T.COUNT_FG
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pill_bg))
            painter.drawRoundedRect(pill, 9, 9)
            painter.setFont(count_font)
            painter.setPen(QColor(pill_fg))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, count_str)

        painter.end()


def build_stylesheet() -> str:
    return f"""
QWidget {{ color: {T.INK}; font-size: 13px; }}
QWidget#workspace {{ background: {T.BG_CANVAS}; }}
QLabel {{ background: transparent; }}
QLabel[role="title"], QLabel[role="emptyTitle"] {{ font-size: 18px; font-weight: 700; color: {T.INK}; }}
QLabel[role="dialogTitle"] {{ font-size: 16px; font-weight: 700; color: {T.INK}; }}
QLabel[role="section"] {{ font-size: 15px; font-weight: 700; color: {T.INK}; }}
QLabel[role="heading"] {{ font-size: 13px; font-weight: 700; color: {T.INK}; }}
QLabel[role="muted"] {{ color: {T.MUTED}; font-size: 13px; }}
QLabel[role="quiet"], QLabel[role="path"] {{ color: {T.MUTED}; font-size: 12px; }}
QLabel[role="pathEmpty"] {{ color: {T.SUBTLE_TEXT}; font-size: 12px; }}
QLabel[role="version"], QLabel[role="preview"] {{
    border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600;
}}
QLabel[role="version"] {{ color: {T.MUTED}; background: {T.BG_SURFACE}; border: 1px solid {T.BORDER_SUBTLE}; }}
QLabel[role="preview"] {{ color: {T.ACCENT_TEXT}; background: {T.ACCENT_SOFT}; border: 1px solid {T.ACCENT_SOFT_BORDER}; }}
QPushButton[role="versionBtn"] {{
    color: {T.MUTED}; background: {T.BG_SURFACE}; border: 1px solid {T.BORDER_SUBTLE};
    border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600; min-height: 20px;
}}
QPushButton[role="versionBtn"]:hover {{
    color: {T.ACCENT_TEXT}; background: {T.ACCENT_SOFT}; border-color: {T.ACCENT_SOFT_BORDER};
}}
QFrame[role="updateCard"] {{
    background: {T.BG_SUBTLE}; border: 1px solid {T.BORDER_SUBTLE}; border-radius: 10px;
}}
QLabel[role="sideBadge1"], QLabel[role="sideBadge2"] {{
    border-radius: 5px; padding: 1px 6px; font-size: 11px; font-weight: 700;
}}
QLabel[role="sideBadge1"] {{ color: {T.ACCENT_TEXT}; background: {T.ACCENT_SOFT}; }}
QLabel[role="sideBadge2"] {{ color: {T.SIDE2_TEXT}; background: {T.SIDE2_SOFT}; }}
QLabel[role="detailBadge"] {{ border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 700; }}
QLabel[role="detailBadge"][tone="info"] {{ background: {T.ACCENT_SOFT}; color: {T.ACCENT_TEXT}; }}
QLabel[role="detailBadge"][tone="success"] {{ background: {T.EMERALD_SOFT}; color: {T.EMERALD_TEXT}; }}
QLabel[role="detailBadge"][tone="warning"] {{ background: {T.AMBER_SOFT}; color: {T.AMBER_TEXT}; }}
QLabel[role="detailBadge"][tone="danger"] {{ background: {T.ROSE_SOFT}; color: {T.ROSE_TEXT}; }}
QLabel[role="detailBadge"][tone="relocated"] {{ background: {T.VIOLET_SOFT}; color: {T.VIOLET_TEXT}; }}
QLabel[role="detailBadge"][tone="neutral"] {{ background: {T.BG_TRACK}; color: {T.INK_SECONDARY}; }}

QFrame[role="card"], QFrame[role="folderCard"] {{
    background: {T.BG_SURFACE}; border: 1px solid {T.BORDER_SUBTLE}; border-radius: 12px;
}}
QFrame[role="folderCard"][hovered="true"] {{ border-color: {T.BORDER_STRONG}; background: {T.CARD_HOVER_BG}; }}
QFrame[role="folderCard"][dragOver="true"] {{ border: 2px dashed {T.ACCENT}; background: {T.ACCENT_SOFT}; }}
QFrame[role="diagramLink"] {{ background: {T.BORDER_STRONG}; border-radius: 1px; }}
QFrame[role="scopeBar"] {{
    background: {T.BG_SUBTLE}; border: none;
    border-top: 1px solid {T.DIVIDER}; border-bottom: 1px solid {T.BORDER_SUBTLE};
}}
QFrame[role="filterTrack"] {{ background: {T.BG_TRACK}; border: none; border-radius: 9px; }}
QFrame[role="detailBar"] {{
    background: {T.BG_SUBTLE}; border: none; border-top: 1px solid {T.BORDER_SUBTLE};
    border-bottom-left-radius: 11px; border-bottom-right-radius: 11px;
}}
QFrame[role="detailBar"][multiSelect="true"] {{
    background: {T.ROW_SELECT_BG}; border-top: 1px solid {T.BORDER_STRONG};
}}
QFrame[role="vDivider"] {{ background: {T.BORDER_SUBTLE}; border: none; }}

QPushButton {{
    background: {T.BG_SURFACE}; color: {T.INK_SECONDARY}; border: 1px solid {T.BORDER_STRONG};
    border-radius: 8px; padding: 0 12px; font-size: 13px; font-weight: 600; min-height: 30px;
}}
QPushButton:hover {{ background: {T.BG_HOVER}; border-color: {T.SUBTLE_TEXT}; color: {T.INK}; }}
QPushButton:pressed {{ background: {T.BG_TRACK}; }}
QPushButton[keyboardFocus="true"]:focus {{ border-color: {T.ACCENT}; }}
QPushButton:disabled {{ color: {T.SUBTLE_TEXT}; background: {T.BG_SUBTLE}; border-color: {T.BORDER_SUBTLE}; }}

QPushButton[role="filterTab"] {{
    background: transparent; border: none; padding: 0; min-height: 0;
}}

QPushButton[role="ghostDanger"] {{
    background: transparent; color: {T.MUTED}; border: 1px solid transparent; padding: 0 10px; font-weight: 600;
}}
QPushButton[role="ghostDanger"]:hover {{ background: {T.ROSE_SOFT}; border-color: {T.ROSE_BORDER}; color: {T.ROSE_TEXT}; }}
QPushButton[role="ghostDanger"]:disabled {{ color: {T.SUBTLE_TEXT}; background: transparent; border-color: transparent; }}

QPushButton[role="stopDanger"] {{
    background: {T.ROSE_SOFT}; color: {T.ROSE_TEXT}; border: 1px solid {T.ROSE_BORDER}; padding: 0 14px; font-weight: 600;
}}
QPushButton[role="stopDanger"]:hover {{ background: {T.ROSE_SOFT}; border-color: {T.ROSE}; color: {T.ROSE_TEXT}; }}
QPushButton[role="stopDanger"]:disabled {{ background: {T.BG_SUBTLE}; border-color: {T.BORDER_SUBTLE}; color: {T.SUBTLE_TEXT}; }}

QPushButton[role="small"] {{
    background: {T.BG_SUBTLE}; color: {T.INK_SECONDARY}; border: 1px solid {T.BORDER_SUBTLE};
    border-radius: 7px; padding: 0 12px; font-size: 12px; min-height: 26px;
}}
QPushButton[role="small"]:hover {{ background: {T.BG_HOVER}; border-color: {T.BORDER_STRONG}; color: {T.INK}; }}
QPushButton[role="small"]:disabled {{ color: {T.SUBTLE_TEXT}; background: {T.BG_SUBTLE}; border-color: {T.DIVIDER}; }}

QPushButton[role="ctxBtn"] {{
    background: {T.BG_SURFACE}; color: {T.INK_SECONDARY}; border: 1px solid {T.BORDER_STRONG};
    border-radius: 6px; padding: 0 10px; font-size: 12px; font-weight: 600; min-height: 24px;
}}
QPushButton[role="ctxBtn"]:hover {{ background: {T.BG_HOVER}; border-color: {T.SUBTLE_TEXT}; color: {T.INK}; }}
QPushButton[role="ctxBtn"]:disabled {{ color: {T.SUBTLE_TEXT}; background: {T.BG_SUBTLE}; border-color: {T.BORDER_SUBTLE}; }}
QPushButton[role="ctxSide1"] {{
    background: {T.ACCENT_SOFT}; color: {T.ACCENT_TEXT}; border: 1px solid {T.ACCENT_SOFT_BORDER};
    border-radius: 6px; padding: 0 10px; font-size: 12px; font-weight: 600; min-height: 24px;
}}
QPushButton[role="ctxSide1"]:hover {{ background: {T.ACCENT_SOFT_HOVER}; border-color: {T.ACCENT_SOFT_BORDER_HOVER}; }}
QPushButton[role="ctxSide2"] {{
    background: {T.SIDE2_SOFT}; color: {T.SIDE2_TEXT}; border: 1px solid {T.SIDE2_SOFT_BORDER};
    border-radius: 6px; padding: 0 10px; font-size: 12px; font-weight: 600; min-height: 24px;
}}
QPushButton[role="ctxSide2"]:hover {{ background: {T.SIDE2_SOFT_HOVER}; border-color: {T.SIDE2_SOFT_BORDER_HOVER}; }}

QPushButton[role="swapBtn"] {{
    background: {T.BG_SURFACE}; border: 1px solid {T.BORDER_STRONG};
    border-radius: 15px; padding: 0; min-height: 28px;
}}
QPushButton[role="swapBtn"]:hover {{ background: {T.BG_HOVER}; border-color: {T.ACCENT}; }}
QPushButton[role="swapBtn"]:pressed {{ background: {T.BG_TRACK}; }}
QPushButton[role="swapBtn"]:disabled {{ background: {T.BG_SUBTLE}; border-color: {T.BORDER_SUBTLE}; }}

QPushButton[role="sidebarToggle"] {{
    background: transparent; color: {T.INK_SECONDARY}; border: 1px solid {T.BORDER_SUBTLE};
    padding: 0 11px; font-size: 12px;
}}
QPushButton[role="sidebarToggle"]:hover {{ background: {T.BG_HOVER}; border-color: {T.BORDER_STRONG}; color: {T.INK}; }}
QPushButton[role="sidebarToggle"]:checked {{
    background: {T.ACCENT_SOFT}; color: {T.ACCENT_TEXT}; border-color: {T.ACCENT_SOFT_BORDER};
}}

QPushButton[role="primary"] {{
    background: {T.ACCENT}; color: #FFFFFF; border: 1px solid {T.ACCENT};
    padding: 0 16px; font-weight: 700; min-height: 30px;
}}
QPushButton[role="primary"]:hover {{ background: {T.ACCENT_HOVER}; border-color: {T.ACCENT_HOVER}; color: #FFFFFF; }}
QPushButton[role="primary"]:pressed {{ background: {T.ACCENT_PRESSED}; border-color: {T.ACCENT_PRESSED}; }}
QPushButton[role="primary"][keyboardFocus="true"]:focus {{ border: 2px solid {T.ACCENT_SOFT_BORDER_HOVER}; }}
QPushButton[role="primary"]:disabled {{ background: {T.BORDER_SUBTLE}; color: {T.SUBTLE_TEXT}; border-color: {T.BORDER_SUBTLE}; }}

QPushButton[role="primarySide2"] {{
    background: {T.SIDE2_BTN}; color: #FFFFFF; border: 1px solid {T.SIDE2_BTN};
    padding: 0 16px; font-weight: 700; min-height: 30px;
}}
QPushButton[role="primarySide2"]:hover {{ background: {T.SIDE2_BTN_HOVER}; border-color: {T.SIDE2_BTN_HOVER}; color: #FFFFFF; }}
QPushButton[role="primarySide2"]:pressed {{ background: {T.SIDE2_BTN_PRESSED}; border-color: {T.SIDE2_BTN_PRESSED}; }}
QPushButton[role="primarySide2"][keyboardFocus="true"]:focus {{ border: 2px solid {T.SIDE2_SOFT_BORDER_HOVER}; }}
QPushButton[role="primarySide2"]:disabled {{ background: {T.BORDER_SUBTLE}; color: {T.SUBTLE_TEXT}; border-color: {T.BORDER_SUBTLE}; }}

QPushButton[role="danger"] {{
    background: {T.ROSE}; color: #FFFFFF; border: 1px solid {T.ROSE}; padding: 0 16px; font-weight: 700; min-height: 30px;
}}
QPushButton[role="danger"]:hover {{ background: {T.ROSE_HOVER}; border-color: {T.ROSE_HOVER}; color: #FFFFFF; }}

QPushButton[role="scan"] {{
    background: {T.ACCENT_SOFT}; color: {T.ACCENT_TEXT}; border: 1px solid {T.ACCENT_SOFT_BORDER}; font-size: 12px;
}}
QPushButton[role="scan"]:hover {{ background: {T.ACCENT_SOFT_HOVER}; border-color: {T.ACCENT_SOFT_BORDER_HOVER}; color: {T.ACCENT_TEXT}; }}
QPushButton[role="scan"]:disabled {{ background: {T.BG_SUBTLE}; border-color: {T.BORDER_SUBTLE}; color: {T.SUBTLE_TEXT}; }}

QPushButton[role="warning"] {{
    background: {T.AMBER_SOFT}; color: {T.AMBER_TEXT}; border: 1px solid {T.AMBER_BORDER}; padding: 0 11px; font-size: 12px;
}}
QPushButton[role="align"] {{
    background: {T.VIOLET_SOFT}; color: {T.VIOLET_TEXT}; border: 1px solid {T.VIOLET_BORDER}; padding: 0 11px; font-size: 12px;
}}
QPushButton[role="align"]:hover {{ background: {T.VIOLET_SOFT_HOVER}; border-color: {T.VIOLET_BORDER_HOVER}; color: {T.VIOLET_TEXT}; }}
QPushButton[role="align"]:disabled {{ background: {T.BG_SUBTLE}; border-color: {T.BORDER_SUBTLE}; color: {T.SUBTLE_TEXT}; }}
QPushButton[role="warning"]:hover, QPushButton[role="pendingLink"]:hover {{ background: {T.AMBER_SOFT_HOVER}; border-color: {T.AMBER_BORDER_STRONG}; }}
QPushButton[role="pendingLink"] {{
    background: {T.AMBER_SOFT}; color: {T.AMBER_TEXT}; border: 1px solid {T.AMBER_BORDER};
    border-radius: 10px; padding: 1px 9px; font-size: 11px; font-weight: 700; min-height: 20px;
}}
QPushButton[role="iconClose"] {{ background: transparent; border: none; border-radius: 7px; padding: 0; min-height: 26px; }}
QPushButton[role="iconClose"]:hover {{ background: {T.BG_HOVER}; }}

QLineEdit {{
    background: {T.BG_SUBTLE}; color: {T.INK}; border: 1px solid {T.BORDER_SUBTLE}; border-radius: 8px;
    padding: 0 10px; min-height: 30px; selection-background-color: {T.COUNT_SELECTED_BG}; selection-color: {T.INK};
}}
QLineEdit:hover {{ border-color: {T.BORDER_STRONG}; }}
QLineEdit:focus {{ background: {T.BG_SURFACE}; border-color: {T.ACCENT}; }}
QLineEdit[readOnly="true"] {{ background: {T.BG_SUBTLE}; color: {T.INK_SECONDARY}; border-color: {T.BORDER_SUBTLE}; }}

QAbstractItemView {{ selection-background-color: {T.SELECTION_BG}; selection-color: {T.INK}; }}
QTableView {{ selection-background-color: {T.SELECTION_BG}; background: {T.BG_SURFACE}; border: none; outline: 0; }}
QTreeWidget#folderTree {{ background: {T.BG_SUBTLE}; border: none; outline: 0; }}
QTreeWidget#folderTree::item {{ min-height: 34px; }}
QTreeWidget#folderTree::indicator {{ width: 16px; height: 16px; }}
QHeaderView {{ background: {T.BG_SUBTLE}; border: none; }}
QHeaderView::section {{
    background: {T.BG_SUBTLE}; color: {T.MUTED}; font-size: 12px; font-weight: 600;
    border: none; border-bottom: 1px solid {T.BORDER_SUBTLE}; padding: 0 12px 0 14px;
}}
QHeaderView::section:hover {{ background: {T.BG_HOVER}; color: {T.INK_SECONDARY}; }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 1px; border: none; }}
QScrollBar::handle:vertical {{ background: {T.BORDER_STRONG}; min-height: 28px; border-radius: 3px; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 1px 2px; border: none; }}
QScrollBar::handle:horizontal {{ background: {T.BORDER_STRONG}; min-width: 28px; border-radius: 3px; }}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{ background: {T.SUBTLE_TEXT}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QProgressBar {{ background: {T.BG_TRACK}; border: 0; border-radius: 3px; }}
QProgressBar::chunk {{ background: {T.ACCENT}; border-radius: 3px; }}
QPlainTextEdit {{
    background: {T.BG_SUBTLE}; color: {T.INK_SECONDARY}; border: 1px solid {T.BORDER_SUBTLE};
    border-radius: 8px; padding: 10px 12px; font-size: 12px;
}}
QMenu {{ background: transparent; border: none; padding: 6px; }}
QMenu::item {{ padding: 7px 18px 7px 12px; border-radius: 6px; font-size: 13px; color: {T.INK}; }}
QMenu::item:selected {{ color: {T.ACCENT_TEXT}; background: {T.ACCENT_SOFT}; }}
QMenu::icon {{ padding-left: 8px; }}
QMenu::separator {{ height: 1px; background: {T.BORDER_SUBTLE}; margin: 4px 8px; }}
QLabel[role="menuHeaderTitle"] {{ font-size: 13px; font-weight: 700; color: {T.INK}; }}
QLabel[role="menuHeaderSub"] {{ font-size: 11px; color: {T.MUTED}; }}
QLabel[role="menuSection"] {{ font-size: 11px; font-weight: 600; color: {T.SUBTLE_TEXT}; }}
"""


def draw_chevron(painter, cx, cy, direction, color, *, size=3.0, width=1.45):
    """Draw a minimal anti-aliased chevron pointing up, down, or right."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(
        QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    )
    half = size * 0.5
    path = QPainterPath()
    if direction == "down":
        path.moveTo(cx - size, cy - half)
        path.lineTo(cx, cy + half)
        path.lineTo(cx + size, cy - half)
    elif direction == "up":
        path.moveTo(cx - size, cy + half)
        path.lineTo(cx, cy - half)
        path.lineTo(cx + size, cy + half)
    else:  # right
        path.moveTo(cx - half, cy - size)
        path.lineTo(cx + half, cy)
        path.lineTo(cx - half, cy + size)
    painter.drawPath(path)
    painter.restore()


def draw_sync_checkbox(painter, center, state, enabled, hovered=False, *, pending=False):
    box = QRectF(center.x() - 8, center.y() - 8, 16, 16)
    marked = state != Qt.CheckState.Unchecked
    if pending:
        border = T.AMBER if hovered else T.AMBER_BORDER_STRONG
        fill = T.AMBER_SOFT_HOVER if hovered else T.AMBER_SOFT
    elif not enabled:
        border, fill = (T.CHECK_DISABLED_MARK, T.CHECK_DISABLED_MARK) if marked else (T.BORDER_STRONG, T.BG_HOVER)
    elif marked:
        border = fill = T.ACCENT_HOVER if hovered else T.ACCENT
    else:
        border = T.ACCENT if hovered else T.BORDER_STRONG
        fill = T.ACCENT_SOFT if hovered else T.BG_SURFACE

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(border), 1.35))
    painter.setBrush(QColor(fill))
    painter.drawRoundedRect(box, 4.5, 4.5)
    if marked:
        painter.setPen(
            QPen(QColor("#FFFFFF"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        )
        if state == Qt.CheckState.PartiallyChecked:
            painter.drawLine(QPointF(box.left() + 4.2, box.center().y()), QPointF(box.right() - 4.2, box.center().y()))
        else:
            path = QPainterPath(QPointF(box.left() + 3.8, box.top() + 8.3))
            path.lineTo(box.left() + 6.9, box.top() + 11.4)
            path.lineTo(box.left() + 12.2, box.top() + 5.2)
            painter.drawPath(path)
    painter.restore()


def app_icon_pixmap(size: int, scale: float = 1.0, *, inset: int = 8) -> QPixmap:
    pixels = round(size * scale)
    pixmap = QPixmap(pixels, pixels)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 128, size / 128)
    painter.translate(inset, inset)
    painter.scale((128 - 2 * inset) / 128, (128 - 2 * inset) / 128)

    tile = QPainterPath(QPointF(34, 1))
    tile.lineTo(94, 1)
    tile.cubicTo(119, 1, 127, 9, 127, 34)
    tile.lineTo(127, 94)
    tile.cubicTo(127, 119, 119, 127, 94, 127)
    tile.lineTo(34, 127)
    tile.cubicTo(9, 127, 1, 119, 1, 94)
    tile.lineTo(1, 34)
    tile.cubicTo(1, 9, 9, 1, 34, 1)
    tile.closeSubpath()

    background = QLinearGradient(14, 4, 114, 124)
    background.setColorAt(0, QColor("#3B82F6"))
    background.setColorAt(0.55, QColor("#2563EB"))
    background.setColorAt(1, QColor("#1D4ED8"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(background)
    painter.drawPath(tile)

    arrow = QPainterPath(QPointF(32, 58))
    arrow.cubicTo(34, 46, 43, 41, 55, 41)
    arrow.lineTo(94, 41)
    arrow.moveTo(80, 27)
    arrow.lineTo(94, 41)
    arrow.lineTo(80, 55)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(
        QPen(QColor("#FFFFFF"), 9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    )
    painter.drawPath(arrow)

    painter.translate(128, 128)
    painter.rotate(180)
    pen = painter.pen()
    pen.setColor(QColor("#A5F3FC"))
    painter.setPen(pen)
    painter.drawPath(arrow)
    painter.end()
    return pixmap


def interface_icon(
    name: str, size: int = 18, color: str = "", background: str = ""
) -> QIcon:
    color = color or T.MUTED
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    if background:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(QRectF(0, 0, 24, 24), 6.0, 6.0)
        painter.translate(4.8, 4.8)
        painter.scale(0.6, 0.6)

    pen = QPen(QColor(color), 1.75)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    def line(*points):
        path = QPainterPath(QPointF(*points[0]))
        for point in points[1:]:
            path.lineTo(QPointF(*point))
        painter.drawPath(path)

    if name == "folder":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.quadTo(3, 5, 5, 5)
        path.lineTo(9.4, 5)
        path.lineTo(11.4, 7.6)
        path.lineTo(19, 7.6)
        path.quadTo(21, 7.6, 21, 9.6)
        path.lineTo(21, 17.5)
        path.quadTo(21, 19.5, 19, 19.5)
        path.lineTo(5, 19.5)
        path.quadTo(3, 19.5, 3, 17.5)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "folders":
        line((2.5, 14.5), (2.5, 5.5), (4.2, 4), (8.8, 4), (10.5, 6), (17.5, 6))
        path = QPainterPath()
        path.moveTo(6, 10.5)
        path.quadTo(6, 9, 7.5, 9)
        path.lineTo(11.8, 9)
        path.lineTo(13.5, 11)
        path.lineTo(20, 11)
        path.quadTo(21.5, 11, 21.5, 12.5)
        path.lineTo(21.5, 18.5)
        path.quadTo(21.5, 20, 20, 20)
        path.lineTo(7.5, 20)
        path.quadTo(6, 20, 6, 18.5)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "archive":
        painter.drawRoundedRect(QRectF(3, 4, 18, 4.5), 1.4, 1.4)
        path = QPainterPath()
        path.moveTo(5, 8.5)
        path.lineTo(5, 18.2)
        path.quadTo(5, 20, 6.8, 20)
        path.lineTo(17.2, 20)
        path.quadTo(19, 20, 19, 18.2)
        path.lineTo(19, 8.5)
        painter.drawPath(path)
        line((9.8, 12.8), (14.2, 12.8))
    elif name == "log":
        painter.drawRoundedRect(QRectF(4.5, 3, 15, 18), 2.2, 2.2)
        line((8.5, 8.5), (15.5, 8.5))
        line((8.5, 12.2), (15.5, 12.2))
        line((8.5, 15.9), (12.8, 15.9))
    elif name == "home":
        line((3.5, 10.5), (12, 3.8), (20.5, 10.5))
        path = QPainterPath()
        path.moveTo(5.8, 9.2)
        path.lineTo(5.8, 18.5)
        path.quadTo(5.8, 20, 7.3, 20)
        path.lineTo(16.7, 20)
        path.quadTo(18.2, 20, 18.2, 18.5)
        path.lineTo(18.2, 9.2)
        painter.drawPath(path)
        line((10, 20), (10, 14.2), (14, 14.2), (14, 20))
    elif name == "sun":
        painter.drawEllipse(QRectF(8, 8, 8, 8))
        for p1, p2 in (
            ((12, 3), (12, 5.2)), ((12, 18.8), (12, 21)),
            ((3, 12), (5.2, 12)), ((18.8, 12), (21, 12)),
            ((5.6, 5.6), (7.2, 7.2)), ((16.8, 16.8), (18.4, 18.4)),
            ((18.4, 5.6), (16.8, 7.2)), ((7.2, 16.8), (5.6, 18.4)),
        ):
            line(p1, p2)
    elif name == "moon":
        path = QPainterPath(QPointF(19.5, 14.2))
        path.cubicTo(18.2, 17.5, 15.0, 19.8, 11.2, 19.6)
        path.cubicTo(6.6, 19.3, 3.3, 15.3, 3.8, 10.7)
        path.cubicTo(4.2, 7.0, 7.0, 4.1, 10.6, 3.6)
        path.cubicTo(9.0, 6.4, 9.4, 10.0, 11.7, 12.3)
        path.cubicTo(14.0, 14.6, 17.1, 15.1, 19.5, 14.2)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "monitor":
        painter.drawRoundedRect(QRectF(3, 4.5, 18, 12.2), 2.0, 2.0)
        line((9, 20), (15, 20))
        line((12, 16.7), (12, 20))
    elif name == "sidebar":
        painter.drawRoundedRect(QRectF(3, 4, 18, 16), 2.5, 2.5)
        line((9, 4.2), (9, 19.8))
    elif name == "swap":
        line((5, 8.5), (19, 8.5))
        line((15.5, 5), (19, 8.5), (15.5, 12))
        line((19, 15.5), (5, 15.5))
        line((8.5, 12), (5, 15.5), (8.5, 19))
    elif name == "search":
        painter.drawEllipse(QRectF(3.5, 3.5, 12, 12))
        line((14, 14), (20, 20))
    elif name == "scan":
        line((3.5, 8), (3.5, 5), (5, 3.5), (8, 3.5))
        line((16, 3.5), (19, 3.5), (20.5, 5), (20.5, 8))
        line((20.5, 16), (20.5, 19), (19, 20.5), (16, 20.5))
        line((8, 20.5), (5, 20.5), (3.5, 19), (3.5, 16))
        line((7, 12), (17, 12))
    elif name == "refresh":
        path = QPainterPath()
        path.arcMoveTo(QRectF(4, 4, 16, 16), 35)
        path.arcTo(QRectF(4, 4, 16, 16), 35, 285)
        painter.drawPath(path)
        line((17.2, 4.8), (19.6, 8.6), (15.3, 8.8))
    elif name == "pause":
        line((9, 5.5), (9, 18.5))
        line((15, 5.5), (15, 18.5))
    elif name == "play":
        line((8.5, 5.5), (18.5, 12), (8.5, 18.5), (8.5, 5.5))
    elif name == "info":
        painter.drawEllipse(QRectF(3, 3, 18, 18))
        line((12, 11.2), (12, 16.2))
        painter.drawPoint(QPointF(12, 7.9))
    elif name == "warning":
        path = QPainterPath()
        path.moveTo(12, 3.8)
        path.lineTo(20.6, 19.2)
        path.lineTo(3.4, 19.2)
        path.closeSubpath()
        painter.drawPath(path)
        line((12, 9.6), (12, 13.8))
        painter.drawPoint(QPointF(12, 16.5))
    elif name == "close":
        line((6, 6), (18, 18))
        line((18, 6), (6, 18))
    elif name == "check":
        line((5, 12.5), (10, 17.5), (19.5, 7))
    elif name == "move":
        line((4, 8), (16, 8))
        line((13, 5), (16, 8), (13, 11))
        line((20, 16), (8, 16))
        line((11, 13), (8, 16), (11, 19))
    elif name == "folder_open":
        path = QPainterPath()
        path.moveTo(3, 18)
        path.lineTo(3, 6.5)
        path.quadTo(3, 5, 4.5, 5)
        path.lineTo(9.2, 5)
        path.lineTo(11, 7.5)
        path.lineTo(18.5, 7.5)
        path.quadTo(20, 7.5, 20, 9)
        path.lineTo(20, 11)
        painter.drawPath(path)
        line((3, 18), (6.2, 11.2), (21.2, 11.2), (18.5, 18.5), (3, 18.5))
    elif name == "download":
        line((12, 4), (12, 15))
        line((7.5, 11), (12, 15.5), (16.5, 11))
        line((4.5, 16.5), (4.5, 19.5), (19.5, 19.5), (19.5, 16.5))
    elif name == "external":
        line((14, 4.5), (19.5, 4.5), (19.5, 10))
        line((11, 13), (19.5, 4.5))
        path = QPainterPath()
        path.moveTo(11, 5.5)
        path.lineTo(6.5, 5.5)
        path.quadTo(4.5, 5.5, 4.5, 7.5)
        path.lineTo(4.5, 17.5)
        path.quadTo(4.5, 19.5, 6.5, 19.5)
        path.lineTo(16.5, 19.5)
        path.quadTo(18.5, 19.5, 18.5, 17.5)
        path.lineTo(18.5, 13)
        painter.drawPath(path)
    elif name == "stop":
        painter.drawRoundedRect(QRectF(6.5, 6.5, 11, 11), 2.2, 2.2)
    elif name == "history":
        path = QPainterPath()
        path.arcMoveTo(QRectF(4, 4, 16, 16), 135)
        path.arcTo(QRectF(4, 4, 16, 16), 135, -295)
        painter.drawPath(path)
        line((4.2, 5.2), (4.2, 9.5), (8.5, 9.5))
        line((12, 8), (12, 12.2), (15, 14))
    elif name == "filter":
        line((4, 6), (20, 6), (14, 12.6), (14, 18.5), (10, 19.8), (10, 12.6), (4, 6))
    elif name == "restore":
        line((4.5, 9.5), (9, 5))
        line((4.5, 9.5), (9, 14))
        path = QPainterPath(QPointF(5, 9.5))
        path.lineTo(14.5, 9.5)
        path.quadTo(19.5, 9.5, 19.5, 14.2)
        path.quadTo(19.5, 19, 14.5, 19)
        path.lineTo(9.5, 19)
        painter.drawPath(path)
    elif name == "eye_off":
        path = QPainterPath(QPointF(3.2, 12))
        path.quadTo(12, 4.8, 20.8, 12)
        path.quadTo(12, 19.2, 3.2, 12)
        painter.drawPath(path)
        painter.drawEllipse(QRectF(9.5, 9.5, 5, 5))
        line((4.5, 4.5), (19.5, 19.5))
    elif name == "copy":
        painter.drawRoundedRect(QRectF(8.5, 8.5, 11, 11.5), 2.0, 2.0)
        path = QPainterPath(QPointF(15.5, 8.5))
        path.lineTo(15.5, 6)
        path.quadTo(15.5, 4, 13.5, 4)
        path.lineTo(6.5, 4)
        path.quadTo(4.5, 4, 4.5, 6)
        path.lineTo(4.5, 13.5)
        path.quadTo(4.5, 15.5, 6.5, 15.5)
        path.lineTo(8.5, 15.5)
        painter.drawPath(path)
    elif name == "check_box":
        painter.drawRoundedRect(QRectF(4, 4, 16, 16), 3.2, 3.2)
        line((8, 12.2), (10.8, 15), (16.2, 9.2))
    elif name == "uncheck_box":
        painter.drawRoundedRect(QRectF(4, 4, 16, 16), 3.2, 3.2)
        line((8.5, 12), (15.5, 12))
    elif name == "dot":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(12, 12), 4.8, 4.8)
    painter.end()
    return QIcon(pixmap)
