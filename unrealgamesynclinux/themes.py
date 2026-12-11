"""Theme presets and the application-wide Qt appearance."""

from dataclasses import dataclass
import re

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


PRESETS = {
    "default": "Default",
    "system": "System",
    "light": "Light",
    "dark": "Dark",
    "high-contrast": "High Contrast",
    "custom": "Custom",
}

BADGE_COLORS = {
    "code": ("#8ac1ff", "#255d9a"),
    "content": ("#bfb0ff", "#64449c"),
    "uefn": ("#fda5d5", "#9d3e77"),
    "starting": ("#91ccec", "#27617d"),
    "failure": ("#ff9b86", "#9e3b2e"),
    "warning": ("#f6ce77", "#805711"),
    "success": ("#95d89b", "#286a3b"),
    "skipped": ("#bac3cf", "#5d6673"),
    "unknown": ("#bac3cf", "#5d6673"),
}

ROLE_COLORS = {
    "window": QPalette.ColorRole.Window,
    "text": QPalette.ColorRole.Text,
    "panel": QPalette.ColorRole.Base,
    "alternate": QPalette.ColorRole.AlternateBase,
    "button": QPalette.ColorRole.Button,
    "selection": QPalette.ColorRole.Highlight,
    "selection_text": QPalette.ColorRole.HighlightedText,
    "tooltip": QPalette.ColorRole.ToolTipBase,
    "tooltip_text": QPalette.ColorRole.ToolTipText,
    "placeholder": QPalette.ColorRole.PlaceholderText,
}

DEFAULT_COLORS = {
    "window": "#161c27", "text": "#e4ebf5", "panel": "#101620", "alternate": "#192230",
    "button": "#253143", "selection": "#215e61", "selection_text": "#ffffff",
    "tooltip": "#253143", "tooltip_text": "#ffffff", "placeholder": "#8796aa",
    "disabled": "#738094", "muted": "#9baabd", "link": "#8dddf4",
    "border": "#354257", "panel_border": "#2a3749", "hover": "#70c9ba",
    "primary": "#287c71", "primary_text": "#ffffff", "column_header": "#202b3a",
    "splitter": "#253143", "splitter_hover": "#4a6379", "current": "#215e61",
    "good": "#72d6c4", "bad": "#e88787",
}

OVERRIDES = {
    "light": {
        "window": "#f0f3f8", "text": "#202b3b", "panel": "#ffffff", "alternate": "#f3f6fa",
        "button": "#e6ecf5", "selection": "#285da8", "tooltip": "#25384d", "placeholder": "#586c82",
        "disabled": "#657489", "muted": "#526781", "link": "#164c77", "border": "#a7b5c8",
        "panel_border": "#bfcbd9", "hover": "#3865a5", "primary": "#245b9e", "column_header": "#e2eaf5",
        "splitter": "#d4dfed", "splitter_hover": "#91add0", "current": "#d2e8e4", "good": "#17644b",
        "bad": "#a22c43",
    },
    "dark": {
        "window": "#202026", "text": "#eeedf5", "panel": "#18181f", "alternate": "#23232d",
        "button": "#2e2e39", "selection": "#53447e", "tooltip": "#38364a", "placeholder": "#9995ad",
        "disabled": "#827d96", "muted": "#b7b2c9", "link": "#cec1ff", "border": "#4e495f",
        "panel_border": "#433f51", "hover": "#b89cff", "primary": "#634da1", "column_header": "#30303d",
        "splitter": "#353240", "splitter_hover": "#6b5c8b", "current": "#3e355a", "good": "#8cd9ac",
        "bad": "#f5a1aa",
    },
    "high-contrast": {
        "window": "#08090b", "text": "#ffffff", "panel": "#000000", "alternate": "#141414",
        "button": "#191b1d", "selection": "#fce248", "selection_text": "#0a0a0a", "tooltip": "#242424",
        "placeholder": "#c4c4c4", "disabled": "#aaaaaa", "muted": "#dfdfdf", "link": "#a2e8ff",
        "border": "#c4c4c4", "panel_border": "#b0b0b0", "hover": "#fce248", "primary": "#fce248",
        "primary_text": "#0a0a0a", "column_header": "#202226", "splitter": "#797979",
        "splitter_hover": "#fce248", "current": "#193c5c", "good": "#9df6a3", "bad": "#ffa5a1",
    },
}

STYLE_RANGES = {
    "font_size": (11, 24),
    "spacing": (3, 16),
    "radius": (0, 14),
    "border_width": (1, 3),
}


@dataclass(frozen=True)
class Theme:
    colors: dict[str, str]
    font: str = ""
    font_size: int = 13
    spacing: int = 8
    radius: int = 5
    border_width: int = 1
    high_contrast: bool = False


def visual_colors(palette):
    """Seed a custom preset from the desktop's Qt palette."""
    dark = palette.color(QPalette.ColorRole.Base).lightnessF() < 0.5
    colors = preset_theme("dark" if dark else "light").colors | {key: palette.color(role).name() for key, role in ROLE_COLORS.items()} | {
        "link": palette.color(QPalette.ColorRole.Link).name(),
        "disabled": palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text).name(),
        "muted": palette.color(QPalette.ColorRole.PlaceholderText).name(),
        "border": palette.color(QPalette.ColorRole.Mid).name(),
        "panel_border": palette.color(QPalette.ColorRole.Mid).name(),
        "column_header": palette.color(QPalette.ColorRole.Button).name(),
        "splitter": palette.color(QPalette.ColorRole.Button).name(),
        "primary": palette.color(QPalette.ColorRole.Highlight).name(),
        "primary_text": palette.color(QPalette.ColorRole.HighlightedText).name(),
        "current": system_current_color(palette),
        "hover": palette.color(QPalette.ColorRole.Highlight).name(),
    }
    return colors


