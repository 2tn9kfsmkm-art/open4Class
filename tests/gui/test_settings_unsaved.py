"""关闭设置时的「未保存改动」提示。

回归背景：以前关设置窗口什么都不问，名单/课表/作息这些页签改完没点保存
就直接丢；只有消息编辑器有自己的提示。
"""

import pytest
from PySide6.QtWidgets import QMessageBox

from ui.window.settings_window import ScheduleWidget, SettingsDialog

BTN = QMessageBox.StandardButton


def forget_edits(dlg):
    """把当前界面当成"已保存"。

    收尾顺序是 pytest-qt 先关窗口、fixture 后清理，残留脏状态会在关闭时
    弹出真模态框把测试卡死，所以用例自己收干净。
    """
    for name in dlg._tab_widgets():
        dlg._refresh_snapshot(name)


def test_footer_tracks_page_changes(dialog, qtbot):
    dialog.general_widget.short_le.setText('新班名')
    item = dialog._nav_items['通用']
    icons = [entry.icon() for entry in dialog._nav_items.values()]
    assert all(not icon.isNull() for icon in icons)
    original = item.icon().pixmap(dialog.navigation.iconSize()).toImage()
    qtbot.waitUntil(lambda: item.icon().pixmap(dialog.navigation.iconSize()).toImage() != original)
    assert '未保存' in dialog.status_l.text()
    dialog.navigation.setCurrentItem(dialog._nav_items['提醒'])
    assert dialog.save_btn.isHidden() and dialog.reset_btn.isHidden()
    assert dialog.status_l.text() == '自动保存'
    dialog.navigation.setCurrentItem(item)
    assert dialog.save_btn.isVisible()
    dialog.reset_btn.click()
    assert item.icon().pixmap(dialog.navigation.iconSize()).toImage() == original
    assert not dialog.status_l.text()


def test_replace_empty_schedule(dialog):
    editor = dialog.schedule_widget.editor
    editor.set_times({2: [('12:01', '12:02')]})
    editor.day_cb.setCurrentIndex(0)
    editor.set_times({}, replace=True)
    assert 2 not in editor.collect()


def test_empty_roster_navigation(dialog, monkeypatch):
    from pandas import DataFrame
    from ui.window import settings_window

    names = []
    store = settings_window.shared_store()
    monkeypatch.setattr(store, 'load_names', lambda: DataFrame({'name': names}))
    monkeypatch.setattr(settings_window, 'shared_store', lambda: store)
    page = dialog.onduty_widget
    dialog.navigation.setCurrentItem(dialog._nav_items['值日生生成'])
    page.name_le.clear()
    page.refresh_preview()
    assert page.roster_btn.isVisible()
    page.roster_btn.click()
    assert dialog._current_name == '名单'
    names.extend(list('甲乙丙丁戊己'))
    dialog.stu_widget.changed.emit()
    dialog.navigation.setCurrentItem(dialog._nav_items['值日生生成'])
    assert page.preview_tb.isVisible()
    assert '名单模式' in page.preview_tb.toPlainText()
    page.name_le.setText('missing-roster-for-test.csv')
    page.refresh_preview()
    assert '找不到名单文件' in page.preview_tb.toPlainText()


def seed_schedule(dlg):
    """给作息编辑器灌入五天完整数据，当作"已保存"的基线。

    只改内存里的编辑器状态，不调用 save()，所以不会污染持久数据；
    同时用例不依赖本机数据库里残留的作息数据。
    """
    editor = dlg.schedule_widget.editor
    times = {}
    for weekday in range(1, 6):
        hour = 6 + weekday
        times[weekday] = [(f'{hour:02d}:10', f'{hour:02d}:50')] * 6
    editor.set_times(times)
    editor.day_cb.setCurrentIndex(0)
    dlg._refresh_snapshot('作息')


@pytest.fixture
def dialog(qtbot):
    dlg = SettingsDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    yield dlg
    dlg._prompting = True
    dlg.close()


@pytest.fixture
def schedule_dialog(dialog):
    seed_schedule(dialog)
    yield dialog


@pytest.fixture
def pristine_schedule_dialog(qtbot, monkeypatch):
    """库里没有作息/课表时刚打开的样子：只有周一渲染了默认节次。"""
    monkeypatch.setattr(ScheduleWidget, '_load', lambda self: None)
    dlg = SettingsDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    yield dlg
    forget_edits(dlg)
    dlg._prompting = True
    dlg.close()


