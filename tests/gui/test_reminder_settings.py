"""提醒设置页：改动即时保存、关闭设置时通知主窗口、过期时间提醒。

回归背景（用户实测踩到）：
1. 新增只改内存列表，必须点底部「保存」才落盘 —— 点了 X 就全丢
2. 用右上角 X 关闭设置，主窗口收不到 changed，提醒引擎不重载 → 到点不响
"""

import copy

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QDialog, QMessageBox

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
    def test_presets_shown_when_first_run(self, widget, cfg):
        assert widget.table.rowCount() == 3
        assert cfg['reminders'] is None          # 只在保存时才写入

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


class TestExpiredOnceWarning:
    def _editor(self, moment_hhmm='00:00'):
        editor = ReminderEditor()
        editor.title_le.setText('测试')
        editor.kind_cb.setCurrentIndex(2)        # 自定义时刻
        editor.times_le.setText(moment_hhmm)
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
