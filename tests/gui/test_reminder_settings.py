"""提醒设置页：改动即时保存、关闭设置时通知主窗口、过期时间提醒。

回归背景（用户实测踩到）：
1. 新增只改内存列表，必须点底部「保存」才落盘 —— 点了 X 就全丢
2. 用右上角 X 关闭设置，主窗口收不到 changed，提醒引擎不重载 → 到点不响
"""

import copy

import pytest
from ui.component.number_input import NumberInput
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QMessageBox,
)

from core import reminder as R
from ui.window import reminder_settings as mod
from ui.window.reminder_settings import ReminderEditor, ReminderSettingsWidget


@pytest.fixture
def cfg(monkeypatch):
    """内存版 settings，避免动真实班级配置。"""
    data = {'reminders': None, 'reminder_sound': False, 'reminders_paused': False}
    monkeypatch.setattr(mod, 'load_user_settings',
                        lambda: copy.deepcopy(data))
    monkeypatch.setattr(mod, 'save_user_settings',
                        lambda payload: data.update(copy.deepcopy(payload)))
    return data


@pytest.fixture
def widget(qtbot, cfg):
    w = ReminderSettingsWidget()
    qtbot.addWidget(w)
    return w


class TestAutoSave:
    def test_global_switches_autosave(self, widget, cfg):
        widget.sound_cb.click()
        assert cfg['reminder_sound'] is True
        widget.paused_cb.click()
        assert cfg['reminders_paused'] is True

    def test_presets_shown_when_first_run(self, widget, cfg):
        assert widget.table.rowCount() == 3
        assert cfg['reminders'] is None          # 只在保存时才写入

    def test_click_switch_saves_immediately(self, widget, cfg, qtbot):
        widget.show()
        table = widget.table
        qtbot.mouseClick(table.viewport(), Qt.LeftButton,
                         pos=table.visualItemRect(table.item(0, 3)).center())
        assert cfg['reminders'][0]['enabled'] is True

    def test_toggle_enabled_saves_immediately(self, widget, cfg):
        widget.table.item(0, 3).setCheckState(Qt.CheckState.Checked)
        assert cfg['reminders'] is not None
        assert cfg['reminders'][0]['enabled'] is True

    def test_delete_saves_immediately(self, widget, cfg, monkeypatch):
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        widget.table.selectRow(0)
        widget._on_delete()
        assert len(cfg['reminders']) == 2

    def test_add_saves_immediately(self, widget, cfg, monkeypatch):
        reminder = R.new_reminder(title='喝水')
        monkeypatch.setattr(ReminderEditor, 'exec',
                            lambda self: QDialog.DialogCode.Accepted)
        monkeypatch.setattr(ReminderEditor, 'result_reminder',
                            lambda self: reminder)
        widget._on_add()
        titles = [item['title'] for item in cfg['reminders']]
        assert '喝水' in titles

    def test_move_saves_order(self, widget, cfg):
        widget.table.selectRow(0)
        widget._move(1)                          # 只有 3 条模板，会触发保存
        saved = [item['title'] for item in cfg['reminders']]
        assert len(saved) == 3


class TestBeforeAfterEditing:
    """回归：课前/课后曾经是两个页面，用户改可见页面、保存读隐藏页面。"""

    def _editor(self, kind_index=0):
        editor = ReminderEditor()
        editor.title_le.setText('测试提醒')
        editor.kind_cb.setCurrentIndex(kind_index)
        return editor

    @staticmethod
    def _period_controls(editor):
        page = editor.params.currentWidget()
        spin = page.findChildren(NumberInput)[0]
        boxes = {cb.text(): cb for cb in page.findChildren(QCheckBox)}
        return page, spin, boxes

    def test_before_offset_saved_from_visible_page(self):
        editor = self._editor(0)
        # 故意不用 self.offset_sb，模拟用户点可见页面上的控件
        _, spin, _ = self._period_controls(editor)
        spin.setValue(7)
        trigger = editor._collect()['trigger']
        assert trigger['kind'] == R.KIND_BEFORE
        assert trigger['offset_minutes'] == 7

    def test_after_offset_still_works(self):
        editor = self._editor(1)
        _, spin, _ = self._period_controls(editor)
        spin.setValue(5)
        trigger = editor._collect()['trigger']
        assert trigger['kind'] == R.KIND_AFTER
        assert trigger['offset_minutes'] == 5

    def test_before_periods_saved_from_visible_page(self):
        editor = self._editor(0)
        _, _, boxes = self._period_controls(editor)
        boxes['全部节次'].setChecked(False)
        for text, box in boxes.items():
            if text != '全部节次':
                box.setChecked(False)
        boxes['第 2 节'].setChecked(True)
        boxes['第 4 节'].setChecked(True)
        trigger = editor._collect()['trigger']
        assert trigger['periods'] == [2, 4]

    def test_existing_before_reminder_roundtrip(self):
        reminder = R.normalize_reminder({
            'title': '课前提醒',
            'trigger': {'kind': R.KIND_BEFORE, 'offset_minutes': 6,
                        'periods': [2, 4]},
        })
        editor = ReminderEditor(reminder)
        _, spin, boxes = self._period_controls(editor)
        assert spin.value() == 6
        assert boxes['第 2 节'].isChecked()
        assert boxes['第 4 节'].isChecked()
        trigger = editor._collect()['trigger']
        assert trigger['offset_minutes'] == 6
        assert trigger['periods'] == [2, 4]

    def test_clock_page_is_still_separate(self):
        editor = self._editor(2)
        assert editor.params.currentWidget() is editor.clock_page
        assert editor.time_fields[0].text() == '07:30'
        trigger = editor._collect()['trigger']
        assert trigger['kind'] == R.KIND_CLOCK
        assert trigger['times'] == ['07:30']

    def test_settings_widget_persists_before_offset(self, widget, cfg):
        editor = self._editor(0)
        _, spin, _ = self._period_controls(editor)
        spin.setValue(9)
        widget._items.append(editor._collect())
        widget._autosave()
        saved = cfg['reminders'][-1]['trigger']
        assert saved['kind'] == R.KIND_BEFORE
        assert saved['offset_minutes'] == 9


class TestExpiredOnceWarning:
    def _editor(self, moment_hhmm='00:00'):
        editor = ReminderEditor()
        editor.title_le.setText('测试')
        editor.kind_cb.setCurrentIndex(2)        # 自定义时刻
        from PySide6.QtCore import QTime
        editor.time_fields[0].setTime(QTime.fromString(moment_hhmm, 'HH:mm'))
        editor.repeat_cb.setCurrentIndex(3)      # 只这一次
        editor.once_de.setDate(QDate(2020, 1, 1))
        return editor

    def test_past_time_returns_none_when_user_wants_to_edit(self, monkeypatch):
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        assert self._editor()._collect() is None

    def test_past_time_still_saves_when_user_insists(self, monkeypatch):
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: QMessageBox.StandardButton.No)
        result = self._editor()._collect()
        assert result is not None
        assert result['trigger']['repeat']['type'] == R.REPEAT_ONCE

    def test_future_time_does_not_warn(self, monkeypatch):
        called = []
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: called.append(1) or
                            QMessageBox.StandardButton.No)
        editor = self._editor('23:59')
        editor.once_de.setDate(QDate.currentDate())
        assert editor._collect() is not None
        assert called == []
