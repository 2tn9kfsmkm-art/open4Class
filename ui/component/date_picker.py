"""日期选择只在确认时写回，统一使用 ISO 日期。"""

from PySide6.QtCore import QDate, QLocale, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from ui import tokens
from PySide6.QtWidgets import (
    QCalendarWidget, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


class _Calendar(QCalendarWidget):
    def paintCell(self, painter, rect, date):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if date == self.selectedDate():
            color = tokens.COLORS['primary']
            painter.setBrush(QColor(color))
            painter.setPen(QColor(tokens.accent_text()))
            painter.drawRoundedRect(rect.adjusted(3, 2, -3, -2), 8, 8)
            painter.setPen(QColor(tokens.contrast_ink(color)))
        elif date.month() != self.monthShown():
            painter.setPen(QColor('#A2AAB5'))
        else:
            painter.setPen(QColor('#263349'))
        painter.drawText(rect, Qt.AlignCenter, str(date.day()))
        painter.restore()


class DatePicker(QDialog):
    def __init__(self, date, parent=None):
        super().__init__(parent)
        self.setWindowTitle('选择日期')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        nav = QHBoxLayout()
        layout.addLayout(nav)
        cal = self.calendar = _Calendar()
        cal.setLocale(QLocale('zh_CN'))
        cal.setFirstDayOfWeek(Qt.Monday)
        cal.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        cal.setNavigationBarVisible(False)
        cal.setDateEditEnabled(False)
        cal.setSelectedDate(date if date.isValid() else QDate.currentDate())
        cal.ensurePolished()
        cell = max(44, cal.fontMetrics().height() + 12)
        cal.setMinimumSize(cell * 8, cell * 7 + 4)
        heading = QLabel()
        heading.setObjectName('auxHeading')
        heading.setAlignment(Qt.AlignCenter)
        heading.ensurePolished()
        heading.setMinimumWidth(heading.fontMetrics().horizontalAdvance('8888年12月') + 16)

        def update_heading(year, month):
            heading.setText(f'{year}年{month}月')

        cal.currentPageChanged.connect(update_heading)
        update_heading(cal.yearShown(), cal.monthShown())
        for text, action in [('上年', cal.showPreviousYear), ('上月', cal.showPreviousMonth),
                             ('下月', cal.showNextMonth), ('下年', cal.showNextYear)]:
            if text == '下月':
                nav.addWidget(heading, 1)
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            nav.addWidget(button)
        layout.addWidget(cal)
        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        today = QPushButton('今天')
        today.clicked.connect(self._today)
        bottom.addWidget(today)
        self.selection = QLabel()
        bottom.addWidget(self.selection, 1, Qt.AlignCenter)
        cal.selectionChanged.connect(self._refresh_selection)
        self._refresh_selection()
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        confirm = QPushButton('确定')
        confirm.setProperty('primary', True)
        confirm.setDefault(True)
        confirm.clicked.connect(self.accept)
        bottom.addWidget(confirm)
        cal.activated.connect(self.accept)

    def _today(self):
        self.calendar.setSelectedDate(QDate.currentDate())
        self.calendar.showSelectedDate()

    def _refresh_selection(self):
        self.selection.setText(self.calendar.selectedDate().toString(Qt.ISODate))

    @classmethod
    def choose(cls, date, parent):
        picker = cls(date, parent)
        result = picker.calendar.selectedDate() if picker.exec() == QDialog.Accepted else None
        picker.deleteLater()
        return result


class DateButton(QPushButton):
    dateChanged = Signal(QDate)

    def __init__(self, date, parent=None):
        super().__init__(parent)
        self.setAutoDefault(False)
        self.setMinimumHeight(42)
        self.setCursor(Qt.PointingHandCursor)
        self._date = QDate()
        self.setDate(date)
        self.clicked.connect(self.open_picker)

    def date(self):
        return QDate(self._date)

    def setDate(self, date):
        if date.isValid() and date != self._date:
            self._date = QDate(date)
            self.setText(date.toString(Qt.ISODate))
            self.dateChanged.emit(self.date())

    def open_picker(self):
        date = DatePicker.choose(self.date(), self)
        if date is not None:
            self.setDate(date)
