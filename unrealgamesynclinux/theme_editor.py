"""Live editors for the colors and styles of the Custom preset."""

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QDialog, QFormLayout, QHBoxLayout, QPushButton, QScrollArea,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from .themes import PRESETS, STYLE_RANGES, Theme, custom_theme, preset_theme, theme_selection, visual_colors


COLOR_GROUPS = {
    "Surfaces": {
        "window": "Window", "panel": "Panel and list background", "alternate": "Alternating list rows",
        "column_header": "Table headers", "border": "Control borders", "panel_border": "Panel borders",
        "splitter": "Resize handles", "splitter_hover": "Hovered resize handles", "tooltip": "Tooltips",
    },
    "Text and controls": {
        "text": "Text", "muted": "Secondary text", "disabled": "Disabled text", "placeholder": "Placeholder text",
        "link": "Links", "tooltip_text": "Tooltip text", "button": "Button background", "hover": "Control hover and focus",
        "primary": "Primary action background", "primary_text": "Primary action text",
        "selection": "Selection background", "selection_text": "Selection text",
    },
    "Changelists": {
        "current": "Synced changelist background", "good": "Good review text", "bad": "Bad review text",
        "badge_code": "Code", "badge_content": "Content", "badge_uefn": "UEFN",
        "badge_starting": "Starting", "badge_success": "Succeeded", "badge_warning": "Warning",
        "badge_failure": "Failed", "badge_skipped": "Skipped", "badge_unknown": "Unknown",
    },
}

STYLE_LABELS = {
    "font_size": "Text size",
    "spacing": "Control spacing",
    "radius": "Corner radius",
    "border_width": "Border width",
}


class ThemeEditor(QWidget):
    preview_changed = Signal(dict)

    def __init__(self, options, system_palette, parent=None):
        super().__init__(parent)
        self.system_palette = system_palette
        self.preset = QComboBox()
        self.copy_from = QComboBox()
        for key, label in PRESETS.items():
            self.preset.addItem(label, key)
            if key != "custom":
                self.copy_from.addItem(label, key)
        self.preset.setItemData(self.preset.findData("default"), "The original UnrealGameSyncLinux colors and controls.", Qt.ItemDataRole.ToolTipRole)
        self.preset.setItemData(self.preset.findData("system"), "Use your desktop’s colors.", Qt.ItemDataRole.ToolTipRole)
        self.preset.setCurrentIndex(self.preset.findData(theme_selection(options)))

        self.base = "default"
        self.colors = {}
        self.swatches = {}
        self.style_fields = {}
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(45)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.timeout.connect(self.preview)

        self.editor = QWidget()
        editor_layout = QVBoxLayout(self.editor)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        copy_layout = QHBoxLayout()
        copy_layout.addWidget(self.copy_from, 1)
        copy = QPushButton("Copy preset")
        copy.clicked.connect(self.copy_preset)
        copy_layout.addWidget(copy)
        copy_form = QFormLayout()
        copy_form.addRow("Copy colors and style from", copy_layout)
        editor_layout.addLayout(copy_form)

        tabs = QTabWidget()
        for group, fields in COLOR_GROUPS.items():
            colors = QWidget()
            form = QFormLayout(colors)
            for key, label in fields.items():
                button = QPushButton()
                button.setAccessibleName(label)
                button.clicked.connect(lambda checked=False, name=key, title=label: self.choose_color(name, title))
                self.swatches[key] = button
                form.addRow(label, button)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(colors)
            tabs.addTab(scroll, group)

        styles = QWidget()
        form = QFormLayout(styles)
        self.font = QComboBox()
        self.font.addItem("Desktop font", "")
        for family in QFontDatabase.families():
            self.font.addItem(family, family)
        self.font.currentIndexChanged.connect(self.preview)
        form.addRow("Typeface", self.font)
        for key, (minimum, maximum) in STYLE_RANGES.items():
            field = QSpinBox()
            field.setRange(minimum, maximum)
            field.setSuffix(" px")
            field.valueChanged.connect(self.preview)
            self.style_fields[key] = field
            form.addRow(STYLE_LABELS[key], field)
        tabs.addTab(styles, "Style")
        editor_layout.addWidget(tabs)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Theme preset", self.preset)
        layout.addLayout(form)
        layout.addWidget(self.editor, 1)
        self.preset.currentIndexChanged.connect(self.select_preset)

        saved = options.get("custom_theme")
        base = saved.get("base") if isinstance(saved, dict) else None
        self.set_custom(custom_theme(options), base if isinstance(base, str) and base in PRESETS and base != "custom" else "default")
        self.editor.setVisible(self.preset.currentData() == "custom")

    def set_custom(self, theme, base):
        self.base = base
        self.copy_from.setCurrentIndex(self.copy_from.findData(base))
        for key, value in theme.colors.items():
            self.set_color(key, value)
        font_index = self.font.findData(theme.font)
        if font_index < 0:
            self.font.addItem(theme.font, theme.font)
            font_index = self.font.count() - 1
        with QSignalBlocker(self.font):
            self.font.setCurrentIndex(font_index)
        for key, field in self.style_fields.items():
            with QSignalBlocker(field):
                field.setValue(getattr(theme, key))

    def copy_preset(self):
        key = self.copy_from.currentData()
        theme = Theme(visual_colors(self.system_palette())) if key == "system" else preset_theme(key)
        self.set_custom(theme, key)
        self.preview()

    def set_color(self, key, value):
        self.colors[key] = value
        swatch = QPixmap(22, 16)
        swatch.fill(QColor(value))
        self.swatches[key].setIcon(QIcon(swatch))
        self.swatches[key].setText(value.upper())

    def choose_color(self, key, label):
        original = self.colors[key]
        picker = QColorDialog(QColor(original), self)
        picker.setWindowTitle(label)
        picker.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)

        def changed(color):
            if color.isValid():
                self.set_color(key, color.name())
                self.preview_timer.start()

        picker.currentColorChanged.connect(changed)
        if picker.exec() == QDialog.DialogCode.Accepted:
            self.set_color(key, picker.selectedColor().name())
        else:
            self.set_color(key, original)
        self.preview()

    def select_preset(self):
        self.editor.setVisible(self.preset.currentData() == "custom")
        self.preview()

    def preview(self):
        self.preview_timer.stop()
        self.preview_changed.emit(self.value())

    def value(self):
        style = {key: field.value() for key, field in self.style_fields.items()}
        return {
            "theme": self.preset.currentData(),
            "custom_theme": {"base": self.base, "colors": dict(self.colors), "font": self.font.currentData(), **style},
        }
