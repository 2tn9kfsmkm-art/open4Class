"""右下角的「现在要做」清单卡片。

多条提醒同时到点 → 合成一个窗口（不是一叠卡片）：逐条勾掉，清空自动关闭。
窗口是 Qt.Tool + 无边框 + 置顶 + 不抢焦点，投影时不打断老师操作。

三种消失方式（每条独立配置）：

- ``auto``：显示 N 秒后自动收起
- ``confirm`` + ``keep``：一直留着，直到有人勾
- ``confirm`` + ``repeat``：N 秒后先收起，隔 N 分钟再冒出来
- ``confirm`` + ``drop``：N 秒后收起，不再提醒
"""

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel,
    QPushButton, QVBoxLayout, QWidget,
)

from core.reminder import (
    MODE_CONFIRM, UNCONFIRMED_DROP, UNCONFIRMED_REPEAT,
)

CARD_WIDTH = 380
MARGIN = 24
ROW_SECONDS = 1


class _Row(QFrame):
    """一条待办：勾选框 + 备注 + 倒计时/状态。"""

    def __init__(self, item, on_done, on_nag, parent=None):
        super().__init__(parent)
        self.item = item
        self.key = item['key']
        self._on_done = on_done
        self._on_nag = on_nag
        self._remaining = int(item.get('seconds') or 0)
        self._mode = item.get('mode')
        self._unconfirmed = item.get('unconfirmed')
        self._hidden_until = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        self.check = QCheckBox(item['title'])
        self.check.setStyleSheet(
            'QCheckBox { font-size: 14pt; font-weight: bold; }')
        self.check.toggled.connect(self._on_toggled)
        text_col.addWidget(self.check)

        note = item.get('note') or ''
        self.note_l = QLabel(note)
        self.note_l.setStyleSheet('color: #666666; font-size: 10pt;')
        self.note_l.setVisible(bool(note))
        text_col.addWidget(self.note_l)
        layout.addLayout(text_col, 1)

        self.state_l = QLabel('')
        self.state_l.setStyleSheet('color: #9E9E9E; font-size: 9pt;')
        self.state_l.setAlignment(Qt.AlignmentFlag.AlignRight
                                  | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.state_l)

        self._timer = QTimer(self)
        self._timer.setInterval(ROW_SECONDS * 1000)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()
        self._refresh_state()

    # ---------- 交互 ----------
    def _on_toggled(self, checked):
        if checked:
            self._timer.stop()
            self._on_done(self.key)

    def _on_tick(self):
        if self._hidden_until is not None:
            return                                  # 正在「隔一会儿再弹」的等待期
        if self._mode == MODE_CONFIRM and self._unconfirmed != UNCONFIRMED_DROP \
                and self._unconfirmed != UNCONFIRMED_REPEAT:
            return                                  # 必须勾掉且一直留：不倒数
        self._remaining -= ROW_SECONDS
        self._refresh_state()
        if self._remaining > 0:
            return
        if self._mode == MODE_CONFIRM:
            if self._unconfirmed == UNCONFIRMED_REPEAT:
                self._start_repeat_wait()
            else:                                   # drop
                self._timer.stop()
                self._on_done(self.key, nagged=False)
            return
        self._timer.stop()                          # auto
        self._on_done(self.key, nagged=False)

    def _start_repeat_wait(self):
        """收起一会儿，时间到了再冒出来（并让上层再响一次）。"""
        self.setVisible(False)
        self.state_l.setText('稍后再提醒')
        delay = int(self.item.get('retry_minutes') or 2) * 60 * 1000
        self._hidden_until = True
        QTimer.singleShot(delay, self._resurface)

    def _resurface(self):
        self._hidden_until = None
        self._remaining = int(self.item.get('seconds') or 0)
        self.setVisible(True)
        self._timer.start()
        self._refresh_state()
        self._on_nag(self.item)

    # ---------- 显示 ----------
    def _refresh_state(self):
        if self._mode == MODE_CONFIRM:
            if self._unconfirmed == UNCONFIRMED_REPEAT:
                self.state_l.setText(f'{self._remaining} 秒后收起')
            elif self._unconfirmed == UNCONFIRMED_DROP:
                self.state_l.setText(f'{self._remaining} 秒后收起')
            else:
                self.state_l.setText('待完成')
            return
        self.state_l.setText(f'{self._remaining} 秒')


