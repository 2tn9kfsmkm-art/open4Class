"""设置保存提示的定时器回归：窗口关闭后不能再访问已删除的 QLabel。"""

from ui.window.settings_window import SettingsDialog


def test_saved_hint_timer_is_owned_by_dialog(qtbot):
    dlg = SettingsDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    dlg._saved_timer.setInterval(30)      # 缩短等待，只为验证生命周期
    dlg.show_saved('已保存')
    assert dlg.saved_l.text()
    assert dlg._saved_timer.parent() is dlg

    dlg._prompting = True
    dlg.close()
    dlg.deleteLater()
    qtbot.wait(80)                         # 老实现会在这里抛 RuntimeError
