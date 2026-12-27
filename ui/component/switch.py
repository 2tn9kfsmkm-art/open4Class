"""带文字的功能开关和带勾的多选框。保留 Qt 原有键盘操作和状态信号。"""
from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QStyle, QStyledItemDelegate

from ui import tokens


def _height(metrics):
    return max(28, metrics.height() + 4)


def _draw_switch(painter, rect, checked):
    painter.setRenderHint(QPainter.Antialiasing)
    h = rect.height()
    color = tokens.COLORS['primary'] if checked else '#596574'
    ink = QColor(tokens.contrast_ink(color))
    painter.setPen(QPen(QColor(tokens.accent_text() if checked else color), 1))
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), h / 2, h / 2)
    painter.setPen(Qt.NoPen)
    painter.setBrush(ink)
    knob = rect.right() - h + 1 if checked else rect.left()
    painter.drawEllipse(QRect(knob + 4, rect.y() + 4, h - 8, h - 8))
    text = rect.adjusted(3, 0, -h, 0) if checked else rect.adjusted(h, 0, -3, 0)
    painter.setPen(ink)
    font = painter.font()
    font.setPixelSize(round(h * .58))
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(text, Qt.AlignCenter, '开' if checked else '关')


class Switch(QCheckBox):
    multiple = False

    def sizeHint(self):
        self.ensurePolished()
        fm = self.fontMetrics()
        h = _height(fm)
        return QSize((h if self.multiple else 2 * h) + fm.horizontalAdvance(self.text()) + 20,
                     max(42, h + 8))

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(.5)
        h = _height(self.fontMetrics())
        width = h if self.multiple else h * 2
        rect = QRect(4, (self.height() - h) // 2, width, h)
        if self.multiple:
            box = rect.adjusted(3, 3, -3, -3)
            color = tokens.COLORS['primary']
            painter.setPen(QPen(QColor('#687485'), 1.5))
            painter.setBrush(QColor(color if self.isChecked() else '#FFFFFF'))
            painter.drawRoundedRect(box, 4, 4)
            if self.isChecked():
                painter.setPen(QPen(QColor(tokens.contrast_ink(color)), max(2, h // 10)))
                mid = box.center()
                painter.drawLine(mid.x() - h // 5, mid.y(), mid.x() - 1, mid.y() + h // 7)
                painter.drawLine(mid.x() - 1, mid.y() + h // 7, mid.x() + h // 5, mid.y() - h // 6)
        else:
            _draw_switch(painter, rect, self.isChecked())
        painter.setFont(self.font())
        painter.setPen(self.palette().windowText().color())
        painter.drawText(self.rect().adjusted(width + 14, 0, -2, 0),
                         Qt.AlignLeft | Qt.AlignVCenter, self.text())
        if self.hasFocus():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(tokens.accent_text()), 1, Qt.DashLine))
            painter.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), 6, 6)


class ChoiceBox(Switch):
    multiple = True


class SwitchDelegate(QStyledItemDelegate):
    """表格用原有 CheckStateRole 存储，点击整个开关单元格即可切换。"""

    def sizeHint(self, option, index):
        h = _height(option.fontMetrics)
        return QSize(2 * h + 24, max(44, h + 12))

    def paint(self, painter, option, index):
        painter.save()
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
        painter.setFont(option.font)
        h = _height(option.fontMetrics)
        rect = QRect(0, 0, 2 * h, h)
        rect.moveCenter(option.rect.center())
        _draw_switch(painter, rect, index.data(Qt.CheckStateRole) == Qt.Checked.value)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                            QEvent.MouseButtonDblClick):
            if event.button() != Qt.LeftButton or not option.rect.contains(event.position().toPoint()):
                return False
            if event.type() != QEvent.MouseButtonRelease:
                return True
            checked = index.data(Qt.CheckStateRole) == Qt.Checked.value
            return model.setData(index, Qt.Unchecked.value if checked else Qt.Checked.value,
                                 Qt.CheckStateRole)
        return super().editorEvent(event, model, option, index)