class ReminderCard(QWidget):
    """右下角清单窗口。"""

    cleared = Signal()          # 全部处理完（窗口已隐藏）
    nagged = Signal(dict)       # 需要再响一次（repeat 策略）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('待办提醒')
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(CARD_WIDTH)

        self._rows = {}                 # key -> _Row
        self._avoid = None              # 悬浮层小窗的位置，用来避让

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.frame = QFrame()
        self.frame.setObjectName('reminder-card')
        self.frame.setStyleSheet(
            '#reminder-card { background: #FFFFFF; border: 1px solid #E0E0E0;'
            ' border-radius: 12px; }')
        outer.addWidget(self.frame)

        self._layout = QVBoxLayout(self.frame)
        self._layout.setContentsMargins(0, 6, 0, 8)
        self._layout.setSpacing(0)

        self.title_l = QLabel('现在要做')
        self.title_l.setStyleSheet(
            'font-size: 12pt; font-weight: bold; color: #9B0D14;'
            ' padding: 6px 14px 2px 14px;')
        self._layout.addWidget(self.title_l)

        self._rows_box = QVBoxLayout()
        self._rows_box.setSpacing(0)
        self._layout.addLayout(self._rows_box)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.done_all_btn = QPushButton('全部完成')
        self.done_all_btn.clicked.connect(self.dismiss_all)
        self.done_all_btn.setStyleSheet(
            'QPushButton { font-size: 11pt; padding: 4px 12px; }')
        bottom.addWidget(self.done_all_btn)
        bottom.setContentsMargins(14, 6, 14, 0)
        self._layout.addLayout(bottom)

        self.hide()

    # ---------- 对外 ----------
    def add_items(self, items):
        """``items`` 来自引擎的 due 信号（``[{'reminder','key','at'}, ...]``）。"""
        added = False
        for entry in items or []:
            reminder = entry.get('reminder') or {}
            key = entry.get('key') or reminder.get('id') or ''
            if not key or key in self._rows:
                continue
            dismiss = reminder.get('dismiss') or {}
            item = {
                'key': key,
                'title': reminder.get('title') or '提醒',
                'note': reminder.get('note') or '',
                'mode': dismiss.get('mode'),
                'seconds': dismiss.get('seconds') or 8,
                'unconfirmed': dismiss.get('unconfirmed'),
                'retry_minutes': dismiss.get('retry_minutes') or 2,
            }
            row = _Row(item, self._remove, self.nagged.emit, self.frame)
            self._rows[key] = row
            self._rows_box.addWidget(row)
            added = True
        if added:
            self._retitle()
            self.show()
            self._place()

    def dismiss_all(self):
        for key in list(self._rows):
            self._take(key)
        self._after_change()

    def row_count(self) -> int:
        return len(self._rows)

    def keys(self):
        return list(self._rows)

    def set_avoid_rect(self, rect):
        """传入悬浮层小窗的全局矩形，卡片会往上挪开。"""
        self._avoid = rect
        if self.isVisible():
            self._place()

    # ---------- 内部 ----------
    def _remove(self, key, nagged=True):
        self._take(key)
        self._after_change()

    def _take(self, key):
        row = self._rows.pop(key, None)
        if row is not None:
            row.setParent(None)
            row.deleteLater()

    def _after_change(self):
        if self._rows:
            self._retitle()
            self._place()
            return
        self.hide()
        self.cleared.emit()

    def _retitle(self):
        count = len(self._rows)
        self.title_l.setText(f'现在要做（{count}）' if count > 1 else '现在要做')

    def _place(self):
        """右下角；如果和悬浮层小窗重叠就往上让。"""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.adjustSize()
        width, height = self.width(), self.sizeHint().height()
        x = geo.right() - width - MARGIN
        y = geo.bottom() - height - MARGIN
        mine = QRect(x, y, width, height)
        if self._avoid is not None and self._avoid.intersects(mine):
            y = self._avoid.top() - height - 12
            mine = QRect(x, y, width, height)
        x = max(geo.left() + 8, x)
        y = max(geo.top() + 8, y)
        self.move(x, y)
