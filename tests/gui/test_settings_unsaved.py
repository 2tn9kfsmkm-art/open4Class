"""关闭设置时的「未保存改动」提示。

回归背景：以前关设置窗口什么都不问，名单/课表/作息这些页签改完没点保存
就直接丢；只有消息编辑器有自己的提示。
"""

import pytest
from PySide6.QtWidgets import QMessageBox

from ui.window.settings_window import SettingsDialog

BTN = QMessageBox.StandardButton


def forget_edits(dlg):
    """把当前界面当成"已保存"。

    收尾顺序是 pytest-qt 先关窗口、fixture 后清理，残留脏状态会在关闭时
    弹出真模态框把测试卡死，所以用例自己收干净。
    """
    for name in dlg._tab_widgets():
        dlg._refresh_snapshot(name)


@pytest.fixture
def dialog(qtbot):
    dlg = SettingsDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    yield dlg
    dlg._prompting = True
    dlg.close()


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
