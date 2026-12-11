"""Compact changelist badges that preserve Qt's selection and row backgrounds."""

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem


BADGES_ROLE = Qt.ItemDataRole.UserRole + 1
DIM_BADGES_ROLE = Qt.ItemDataRole.UserRole + 2
TYPE_BADGES = (("ContainsCode", "Code"), ("ContainsContent", "Content"), ("ContainsUEFN", "UEFN"))

# Fill colors for dark and light palettes respectively.
COLORS = {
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
        if dim == "row":
            styled.palette.setColor(QPalette.ColorRole.HighlightedText, styled.palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
        if badges:
            styled.text = ""
        widget = styled.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, widget)
        if not badges:
            return

        dark = styled.palette.color(QPalette.ColorRole.Base).lightnessF() < 0.5
        painter.save()
        painter.setClipRect(styled.rect, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if dim:
            painter.setOpacity(0.5)
        painter.setFont(styled.font)
        for badge_rect, text, category, _ in self.badge_layout(styled, badges):
            painter.setBrush(QColor(COLORS.get(category, COLORS["unknown"])[0 if dark else 1]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_rect, 4, 4)
            painter.setPen(QColor("#18212a" if dark else "#ffffff"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
