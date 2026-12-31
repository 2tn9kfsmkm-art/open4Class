"""v2 消息管理：多条消息的标题 / 内容 / 发布者 / 时间。"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDateTime, Qt
from ui.component.date_picker import DateButton
from ui.component.time_picker import ScheduleTimeEdit
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTextEdit,
    QVBoxLayout, QWidget,
)

from data.store import shared_store


class MessageManager(QDialog):
    """左侧消息列表，右侧编辑单条消息。"""

    def __init__(self, parent=None, message_id: int | str | None = None, *, store=None):
        super().__init__(parent)
        self.store = store if store is not None else shared_store()
        self.setWindowTitle('消息管理')
        screen = self.screen().availableGeometry()
        self.resize(min(int(screen.width() * .88), max(1040, int(screen.width() * .62))),
                    min(int(screen.height() * .86), max(700, int(screen.height() * .68))))
        self._current_id = None
        self._loading = False

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 左：列表 ----
        left = QWidget()
        left.setObjectName('auxSidebar')
        left.setFixedWidth(min(460, max(260, self.width() // 3)))
        lv = QVBoxLayout(left)
        lv.setContentsMargins(16, 20, 16, 16)
        lv.setSpacing(8)
        heading = QLabel('消息列表')
        heading.setObjectName('auxHeading')
        row = QHBoxLayout()
        row.addWidget(heading, 1)
        lv.addLayout(row)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_selected)
        self.list.setObjectName('auxNavigation')
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lv.addWidget(self.list, 1)
        if store and len(store.messages) >= 200 and store.cloud.online:
            self.older = QPushButton('加载更早的消息')
            self.older.clicked.connect(self._load_older)
            lv.addWidget(self.older)
        self.new_btn = QPushButton('＋ 新建')
        self.del_btn = QPushButton('删除')
        self.del_btn.setProperty('danger', True)
        self.new_btn.clicked.connect(self.new_message)
        self.del_btn.clicked.connect(self.delete_message)
        row.addWidget(self.new_btn)
        self.del_btn.setProperty('danger', True)
        root.addWidget(left)

        # ---- 右：编辑 ----
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(24, 20, 24, 20)
        rv.setSpacing(10)
        form = QGridLayout()
        form.setSpacing(10)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText('消息标题')
        self.author_edit = QLineEdit()
        self.author_edit.setPlaceholderText('发布者，可留空')
        self.date_edit = DateButton(QDateTime.currentDateTime().date())
        self.time_edit = ScheduleTimeEdit('发布时间')
        when = QHBoxLayout()
        when.addWidget(self.date_edit)
        when.addWidget(self.time_edit)
        form.addWidget(QLabel('标题'), 0, 0)
        form.addWidget(self.title_edit, 1, 0, 1, 2)
        form.addWidget(QLabel('发布者'), 2, 0)
        form.addWidget(QLabel('发布时间'), 2, 1)
        form.addWidget(self.author_edit, 3, 0)
        form.addLayout(when, 3, 1)
        form.setColumnStretch(0, 1)
        rv.addLayout(form)

        rv.addWidget(QLabel('内容'))
        self.body_edit = QTextEdit()
        self.body_edit.setPlaceholderText('在这里输入通知内容…')
        self.body_edit.setAcceptRichText(False)
        rv.addWidget(self.body_edit, 1)

        actions = QHBoxLayout()
        actions.addWidget(self.del_btn)
        actions.addStretch(1)
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        self.close_btn = QPushButton('关闭')
        self.save_btn.clicked.connect(self.save_message)
        self.close_btn.clicked.connect(self.accept)
        actions.addWidget(self.close_btn)
        actions.addWidget(self.save_btn)
        rv.addLayout(actions)
        root.addWidget(right, 1)

        if store is not None:
            self.author_edit.setReadOnly(True)
            self.date_edit.setEnabled(False)
            self.time_edit.setEnabled(False)
            if not store.cloud.can('edit_messages'):
                for widget in (self.new_btn, self.save_btn, self.title_edit, self.author_edit, self.body_edit):
                    widget.setEnabled(False)
            store.cloud.changed.connect(self._check_binding)
        self._reload()
        if message_id is not None:
            self._select_id(message_id)
        else:
            self.new_message()

    # ------------------------------------------------------------------
    def _load_older(self):
        try:
            more = self.store.load_older_messages()
        except ValueError as error:
            QMessageBox.warning(self, '读取失败', str(error))
            return
        position = self.list.verticalScrollBar().value()
        self._reload(self._current_id)
        self.list.verticalScrollBar().setValue(position)
        self.older.setVisible(more)

    def _check_binding(self):
        if self.store.generation != self.store.cloud.generation or not self.store.cloud.snapshot:
            self.reject()

    def _reload(self, select_id=None):
        self._loading = True
        self.list.clear()
        messages = self.store.load_messages()
        for message in messages:
            when = message.created_at.strftime('%m-%d %H:%M')
            author = message.author or '未署名'
            item = QListWidgetItem(f'{message.title}\n{author} · {when}')
            item.setData(Qt.ItemDataRole.UserRole, message.id)
            self.list.addItem(item)
        self._loading = False
        if select_id is not None:
            self._select_id(select_id)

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
        for message in self.store.load_messages():
            if message.id == self._current_id:
                return message
        return None

    def _on_selected(self, current, _previous=None):
        if self._loading or current is None:
            return
        message_id = current.data(Qt.ItemDataRole.UserRole)
        if message_id is None:
            return
        for message in self.store.load_messages():
            if message.id == message_id:
                self._load_message(message)
                break

    def _load_message(self, message):
        self._current_id = message.id
        self.title_edit.setText(message.title)
        self.author_edit.setText(message.author)
        self.body_edit.setPlainText(message.body)
        when = QDateTime(message.created_at)
        self.date_edit.setDate(when.date())
        self.time_edit.setTime(when.time())
        self.del_btn.setEnabled(self.save_btn.isEnabled())

    # ------------------------------------------------------------------
    def new_message(self):
        self.list.clearSelection()
        self._current_id = None
        self.title_edit.clear()
        self.author_edit.clear()
        if hasattr(self.store, 'cloud'):
            self.author_edit.setReadOnly(True)
            self.author_edit.setText('教室端')
        self.body_edit.clear()
        now = QDateTime.currentDateTime()
        self.date_edit.setDate(now.date())
        self.time_edit.setTime(now.time())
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
        when = QDateTime(self.date_edit.date(), self.time_edit.time()).toPython()
        if not isinstance(when, datetime):
            when = datetime.now()
        try:
            message_id = self.store.save_message(
                self._current_id, title, body,
                self.author_edit.text().strip(), when)
        except Exception as e:                    # noqa: BLE001
            QMessageBox.warning(self, '保存失败', f'{e!r}')
            return
        self._current_id = message_id
        self._reload(select_id=self._current_id)
        self._load_by_id(self._current_id)

    def _load_by_id(self, message_id):
        message = next(
            (m for m in self.store.load_messages() if m.id == message_id),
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
        try:
            self.store.delete_message(self._current_id)
        except ValueError as error:
            QMessageBox.warning(self, '删除失败', str(error))
            return
        self._current_id = None
        self._reload()
        self.new_message()
