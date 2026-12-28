from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QPushButton

from ui.component.number_input import NumberInput, NumberPad


def test_steps_and_hold(qtbot):
    control = NumberInput('生成周数', 1, 100, ' 周')
    qtbot.addWidget(control)
    control.show()
    assert not control.minus.isEnabled()
    qtbot.mousePress(control.plus, Qt.LeftButton)
    qtbot.waitUntil(lambda: control.value() >= 3, timeout=2000)
    qtbot.mouseRelease(control.plus, Qt.LeftButton)
    control.setValue(100)
    assert control.text() == '100 周'
    assert not control.plus.isEnabled()


def test_keyboard_and_cancel(qtbot):
    control = NumberInput('显示时长', 3, 120, ' 秒')
    qtbot.addWidget(control)
    control.setValue(8)
    pad = NumberPad(control)
    pad.show()
    qtbot.keyClicks(pad.entry, '2')
    assert not pad.confirm.isEnabled()
    qtbot.keyClicks(pad.entry, '0')
    assert pad.confirm.isEnabled()
    pad.reject()
    assert control.value() == 8

    def enter_value():
        dialog = QApplication.activeModalWidget()
        keys = {btn.text(): btn for btn in dialog.findChildren(QPushButton)}
        keys['1'].click()
        keys['5'].click()
        dialog.confirm.click()

    QTimer.singleShot(0, enter_value)
    control.field.click()
    assert control.text() == '15 秒'