def preset_theme(key):
    colors = DEFAULT_COLORS | OVERRIDES.get(key, {})
    side = int(key == "light")
    colors.update({f"badge_{name}": pair[side] for name, pair in BADGE_COLORS.items()})
    if key == "high-contrast":
        return Theme(colors, high_contrast=True)
    return Theme(colors)


def theme_selection(options):
    key = options.get("theme")
    return key if isinstance(key, str) and key in PRESETS else "default"


def custom_theme(options):
    saved = options.get("custom_theme")
    if not isinstance(saved, dict):
        return preset_theme("default")
    base = saved.get("base")
    preset = preset_theme(base if isinstance(base, str) and base in PRESETS else "default")
    overrides = saved.get("colors")
    colors = dict(preset.colors)
    if isinstance(overrides, dict):
        colors.update({key: value for key, value in overrides.items()
                       if key in colors and isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)})
    styles = {}
    for key, (minimum, maximum) in STYLE_RANGES.items():
        value = saved.get(key)
        if type(value) is int and minimum <= value <= maximum:
            styles[key] = value
    font = saved.get("font", "")
    if isinstance(font, str) and re.fullmatch(r"[\w .+()&-]{1,120}", font):
        styles["font"] = font
    return Theme(colors, **({key: getattr(preset, key) for key in STYLE_RANGES} | styles),
                 high_contrast=preset.high_contrast)


def active_theme():
    return getattr(QApplication.instance(), "_ugs_theme", None)


def system_current_color(palette):
    return blend_colors(palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Highlight), 0.22).name()


def blend_colors(background, foreground, amount):
    return QColor.fromRgbF(*(base * (1 - amount) + tint * amount
                            for base, tint in zip(background.getRgbF()[:3], foreground.getRgbF()[:3])))


def theme_color(palette, name):
    theme = active_theme()
    if theme is not None:
        return theme.colors[name]
    if name == "link":
        return palette.color(QPalette.ColorRole.Link).name()
    dark = palette.color(QPalette.ColorRole.Base).lightnessF() < 0.5
    if name == "current":
        return system_current_color(palette)
    return ("#72d6c4" if dark else "#17644b") if name == "good" else ("#e88787" if dark else "#a22c43")


def apply_app_theme(app, theme, *, default=False, system_palette=None):
    colors = theme.colors
    palette = QPalette(system_palette if system_palette is not None else app.palette())
    for key, role in ROLE_COLORS.items():
        palette.setColor(role, QColor(colors[key]))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        palette.setColor(role, QColor(colors["text"]))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(colors["disabled"]))
    if not default:
        palette.setColor(QPalette.ColorRole.Link, QColor(colors["link"]))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["disabled"]))
    app.setPalette(palette)
    apply_theme_style(app, theme)


def apply_theme_style(app, theme):
    colors = theme.colors
    app._ugs_theme = theme
    spacing, radius, border = theme.spacing, theme.radius, theme.border_width
    inset_radius = max(0, radius - 1)
    font = f'font-family: "{theme.font}";' if theme.font else ""
    app.setStyleSheet(f"""
        QWidget {{ font-size: {theme.font_size}px; {font} }}
        QLabel#title {{ font-size: 27px; font-weight: 600; }}
        QLabel#brand {{ color: {colors['good']}; font-size: 17px; font-weight: 700; padding: 10px 0 22px; }}
        QLabel#muted {{ color: {colors['muted']}; }}
        QPushButton {{ padding: {spacing}px {spacing + 4}px; border: {border}px solid {colors['border']}; border-radius: {radius}px; }}
        QPushButton:hover {{ border-color: {colors['hover']}; }}
        QPushButton#primary {{ background: {colors['primary']}; color: {colors['primary_text']}; font-weight: 600; }}
        QPushButton:disabled {{ border-color: {colors['button']}; }}
        QLineEdit {{ padding: {spacing}px; border: {border}px solid {colors['border']}; border-radius: {inset_radius}px; }}
        QPlainTextEdit, QTableWidget, QListWidget {{ border: {border}px solid {colors['panel_border']}; border-radius: {inset_radius}px; }}
        QListWidget::item {{ padding: {spacing + 4}px {spacing}px; }}
        QHeaderView::section {{ background: {colors['column_header']}; padding: {spacing}px; border: none; }}
        QSplitter::handle {{ background: {colors['splitter']}; }}
        QSplitter::handle:hover {{ background: {colors['splitter_hover']}; }}
    """ + (f"QPushButton:focus, QLineEdit:focus {{ border-color: {colors['hover']}; }}" if theme.high_contrast else ""))


class ThemeManager(QObject):
    changed = Signal()

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.system_palette = QPalette(app.palette())
        app.setStyle("Fusion")
        self.key = "system"
        self._applying = False
        app.paletteChanged.connect(self._system_palette_changed)

    def _system_palette_changed(self, palette):
        if self.key == "system" and not self._applying:
            self.system_palette = QPalette(palette)
            self._applying = True
            try:
                apply_theme_style(self.app, Theme(visual_colors(self.system_palette)))
            finally:
                self._applying = False
            self.changed.emit()

    def apply(self, options):
        self._applying = True
        try:
            self.key = theme_selection(options)
            if self.key == "system":
                self.app.setPalette(QPalette())
                self.system_palette = QPalette(self.app.palette())
                apply_theme_style(self.app, Theme(visual_colors(self.system_palette)))
            else:
                theme = custom_theme(options) if self.key == "custom" else preset_theme(self.key)
                apply_app_theme(self.app, theme, default=self.key == "default", system_palette=self.system_palette)
        finally:
            self._applying = False
        self.changed.emit()