def test_navigation_tracks_programmatic_tab_changes(dialog):
    assert dialog.navigation.currentItem().text() == '通用'
    for row in range(dialog.navigation.count()):
        dialog.navigation.setCurrentRow(row)
        assert dialog.navigation.item(row).text() == dialog.tabs.tabText(dialog.tabs.currentIndex())
    dialog.tabs.setCurrentIndex(1)
    assert dialog.navigation.currentItem().text() == dialog.page_title.text() == '名单'


class TestDirtyDetection:
    def test_fresh_dialog_has_no_pending(self, dialog):
        assert dialog.dirty_tabs() == []

    def test_editing_general_marks_pending(self, dialog):
        dialog.general_widget.short_le.setText('临时改的名字')
        assert '通用' in dialog.dirty_tabs()
        forget_edits(dialog)

    def test_adding_student_marks_pending(self, dialog):
        dialog.stu_widget.listw.addItem('临时学生')
        assert '名单' in dialog.dirty_tabs()
        forget_edits(dialog)

    def test_reverting_text_clears_pending(self, dialog):
        original = dialog.general_widget.short_le.text()
        dialog.general_widget.short_le.setText('临时改的名字')
        assert '通用' in dialog.dirty_tabs()
        dialog.general_widget.short_le.setText(original)
        assert dialog.dirty_tabs() == []

    def test_refresh_snapshot_forgets_edits(self, dialog):
        """模拟点「重置」：界面被拉回库里状态，就不该再算未保存。"""
        dialog.general_widget.short_le.setText('临时改的名字')
        dialog._refresh_snapshot('通用')
        assert dialog.dirty_tabs() == []


class TestClosePrompt:
    def _dirty_general(self, dialog):
        dialog.general_widget.short_le.setText('临时改的名字')

    def test_cancel_keeps_dialog_open(self, dialog, monkeypatch):
        self._dirty_general(dialog)
        monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: BTN.Cancel)
        dialog.reject()
        assert dialog.isVisible()
        assert '通用' in dialog.dirty_tabs()
        forget_edits(dialog)

    def test_discard_closes_without_saving(self, dialog, monkeypatch):
        self._dirty_general(dialog)
        monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: BTN.Discard)
        calls = []
        monkeypatch.setattr(dialog.general_widget, 'save',
                            lambda: calls.append(1))
        dialog.reject()
        assert not dialog.isVisible()
        assert calls == []

    def test_save_then_close(self, dialog, monkeypatch):
        self._dirty_general(dialog)
        widget = dialog.general_widget
        original = widget.short_le.text()
        calls = []

        def fake_save():
            calls.append(1)
            widget.short_le.setText(original)        # "存好了"
            widget.changed.emit()

        monkeypatch.setattr(widget, 'save', fake_save)
        monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: BTN.Save)
        dialog.reject()
        assert calls == [1]
        assert not dialog.isVisible()
        assert dialog.dirty_tabs() == []

    def test_save_failure_keeps_dialog_and_focuses_tab(self, dialog, monkeypatch):
        self._dirty_general(dialog)
        widget = dialog.general_widget
        monkeypatch.setattr(widget, 'save', lambda: None)     # 保存失败（没清脏）
        monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: BTN.Save)
        dialog.reject()
        assert dialog.isVisible()
        assert dialog.tabs.currentIndex() == dialog._tab_index(widget)
        forget_edits(dialog)

    def test_clean_close_never_asks(self, dialog, monkeypatch):
        asked = []
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: asked.append(1) or BTN.Discard)
        dialog.reject()
        assert asked == []
        assert not dialog.isVisible()


