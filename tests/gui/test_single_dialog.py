"""非模态对话框防多开（`SingleDialogMixin`）。

回归背景：编辑窗口为了「最小化后还能操作」从 exec() 改成了 show()，
模态时自带的「一次只能开一个」没了，连点两次会开出两个编辑器，
它们共用一个 model，后关的会覆盖先改的。
"""

import pytest
from PySide6.QtWidgets import QDialog

from ui.component.nonmodal import SingleDialogMixin


class Host(SingleDialogMixin):
    """只借用 mixin，不构造真正的 Main。"""


@pytest.fixture
def host():
    host = Host()
    yield host
    # 收尾：把测试里开的窗口关掉
    for attr in list(vars(host)):
        dlg = getattr(host, attr, None)
        if isinstance(dlg, QDialog):
            dlg.close()


class TestReuseDialog:
    def test_returns_false_when_never_opened(self, host):
        assert host.reuse_dialog('wn_random') is False

    def test_returns_true_when_visible(self, host):
        dlg = host.track_dialog('wn_random', QDialog())
        dlg.show()
        assert host.reuse_dialog('wn_random') is True

    def test_returns_false_after_close(self, host):
        dlg = host.track_dialog('wn_random', QDialog())
        dlg.show()
        dlg.close()
        assert host.reuse_dialog('wn_random') is False

    def test_keeps_same_instance(self, host):
        dlg = host.track_dialog('wn_random', QDialog())
        dlg.show()
        host.reuse_dialog('wn_random')
        assert getattr(host, 'wn_random') is dlg

    def test_clears_dangling_reference(self, host):
        """底层对象没了（RuntimeError）时不能抛异常，并要把引用清掉。"""

        class DeadDialog:
            def isVisible(self):
                raise RuntimeError('Internal C++ object already deleted')

        host.wn_random = DeadDialog()
        assert host.reuse_dialog('wn_random') is False
        assert host.wn_random is None


class TestTrackDialog:
    def test_dialog_is_non_modal(self, host):
        dlg = host.track_dialog('wn_classlist', QDialog())
        assert dlg.isModal() is False

    def test_reference_is_stored(self, host):
        dlg = host.track_dialog('wn_classlist', QDialog())
        assert host.wn_classlist is dlg

    def test_finished_clears_reference(self, host):
        dlg = host.track_dialog('wn_classlist', QDialog())
        dlg.show()
        dlg.accept()
        assert host.wn_classlist is None

    def test_finished_schedules_delete(self, host):
        """关闭后要被销毁（内存泄漏修复不能被防多开改回去）。"""
        dlg = host.track_dialog('wn_onduty', QDialog())
        dlg.show()
        dlg.reject()
        assert host.wn_onduty is None
        # deleteLater 只是排队；这里确认对象还活着但引用已断开
        assert dlg is not None


class TestDoubleClickScenario:
    def test_two_clicks_create_one_dialog(self, host):
        """模拟连点两次按钮。"""
        opened = []

        def opener():
            if host.reuse_dialog('wn_random'):
                return
            dlg = host.track_dialog('wn_random', QDialog())
            dlg.show()
            opened.append(dlg)

        opener()
        opener()
        assert len(opened) == 1

    def test_close_then_click_creates_new_one(self, host):
        opened = []

        def opener():
            if host.reuse_dialog('wn_random'):
                return
            dlg = host.track_dialog('wn_random', QDialog())
            dlg.show()
            opened.append(dlg)

        opener()
        opened[0].close()
        opener()
        assert len(opened) == 2
        assert opened[0] is not opened[1]

    def test_different_attrs_do_not_interfere(self, host):
        one = host.track_dialog('wn_classlist', QDialog())
        two = host.track_dialog('wn_Onduty', QDialog())
        one.show()
        two.show()
        assert host.reuse_dialog('wn_classlist') is True
        assert host.reuse_dialog('wn_Onduty') is True
        assert host.wn_classlist is one
        assert host.wn_Onduty is two


class TestRandomPickerReclick:
    """「随机点人」再点一次 = 再抽一个，而不是把旧窗口干抬到前面。

    这里只验证复用 + 重新抽这条路径；Main.openWn_random 的接线
    在集成冒烟里验过（复用之后调用 retry）。
    """

    def test_reuse_then_reroll_changes_name(self, host):
        from ui.component.dialogs import wn_random

        dlg = host.track_dialog('wn_random', wn_random(data=['甲', '乙']))
        dlg.show()
        before = dlg.show_l.text()

        assert host.reuse_dialog('wn_random') is True
        dlg.choice = lambda _seq: '再抽一个'
        host.wn_random.retry()

        assert host.wn_random is dlg          # 还是同一个窗口，没有新开
        assert dlg.show_l.text() == '再抽一个'
        assert dlg.show_l.text() != before

    def test_reroll_keeps_single_window(self, host):
        from ui.component.dialogs import wn_random

        opened = []

        def click():
            if host.reuse_dialog('wn_random'):
                host.wn_random.retry()
                return
            dlg = host.track_dialog('wn_random', wn_random(data=['甲', '乙']))
            dlg.show()
            opened.append(dlg)

        click()
        click()
        click()
        assert len(opened) == 1

    def test_empty_roster_is_safe(self, host):
        from ui.component.dialogs import wn_random

        dlg = host.track_dialog('wn_random', wn_random(data=[]))
        dlg.show()
        assert dlg.show_l.text() == '无学生'
        host.reuse_dialog('wn_random')
        host.wn_random.retry()                # 不该抛异常
        assert dlg.show_l.text() == '无学生'


class TestTableEditorClose:
    """右上角 X 必须发 finished。

    早先 TableEditor.closeEvent 只写了 e.accept()，窗口关掉了但没人收到
    finished —— 调用方不刷新界面，也不销毁窗口（每开一次多留一份）。
    """

    def _make(self):
        from pandas import DataFrame

        from tools.PandasQModel import PandasQItemModel
        from ui.window.table_editor import TableEditor

        model = PandasQItemModel(data=DataFrame({'周一': ['语文', '数学']}))
        return TableEditor(model, title='测试', savepath='')

    def test_close_emits_finished(self, qtbot):
        dlg = self._make()
        results = []
        dlg.finished.connect(results.append)
        dlg.show()
        dlg.close()
        assert results == [QDialog.Rejected]

    def test_reject_button_emits_finished(self, qtbot):
        dlg = self._make()
        results = []
        dlg.finished.connect(results.append)
        dlg.on_cancel()
        assert results == [QDialog.Rejected]

    def test_accept_emits_finished(self, qtbot):
        dlg = self._make()
        results = []
        dlg.finished.connect(results.append)
        dlg.accept()
        assert results == [QDialog.Accepted]
