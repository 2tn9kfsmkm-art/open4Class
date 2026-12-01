"""非模态对话框的「防多开 + 关闭即销毁」。

背景：为了修「最小化后模态对话框把悬浮层挡得点不动」，编辑窗口都从
``exec()`` 改成了 ``show()``。模态时 ``exec()`` 会阻塞，天然只能开一个；
改成非模态以后连点两次就会开出两个编辑器 —— 它们改的是同一个 model，
后关掉的那个会把先改的内容覆盖回去。

用法（见 ``Main.openWn_random`` 等）::

    if self.reuse_dialog('wn_random'):
        return
    dlg = self.track_dialog('wn_random', wn_random(data=names))
    dlg.show()

``track_dialog`` 同时保留了原来的内存修复：关闭后清引用并 ``deleteLater``，
否则每开一次就多留一份控件（设置窗口 8 个 Tab 那次踩过）。
"""

from PySide6.QtCore import Qt


class SingleDialogMixin:
    """按属性名保存「至多一个」对话框实例。"""

    def reuse_dialog(self, attr: str) -> bool:
        """该属性的对话框还开着 → 抬到前面并返回 True；否则返回 False。

        属性不存在、窗口已关闭、或底层 C++ 对象已被销毁时都返回 False
        （调用方据此新建一个）。
        """
        dlg = getattr(self, attr, None)
        if dlg is None:
            return False
        try:
            if not dlg.isVisible():
                return False
            if dlg.isMinimized():
                dlg.setWindowState(
                    dlg.windowState() & ~Qt.WindowState.WindowMinimized)
            dlg.raise_()
            dlg.activateWindow()
            return True
        except RuntimeError:
            # 对象已 deleteLater 销毁：把悬空引用清掉，当作没开过
            setattr(self, attr, None)
            return False

    def track_dialog(self, attr: str, dialog):
        """记下引用、设为非模态、关闭时清引用并销毁。返回该对话框。"""
        setattr(self, attr, dialog)
        dialog.setModal(False)
        dialog.finished.connect(
            lambda _=0, d=dialog, a=attr: self.drop_dialog(a, d))
        return dialog

    def drop_dialog(self, attr: str, dialog):
        """关闭回调：先清引用（避免复用悬空对象），再销毁。"""
        if getattr(self, attr, None) is dialog:
            setattr(self, attr, None)
        dialog.deleteLater()
