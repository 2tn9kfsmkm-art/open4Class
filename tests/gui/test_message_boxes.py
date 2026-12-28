import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from ui.component.message_boxes import MessageBoxStyle


@pytest.fixture
def style(qapp):
    helper = MessageBoxStyle()
    qapp.installEventFilter(helper)
    yield
    qapp.removeEventFilter(helper)


@pytest.mark.parametrize('key', [Qt.Key_Return, Qt.Key_Escape])
def test_delete_requires_explicit_confirmation(style, qtbot, key):
    box = QMessageBox(QMessageBox.Question, '删除消息', '确定删除这条消息吗？',
                      QMessageBox.Yes | QMessageBox.No)
    qtbot.addWidget(box)
    box.show()
    assert box.button(QMessageBox.Yes).text() == '删除'
    assert box.defaultButton().text() == '取消'
    qtbot.keyClick(box, key)
    assert box.result() == QMessageBox.No


@pytest.mark.parametrize('action', [QMessageBox.Save, QMessageBox.Discard, QMessageBox.Cancel])
def test_unsaved_choices_keep_standard_result(style, qtbot, action):
    box = QMessageBox(QMessageBox.Question, '还有改动没保存', '要保存后关闭吗？',
                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
    qtbot.addWidget(box)
    box.setDefaultButton(QMessageBox.Save)
    box.show()
    box.button(action).click()
    assert box.result() == action