class TestScheduleDirtyDetection:
    """回归：作息页切星期会重建单元格控件，旧快照把控件树当数据 → 只看也脏。"""

    def test_switching_weekdays_stays_clean(self, schedule_dialog, qtbot):
        """周一→周二→周三→周一，事件循环处理后仍然不脏。"""
        editor = schedule_dialog.schedule_widget.editor
        for index in (1, 2, 0):
            editor.day_cb.setCurrentIndex(index)
            qtbot.wait(10)                       # 让旧控件/弹层 view 处理掉
            assert '作息' not in schedule_dialog.dirty_tabs()

    def test_all_weekdays_switch_stays_clean(self, schedule_dialog, qtbot):
        editor = schedule_dialog.schedule_widget.editor
        for index in (1, 2, 3, 4, 0):
            editor.day_cb.setCurrentIndex(index)
            qtbot.wait(10)
            assert '作息' not in schedule_dialog.dirty_tabs()

    def test_opening_schedule_tab_stays_clean(self, pristine_schedule_dialog, qtbot):
        dialog = pristine_schedule_dialog
        dialog.tabs.setCurrentIndex(dialog._tab_index(dialog.schedule_widget))
        qtbot.wait(10)
        assert dialog.dirty_tabs() == []

    def test_never_opened_weekday_stays_clean(self, pristine_schedule_dialog, qtbot):
        """库里没有作息时，点开没看过的星期会补默认节次，但不该算改动。"""
        editor = pristine_schedule_dialog.schedule_widget.editor
        for index in (1, 2, 3, 4, 0):
            editor.day_cb.setCurrentIndex(index)
            qtbot.wait(10)
            assert '作息' not in pristine_schedule_dialog.dirty_tabs()

    def test_editing_a_time_marks_pending_across_weekdays(
            self, schedule_dialog, qtbot):
        dialog = schedule_dialog
        editor = dialog.schedule_widget.editor
        editor.day_cb.setCurrentIndex(1)         # 周二
        qtbot.wait(10)
        assert '作息' not in dialog.dirty_tabs()  # 只是切到周二

        field = editor.table.cellWidget(0, 0)
        original = field.time()
        field.setTime(original.addSecs(60))
        assert '作息' in dialog.dirty_tabs()

        editor.day_cb.setCurrentIndex(0)         # 切回周一：改动仍在
        qtbot.wait(10)
        assert '作息' in dialog.dirty_tabs()
        forget_edits(dialog)

    def test_restoring_original_time_clears_pending(
            self, schedule_dialog, qtbot):
        dialog = schedule_dialog
        editor = dialog.schedule_widget.editor
        editor.day_cb.setCurrentIndex(1)         # 周二
        qtbot.wait(10)
        field = editor.table.cellWidget(0, 0)
        original = field.time()
        field.setTime(original.addSecs(60))
        assert '作息' in dialog.dirty_tabs()

        editor.day_cb.setCurrentIndex(0)         # 切走再切回来恢复原值
        qtbot.wait(10)
        editor.day_cb.setCurrentIndex(1)
        qtbot.wait(10)
        editor.table.cellWidget(0, 0).setTime(original)
        assert dialog.dirty_tabs() == []
        forget_edits(dialog)

    def test_add_delete_and_copy_sections_mark_pending(
            self, schedule_dialog, qtbot):
        dialog = schedule_dialog
        editor = dialog.schedule_widget.editor

        editor.add_btn.click()                   # 加一节
        assert '作息' in dialog.dirty_tabs()
        forget_edits(dialog)

        editor.del_btn.click()                   # 删末节
        assert '作息' in dialog.dirty_tabs()
        forget_edits(dialog)

        editor.copy_btn.click()                  # 复制到其余四天
        assert '作息' in dialog.dirty_tabs()
        forget_edits(dialog)


class TestScheduleClosePrompt:
    def test_just_switching_days_never_asks(self, schedule_dialog, qtbot,
                                            monkeypatch):
        editor = schedule_dialog.schedule_widget.editor
        for index in (1, 2, 3, 4, 0):
            editor.day_cb.setCurrentIndex(index)
            qtbot.wait(10)
        asked = []
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: asked.append(1) or BTN.Discard)
        schedule_dialog.reject()
        assert asked == []
        assert not schedule_dialog.isVisible()

    def test_empty_store_switch_then_close_never_asks(
            self, pristine_schedule_dialog, qtbot, monkeypatch):
        dialog = pristine_schedule_dialog
        editor = dialog.schedule_widget.editor
        for index in (1, 2, 3, 4, 0):
            editor.day_cb.setCurrentIndex(index)
            qtbot.wait(10)
        asked = []
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *a, **k: asked.append(1) or BTN.Discard)
        dialog.reject()
        assert asked == []
        assert not dialog.isVisible()
