"""临时作息和周作息共用的触屏时间选择器。"""

from PySide6.QtCore import Qt, QTime, QRect
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ui import tokens


class TimeWheel(QWidget):
    """中间一行即所选值，拖动时跟随手指，松手时吸附到最近一行。"""

    def __init__(self, count, value, label):
        super().__init__()
        self.count = count
        self._start = None
        self.set_value(value)
        self.setAccessibleName(label)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    def set_value(self, value):
        self.value = max(0, min(self.count - 1, value))
        self._offset = 0
        self.setAccessibleDescription(f'{self.value:02d}')
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        step = self.height() // 5
        center = QRect(2, 2 * step, self.width() - 4, step)
        painter.setBrush(QColor(tokens.COLORS['primary-soft']))
        painter.setPen(QColor(tokens.COLORS['primary']) if self.hasFocus() else Qt.NoPen)
        painter.drawRoundedRect(center, 10, 10)
        font = self.font()
        font.setPixelSize(int(step * .54))
        for value in range(self.count):
            delta = (value - self.value) * step + self._offset
            if abs(delta) >= 3 * step:
                continue
            selected = abs(delta) <= step // 2
            font.setBold(selected)
            painter.setFont(font)
            painter.setPen(QColor(tokens.accent_text() if selected else '#586578'))
            painter.drawText(center.translated(0, delta), Qt.AlignCenter, f'{value:02d}')

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._start = event.position().y()

    def mouseMoveEvent(self, event):
        if self._start is not None:
            step = self.height() // 5
            delta = round(event.position().y() - self._start)
            self._offset = max((self.value - self.count + 1) * step,
                               min(self.value * step, delta))
            self.update()

    def mouseReleaseEvent(self, event):
        if self._start is None or event.button() != Qt.LeftButton:
            return
        step = self.height() // 5
        y = event.position().y()
        if abs(y - self._start) < step / 6:
            self.set_value(self.value + int(y // step) - 2)
        else:
            self.set_value(self.value + round((self._start - y) / step))
        self._start = None

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.set_value(self.value + (-1 if delta > 0 else 1))
        event.accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.set_value(self.value + (1 if event.key() == Qt.Key_Down else -1))
        else:
            super().keyPressEvent(event)


class TimePicker(QDialog):
    def __init__(self, time, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        columns = QHBoxLayout()
        root.addLayout(columns)
        self.hours = TimeWheel(24, time.hour(), '小时')
        self.minutes = TimeWheel(60, time.minute(), '分钟')
        self.ensurePolished()
        step = max(44, min(self.fontMetrics().height() * 2,
                           self.screen().availableGeometry().height() // 9))
        for wheel in (self.hours, self.minutes):
            column = QVBoxLayout()
            columns.addLayout(column)
            label = QLabel(wheel.accessibleName())
            label.setAlignment(Qt.AlignCenter)
            column.addWidget(label)
            wheel.setFixedSize(step * 3, step * 5)
            column.addWidget(wheel)
        actions = QHBoxLayout()
        root.addLayout(actions)
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        confirm = QPushButton('确定')
        confirm.setProperty('primary', True)
        confirm.setDefault(True)
        confirm.clicked.connect(self.accept)
        actions.addWidget(confirm)

    def time(self):
        return QTime(self.hours.value, self.minutes.value)


class ScheduleTimeEdit(QPushButton):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setAccessibleName(title)
        self.setMinimumHeight(42)
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)
        self.setTime(QTime(0, 0))
        self.clicked.connect(self.open_picker)

    def time(self):
        return self._time

    def setTime(self, time):
        self._time = QTime(time)
        self.setText(time.toString('HH:mm'))

    def open_picker(self):
        picker = TimePicker(self.time(), self.accessibleName(), self)
        if picker.exec() == QDialog.Accepted:
            self.setTime(picker.time())
        picker.deleteLater()
