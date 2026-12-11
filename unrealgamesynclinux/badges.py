"""Compact changelist badges that preserve Qt's selection and row backgrounds."""

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from .themes import BADGE_COLORS, active_theme, blend_colors

BADGES_ROLE = Qt.ItemDataRole.UserRole + 1
DIM_BADGES_ROLE = Qt.ItemDataRole.UserRole + 2
TYPE_BADGES = (("ContainsCode", "Code"), ("ContainsContent", "Content"), ("ContainsUEFN", "UEFN"))

# Fill colors for dark and light system palettes respectively.
COLORS = BADGE_COLORS


def contrasting_ink(background, preferred):
    def luminance(color):
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                  for value in color.getRgbF()[:3]]
        return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

    levels = sorted((luminance(background), luminance(preferred)))
    if (levels[1] + 0.05) / (levels[0] + 0.05) >= 4.5:
        return preferred
    return QColor("#ffffff" if luminance(background) < 0.18 else "#000000")


def build_report_url(value):
    url = QUrl(value or "")
    if url.isValid() and url.scheme() in ("http", "https") and url.host():
        return url
    return None


class BadgeDelegate(QStyledItemDelegate):
    @staticmethod
    def badge_layout(option, badges):
        rect = option.rect.adjusted(6, 2, -6, -2)
        metrics = option.fontMetrics
        height = min(metrics.height() + 4, rect.height())
        left = rect.left()
        top = rect.top() + (rect.height() - height) / 2
        for label, category, url in badges:
            available = rect.right() - left + 1
            if available < 12 + metrics.horizontalAdvance("…"):
                break
            text = metrics.elidedText(label, Qt.TextElideMode.ElideRight, available - 12)
            width = metrics.horizontalAdvance(text) + 12
            yield QRectF(left, top, width, height), text, category, url
            left += width + 4

    def report_at(self, option, index, position):
        self.initStyleOption(option, index)
        for rect, _, _, url in self.badge_layout(option, index.data(BADGES_ROLE) or ()):
            if rect.contains(position):
                return url
        return None

    def paint(self, painter, option, index):
        badges = index.data(BADGES_ROLE)
        dim = index.data(DIM_BADGES_ROLE)
        if not badges and not dim:
            super().paint(painter, option, index)
            return

        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        theme = active_theme()
        high_contrast = theme is not None and theme.high_contrast
        selected = bool(styled.state & QStyle.StateFlag.State_Selected)
        if dim == "row":
            muted = styled.palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
            if high_contrast:
                muted = contrasting_ink(styled.palette.color(QPalette.ColorRole.Highlight), muted)
            styled.palette.setColor(QPalette.ColorRole.HighlightedText, muted)
        if badges:
            styled.text = ""
        widget = styled.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, widget)
        if not badges:
            return

        dark = styled.palette.color(QPalette.ColorRole.Base).lightnessF() < 0.5
        radius = max(0, theme.radius - 1) if theme else 4
        preferred_ink = QColor("#18212a" if dark else "#ffffff")
        painter.save()
        painter.setClipRect(styled.rect, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if dim and not high_contrast:
            painter.setOpacity(0.5)
        painter.setFont(styled.font)
        for badge_rect, text, category, _ in self.badge_layout(styled, badges):
            color = theme.colors.get(f"badge_{category}", theme.colors["badge_unknown"]) if theme else COLORS.get(category, COLORS["unknown"])[0 if dark else 1]
            fill = QColor(color)
            if dim and high_contrast:
                background = styled.palette.color(QPalette.ColorRole.Highlight if selected else QPalette.ColorRole.Base)
                fill = blend_colors(background, fill, 0.5)
            painter.setBrush(fill)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_rect, radius, radius)
            painter.setPen(contrasting_ink(fill, preferred_ink))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
