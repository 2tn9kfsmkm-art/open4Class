"""关闭设置窗口的每条路径都要通知主窗口。

回归背景：只有「关闭」按钮走 accept() 才 emit changed；用右上角 X 关闭时
changed 不发，主窗口里的提醒引擎就不会重载 —— 用户看到的现象是
"改完提醒不响"。
"""

import pytest

from ui.window.settings_window import SettingsDialog


@pytest.fixture
def dialog(qtbot):
    dlg = SettingsDialog()
    qtbot.addWidget(dlg)
    yield dlg
    dlg.close()


class TestChangedOnClose:
    def _capture(self, dlg):
        seen = []
        dlg.changed.connect(lambda keys: seen.append(set(keys)))
        return seen

    def test_accept_emits_dirty_keys(self, dialog):
        seen = self._capture(dialog)
        dialog._dirty.add('reminders')
        dialog.accept()
        assert seen == [{'reminders'}]

    def test_reject_emits_dirty_keys(self, dialog):
        """右上角 X / Esc 走 reject —— 以前这里什么都不发。"""
        seen = self._capture(dialog)
        dialog._dirty.add('reminders')
        dialog.reject()
        assert seen == [{'reminders'}]

    def test_close_event_also_emits(self, dialog):
        seen = self._capture(dialog)
        dialog._dirty.add('onduty')
        dialog.show()                     # QDialog 只在可见时才把关闭转成 reject
        dialog.close()
        assert seen == [{'onduty'}]

    def test_clean_close_emits_nothing(self, dialog):
        seen = self._capture(dialog)
        dialog.reject()
        assert seen == []

    def test_dirty_cleared_after_emit(self, dialog):
        dialog._dirty.add('reminders')
        dialog.reject()
        assert dialog._dirty == set()
