"""检查实际拖动、单点选取以及确定和取消的写回边界。"""

from PySide6.QtCore import QPoint, Qt, QTime, QTimer
from PySide6.QtWidgets import QApplication

from ui.component.schedule_editor import ScheduleEditor
from ui.component.temp_schedule_editor import TempScheduleEditor
from ui.component.time_picker import TimePicker


def test_drag_minutes_and_tap_hour(qtbot):
    picker = TimePicker(QTime(7, 40), '开始时间')
    qtbot.addWidget(picker)
    picker.show()
    wheel = picker.minutes
    center = wheel.rect().center()
    end = center - QPoint(0, wheel.height() // 5)
    qtbot.mousePress(wheel, Qt.LeftButton, pos=center)
    qtbot.mouseMove(wheel, pos=end)
    qtbot.mouseRelease(wheel, Qt.LeftButton, pos=end)
    assert picker.time() == QTime(7, 41)
    qtbot.mouseClick(picker.hours, Qt.LeftButton, pos=end)
    assert picker.time() == QTime(6, 41)
    wheel.set_value(59)
    qtbot.keyClick(wheel, Qt.Key_Down)
    assert picker.time() == QTime(6, 59)


def test_confirm_and_cancel_change_only_clicked_field(qtbot):
    temporary = TempScheduleEditor(rows=2)
    weekly = ScheduleEditor(rows=2)
    qtbot.addWidget(temporary)
    qtbot.addWidget(weekly)
    for start, end in (temporary.time_edits(0),
                       (weekly.table.cellWidget(0, 0), weekly.table.cellWidget(0, 1))):
        before = end.time()
        start.setTime(QTime(7, 40))

        def choose():
            dialog = QApplication.activeModalWidget()
            dialog.minutes.set_value(43)
            dialog.accept()

        QTimer.singleShot(0, choose)
        start.click()
        assert start.text() == '07:43'
        assert end.time() == before

        def cancel():
            dialog = QApplication.activeModalWidget()
            dialog.hours.set_value(23)
            dialog.reject()

        QTimer.singleShot(0, cancel)
        end.click()
        assert end.time() == before
    assert temporary.collect()[0][0] == '07:43'
    assert weekly.collect()[1][0] == ('07:43', '08:20')
