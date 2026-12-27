from datetime import datetime
from types import SimpleNamespace

from pandas import DataFrame
from PySide6.QtCore import QDate, QTime, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from ui.component.date_picker import DateButton, DatePicker
from ui.component.dropable_table import QDateEditDelegate
from ui.window.message_manager import MessageManager
from ui.window.reminder_settings import ReminderEditor
from ui.window.settings_window import CountdownWidget
from ui.window.table_editor import TableEditor


def test_calendar_confirm_and_cancel(qtbot):
    field = DateButton(QDate(2027, 12, 31))
    qtbot.addWidget(field)

    def pick():
        picker = QApplication.activeModalWidget()
        picker.calendar.setSelectedDate(QDate(2028, 2, 29))
        picker.accept()

    QTimer.singleShot(0, pick)
    field.click()
    assert field.text() == '2028-02-29'

    def cancel():
        picker = QApplication.activeModalWidget()
        picker.calendar.setSelectedDate(QDate(2029, 1, 1))
        picker.reject()

    QTimer.singleShot(0, cancel)
    field.click()
    assert field.date() == QDate(2028, 2, 29)


def test_countdown_date_survives_move_and_reload(qtbot, monkeypatch):
    from ui.window import settings_window
    cfg = {'countdowns': []}
    monkeypatch.setattr(settings_window, 'load_user_settings', lambda: dict(cfg))
    monkeypatch.setattr(settings_window, 'save_user_settings', cfg.update)
    page = CountdownWidget()
    qtbot.addWidget(page)
    page._on_add()
    page._on_add()
    page.table.cellWidget(0, 1).setDate(QDate(2028, 2, 29))
    page.table.selectRow(0)
    page._move(1)
    assert page.table.cellWidget(1, 1).text() == '2028-02-29'
    page.table.cellWidget(1, 1).setDate(QDate(2028, 3, 1))
    page.save()
    page.reset()
    assert page.table.cellWidget(1, 1).text() == '2028-03-01'


def test_multiple_reminder_times(qtbot):
    editor = ReminderEditor()
    qtbot.addWidget(editor)
    editor.title_le.setText('交作业')
    editor.kind_cb.setCurrentIndex(2)

    def choose():
        picker = QApplication.activeModalWidget()
        picker.hours.set_value(12)
        picker.minutes.set_value(10)
        picker.accept()

    QTimer.singleShot(0, choose)
    editor.add_time_btn.click()
    assert editor._collect()['trigger']['times'] == ['07:30', '12:10']
    editor.remove_time_buttons[0].click()
    assert editor._collect()['trigger']['times'] == ['12:10']
    assert not editor.remove_time_buttons[0].isEnabled()


def test_future_duty_rename_preserves_cells(qtbot, monkeypatch):
    saved = []
    editor = TableEditor(DataFrame({'2027-01-01': ['张明'], '2027-01-02': ['王林']}),
                         title_filter=QDateEditDelegate, default_simple=False,
                         on_save=saved.append)
    qtbot.addWidget(editor)
    delegate = editor.Onduty_tableView.itemDelegateForRow(0)
    index = editor.model_Table.index(0, 0)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *a: None)
    monkeypatch.setattr(DatePicker, 'choose', lambda *a: QDate(2027, 1, 2))
    delegate.createEditor(editor, None, index)
    assert index.data() == '2027-01-01'
    monkeypatch.setattr(DatePicker, 'choose', lambda *a: QDate(2027, 1, 3))
    delegate.createEditor(editor, None, index)
    editor.save()
    assert saved[0].to_dict('list') == {'2027-01-03': ['张明'], '2027-01-02': ['王林']}


def test_message_date_and_time_are_independent(qtbot):
    editor = MessageManager()
    qtbot.addWidget(editor)
    editor._load_message(SimpleNamespace(id=1, title='通知', body='内容', author='',
                                         created_at=datetime(2027, 5, 2, 12, 45, 30)))
    editor.date_edit.setDate(QDate(2028, 1, 2))
    assert editor.time_edit.time() == QTime(12, 45, 30)
    editor.time_edit.setTime(QTime(18, 20))
    assert editor.date_edit.date() == QDate(2028, 1, 2)
