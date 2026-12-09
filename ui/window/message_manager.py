"""v2 消息管理：多条消息的标题 / 内容 / 发布者 / 时间。"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (
    QDateTimeEdit, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTextEdit,
    QVBoxLayout, QWidget,
)

from data.store import shared_store


class MessageManager(QDialog):
    """左侧消息列表，右侧编辑单条消息。"""

    def __init__(self, parent=None, message_id: int | None = None):
        super().__init__(parent)
        self.setWindowTitle('消息管理')
        self.resize(1040, 700)
        self._current_id = None
        self._loading = False

        root = QHBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(16)

        # ---- 左：列表 ----
        left = QWidget()
        left.setFixedWidth(330)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(8)
        lv.addWidget(QLabel('消息列表'))
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_selected)
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.new_btn = QPushButton('＋ 新建')
        self.del_btn = QPushButton('删除')
        self.new_btn.clicked.connect(self.new_message)
        self.del_btn.clicked.connect(self.delete_message)
        row.addWidget(self.new_btn)
        row.addWidget(self.del_btn)
        row.addStretch(1)
        lv.addLayout(row)
        root.addWidget(left)

        # ---- 右：编辑 ----
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(10)
        form = QFormLayout()
        form.setSpacing(10)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText('消息标题')
        self.author_edit = QLineEdit()
        self.author_edit.setPlaceholderText('发布者，可留空')
        self.time_edit = QDateTimeEdit()
        self.time_edit.setCalendarPopup(True)
        self.time_edit.setDisplayFormat('yyyy-MM-dd HH:mm')
        form.addRow('标题', self.title_edit)
        form.addRow('发布者', self.author_edit)
        form.addRow('时间', self.time_edit)
        rv.addLayout(form)

        rv.addWidget(QLabel('内容'))
        self.body_edit = QTextEdit()
        self.body_edit.setPlaceholderText('在这里输入通知内容…')
        self.body_edit.setAcceptRichText(False)
        rv.addWidget(self.body_edit, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.save_btn = QPushButton('保存')
        self.close_btn = QPushButton('关闭')
        self.save_btn.clicked.connect(self.save_message)
        self.close_btn.clicked.connect(self.accept)
        actions.addWidget(self.save_btn)
        actions.addWidget(self.close_btn)
        rv.addLayout(actions)
        root.addWidget(right, 1)

        self._reload()
        if message_id is not None:
            self._select_id(int(message_id))
        else:
            self.new_message()

    # ------------------------------------------------------------------
    def _reload(self, select_id=None):
        self._loading = True
        self.list.clear()
        messages = shared_store().load_messages()
        for message in messages:
            when = message.created_at.strftime('%m-%d %H:%M')
            author = message.author or '未署名'
            item = QListWidgetItem(f'{message.title}\n{author} · {when}')
            item.setData(Qt.ItemDataRole.UserRole, message.id)
            self.list.addItem(item)
        self._loading = False
        if select_id is not None:
            self._select_id(int(select_id))

    def _select_id(self, message_id):
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == message_id:
                self.list.setCurrentItem(item)
                return True
        return False

    def _current_message(self):
        if self._current_id is None:
            return None
        for message in shared_store().load_messages():
            if message.id == self._current_id:
                return message
        return None

    def _on_selected(self, current, _previous=None):
        if self._loading or current is None:
            return
        message_id = current.data(Qt.ItemDataRole.UserRole)
        if message_id is None:
            return
        for message in shared_store().load_messages():
            if message.id == message_id:
                self._load_message(message)
                break

    def _load_message(self, message):
        self._current_id = message.id
        self.title_edit.setText(message.title)
        self.author_edit.setText(message.author)
        self.body_edit.setPlainText(message.body)
        self.time_edit.setDateTime(QDateTime.fromString(
            message.created_at.strftime('%Y-%m-%d %H:%M:%S'),
            'yyyy-MM-dd HH:mm:ss'))
        self.del_btn.setEnabled(True)

    # ------------------------------------------------------------------
    def new_message(self):
        self.list.clearSelection()
        self._current_id = None
        self.title_edit.clear()
        self.author_edit.clear()
        self.body_edit.clear()
        self.time_edit.setDateTime(QDateTime.currentDateTime())
        self.del_btn.setEnabled(False)
        self.title_edit.setFocus()

    def save_message(self):
        title = self.title_edit.text().strip()
        body = self.body_edit.toPlainText().strip()
        if not title and not body:
            QMessageBox.information(self, '提示', '请先填写标题或内容')
            return
        if not title:
            title = body.splitlines()[0][:40]
        when = self.time_edit.dateTime().toPython()
        if not isinstance(when, datetime):
            when = datetime.now()
        try:
            message_id = shared_store().save_message(
                self._current_id, title, body,
                self.author_edit.text().strip(), when)
        except Exception as e:                    # noqa: BLE001
            QMessageBox.warning(self, '保存失败', f'{e!r}')
            return
        self._current_id = int(message_id)
        self._reload(select_id=self._current_id)
        self._load_by_id(self._current_id)

    def _load_by_id(self, message_id):
        message = next(
            (m for m in shared_store().load_messages() if m.id == message_id),
            None)
        if message is not None:
            self._load_message(message)

    def delete_message(self):
        if self._current_id is None:
            return
        ans = QMessageBox.question(
            self, '删除消息', '确定删除这条消息吗？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return
        shared_store().delete_message(self._current_id)
        self._current_id = None
        self._reload()
        self.new_message()
