"""设置和向导共用的整数步进器与触屏键盘。"""

from PySide6.QtCore import QRegularExpression, Qt, Signal
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QWidget,
)


class NumberPad(QDialog):
    def __init__(self, field):
        super().__init__(field)
        self.setWindowTitle(field.accessibleName())
        grid = QGridLayout(self)
        grid.setSpacing(10)
        grid.addWidget(QLabel(f'{field.accessibleName()}（{field.minimum}–{field.maximum}{field.suffix}）'), 0, 0, 1, 3)
        self.entry = QLineEdit(str(field.value()))
        self.entry.setAlignment(Qt.AlignCenter)
        self.entry.setValidator(QRegularExpressionValidator(QRegularExpression('[0-9]*'), self.entry))
        self.entry.setAttribute(Qt.WA_InputMethodEnabled, False)
        grid.addWidget(self.entry, 1, 0, 1, 3)
        self.entry.selectAll()
        for i, key in enumerate('123456789' + 'C0←'):
            button = QPushButton({'C': '清空', '←': '退格'}.get(key, key))
            button.setMinimumSize(84, 52)
            button.setFocusPolicy(Qt.NoFocus)
            button.setAutoDefault(False)
            if key == 'C':
                button.clicked.connect(self.entry.clear)
            elif key == '←':
                button.clicked.connect(self.entry.backspace)
            else:
                button.clicked.connect(lambda checked=False, digit=key: self.entry.insert(digit))
            grid.addWidget(button, 2 + i // 3, i % 3)
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        grid.addWidget(cancel, 6, 0)
        self.confirm = QPushButton('确定')
        self.confirm.setProperty('primary', True)
        self.confirm.setDefault(True)
        self.confirm.clicked.connect(self.accept)
        grid.addWidget(self.confirm, 6, 1, 1, 2)

        def validate(text):
            valid = bool(text) and len(text) <= len(str(field.maximum))
            self.confirm.setEnabled(valid and field.minimum <= int(text) <= field.maximum)

        self.entry.textChanged.connect(validate)


class NumberInput(QWidget):
    valueChanged = Signal(int)

    def __init__(self, title, minimum, maximum, suffix=''):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.minimum = minimum
        self.maximum = maximum
        self.suffix = suffix
        self.setAccessibleName(title)
        self.field = QPushButton()
        self.field.setAutoDefault(False)
        self.field.setMinimumSize(100, 46)
        self.field.setCursor(Qt.PointingHandCursor)
        self.field.clicked.connect(self.open_pad)
        self.setFocusProxy(self.field)
        self.minus = self._button('−', '减少' + title, lambda: self.setValue(self.value() - 1))
        self.plus = self._button('+', '增加' + title, lambda: self.setValue(self.value() + 1))
        row.addWidget(self.minus)
        row.addWidget(self.field)
        row.addWidget(self.plus)
        self._value = None
        self.setValue(minimum)

    def _button(self, text, name, action):
        button = QPushButton(text)
        button.setAccessibleName(name)
        button.setAutoDefault(False)
        button.setMinimumSize(50, 46)
        button.setAutoRepeat(True)
        button.setAutoRepeatDelay(450)
        button.setAutoRepeatInterval(100)
        button.clicked.connect(action)
        return button

    def value(self):
        return self._value

    def text(self):
        return self.field.text()

    def setValue(self, value):
        value = max(self.minimum, min(value, self.maximum))
        if value == self._value:
            return
        self._value = value
        self.field.setText(f'{value}{self.suffix}')
        self.minus.setEnabled(value > self.minimum)
        self.plus.setEnabled(value < self.maximum)
        self.valueChanged.emit(value)

    def open_pad(self):
        pad = NumberPad(self)
        if pad.exec() == QDialog.Accepted:
            self.setValue(int(pad.entry.text()))
        pad.deleteLater()
