"""右下角的「现在要做」清单卡片。

设计目标：教室大屏（4K / 250–300% 缩放）后排也能看清，同时不打断投影。

- 尺寸：宽度按屏幕比例（460–620px），行高 ≥ 76px，整体带圆角与投影
- 字号：标题 19pt / 每项 17pt / 备注 10.5pt / 状态 10pt，随全局字号缩放
- 勾选框自己画：28px 圆角方块 + 主题色填充，不继承全局 QSS 的小方框
- 「全部完成」是 12.5pt 主题色按钮，不再是全局 QSS 里那个 20pt 大块
- 多条合成一个窗口；超过 5 条内部滚动
- 三种消失方式（每条独立）：自动收起 / 必须勾掉 / 隔一会儿再弹
"""

from PySide6.QtCore import (
    QEasingCurve, QParallelAnimationGroup, QPoint, QPropertyAnimation, QRect,
    QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QGraphicsOpacityEffect,
    QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
    QWidget,
)

from core.reminder import (
    MODE_CONFIRM, UNCONFIRMED_DROP, UNCONFIRMED_REPEAT,
)
from ui import tokens

MARGIN = 28                       # 距屏幕边缘
SHADOW = 18                       # 给投影留的边
PLACE_GAP = 12                    # 卡片与悬浮层方块之间的空隙
SCROLLBAR_W = 12                  # 出现滚动条时从文字宽度里预留
MAX_ROWS_VISIBLE = 5
ROW_SECONDS = 1
ANIM_ROW_MS = 200          # 勾掉一行：高度收起 + 淡出
ANIM_CLOSE_MS = 170        # 最后一条处理完：整张卡片淡出


def _pt(value: float) -> str:
    """字号跟随全局缩放（4K 下 tokens 会把整体字号降一档）。"""
    return f'{value * tokens.current_font_scale():.1f}pt'


def _palette():
    c = tokens.COLORS
    return {
        'accent_text': (tokens.accent_text() if tokens.contrast_ink(c['primary']) == '#000000'
                        else c['primary']),
        'primary': c.get('primary', '#9B0D14'),
        'primary_hover': c.get('primary-hover', '#8A0B12'),
        'primary_pressed': c.get('primary-pressed', '#790910'),
        'primary_soft': c.get('primary-soft', '#F5E8E9'),
        'text': c.get('neutral-900', '#1A1A1A'),
        'text_soft': c.get('neutral-650', '#666666'),
        'line': c.get('neutral-250', '#EEEEEE'),
        'hint': c.get('neutral-500', '#9E9E9E'),
        'white': '#FFFFFF',
    }


def choose_card_position(available: QRect, size: QSize, obstacles=(),
                         margin: int = MARGIN, gap: int = PLACE_GAP) -> QPoint:
    """在可用区域里给卡片挑一个位置：默认右下，再避开一个个障碍。

    以前把顶条和右下角小方块 ``united()`` 成一个大矩形，再"放到它上方"，
    结果必然把卡片夹到屏幕顶部。这里改成逐个判断候选位置：
    右下 → 每个障碍上方 → 每个障碍左侧 → 障碍下方，选最近的空位。

    Args:
        available: 屏幕可用区域（全局坐标）。
        size: 卡片尺寸。
        obstacles: 需要避开的矩形列表（顶条、右下角入口等）。

    Returns:
        卡片左上角坐标。若实在没有空位，返回与障碍重叠最少的位置。
    """
    width = max(1, int(size.width()))
    height = max(1, int(size.height()))
    area = available.adjusted(8, 8, -8, -8)
    base_x = available.right() - width - margin
    base_y = available.bottom() - height - margin
    base = QPoint(base_x, base_y)

    candidates = [base]
    for rect in obstacles:
        candidates.append(QPoint(base_x, rect.top() - height - gap))
        candidates.append(QPoint(rect.left() - width - gap, base_y))
        candidates.append(QPoint(base_x, rect.bottom() + gap))

    best_point = base
    best_score = None
    for point in candidates:
        rect = QRect(point, QSize(width, height))
        inside = area.contains(rect)
        overlap = 0
        for obstacle in obstacles:
            common = rect.intersected(obstacle)
            if not common.isEmpty():
                overlap += common.width() * common.height()
        distance = (point.x() - base_x) ** 2 + (point.y() - base_y) ** 2
        score = (not inside, overlap > 0, overlap, distance)
        if best_score is None or score < best_score:
            best_score = score
            best_point = point
    return best_point


class _Row(QFrame):
    """一条待办：大号勾选框 + 标题/备注 + 右侧状态。整行可点。"""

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
        self._nagged = False
        self._removing = False
        self._anim = None
        pal = _palette()

        self.setObjectName('reminderRow')
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Minimum)
        self._min_height = 72
        self._text_spacing = 3
        self.setMinimumHeight(self._min_height)       # 触屏上一行至少这么高
        self.setStyleSheet(
            f'QFrame#reminderRow {{ background: transparent;'
            f' border-bottom: 1px solid {pal["line"]}; }}')

        layout = QHBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(16)

        # 用可 check 的按钮而不是 QCheckBox：全局 QSS 会改 indicator 的尺寸，
        # 30px 的方块在 4K 上会被裁成一条边（用户实测截图里只剩一个括号）。
        self.check = QPushButton('✓')
        self.check.setObjectName('reminderTick')
        self.check.setCheckable(True)
        self.check.setFixedSize(32, 32)
        self.check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.check.toggled.connect(self._on_toggled)
        layout.addWidget(self.check, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        self.title_l = QLabel(item['title'])
        self.title_l.setObjectName('reminderTitle')
        self.title_l.setWordWrap(True)
        self.title_l.setStyleSheet(
            f'color: {pal["accent_text"]}; font-size: {_pt(17)}; font-weight: bold;'
            ' background: transparent;')
        text_col.addWidget(self.title_l)

        note = item.get('note') or ''
        self.note_l = QLabel(note)
        self.note_l.setWordWrap(True)
        self.note_l.setStyleSheet(
            f'color: {pal["text_soft"]}; font-size: {_pt(10.5)};'
            ' background: transparent;')
        self.note_l.setVisible(bool(note))
        text_col.addWidget(self.note_l)
        layout.addLayout(text_col, 1)

        self.state_l = QLabel('')
        self.state_l.setAlignment(Qt.AlignmentFlag.AlignRight
                                  | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.state_l, 0, Qt.AlignmentFlag.AlignTop)

        self._timer = QTimer(self)
        self._timer.setInterval(ROW_SECONDS * 1000)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()
        self._refresh_state()

    # ---------- 交互 ----------
    def mousePressEvent(self, event):
        """整行可点：触屏上不用精准点那个小方块。"""
        if event.button() == Qt.MouseButton.LeftButton:
            self.check.toggle()
        super().mousePressEvent(event)

    def _on_toggled(self, checked):
        if checked:
            self._timer.stop()
            self._on_done(self.key)

    # ---------- 勾掉 / 超时的收起动画 ----------
    def start_removal(self, finished):
        """高度收到 0 + 淡出，动画结束再通知上层移除。"""
        if self._removing:
            return
        self._removing = True
        self._timer.stop()
        self.check.setEnabled(False)

        start_height = self.height() or self.sizeHint().height()

        shrink = QPropertyAnimation(self, b'maximumHeight', self)
        shrink.setDuration(ANIM_ROW_MS)
        shrink.setStartValue(start_height)
        shrink.setEndValue(0)
        shrink.setEasingCurve(QEasingCurve.Type.OutCubic)

        effect = QGraphicsOpacityEffect(self)
        effect.setOpacity(1.0)
        self.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b'opacity', self)
        fade.setDuration(max(1, int(ANIM_ROW_MS * 0.75)))
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)

        group = QParallelAnimationGroup(self)
        group.addAnimation(shrink)
        group.addAnimation(fade)
        group.finished.connect(finished)
        self._anim = group
        group.start()

    def _on_tick(self):
        if self._hidden_until is not None:
            return                                  # 「隔一会儿再弹」的等待期
        if self._mode == MODE_CONFIRM and self._unconfirmed not in (
                UNCONFIRMED_DROP, UNCONFIRMED_REPEAT):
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
                self._on_done(self.key)
            return
        self._timer.stop()                          # auto
        self._on_done(self.key)

    def _start_repeat_wait(self):
        self.setVisible(False)
        self._hidden_until = True
        delay = int(self.item.get('retry_minutes') or 2) * 60 * 1000
        QTimer.singleShot(delay, self._resurface)

    def _resurface(self):
        self._hidden_until = None
        self._remaining = int(self.item.get('seconds') or 0)
        self.setVisible(True)
        self._timer.start()
        self._refresh_state()
        self._on_nag(self.item)

    # ---------- 布局 ----------
    def preferred_height(self, available_width: int) -> int:
        """按真实可用宽度算这一行需要多高（标题/备注可能换行）。

        ``available_width`` 是整行宽度（含行内边距）。布局稳定后再调用，
        不能再用 ``sizeHint()`` 预估值，否则长文本会被压扁。
        """
        self.ensurePolished()
        self._refresh_state()
        layout = self.layout()
        margins = layout.contentsMargins()
        spacing = max(0, layout.spacing())
        tick = self.check.width()
        state_w = self.state_l.sizeHint().width()
        inner = (available_width - margins.left() - margins.right()
                 - tick - state_w - spacing * 2)
        inner = max(80, inner)

        title_h = self.title_l.heightForWidth(inner)
        if title_h < 0:
            title_h = self.title_l.fontMetrics().height()
        note_h = 0
        if not self.note_l.isHidden():        # 父窗口还没显示时 isVisible() 为假
            note_h = self.note_l.heightForWidth(inner)
            if note_h < 0:
                note_h = self.note_l.fontMetrics().height()
        content = title_h
        if note_h:
            content += self._text_spacing + note_h
        needed = max(tick, content) + margins.top() + margins.bottom() + 1
        return max(self._min_height, needed)

    # ---------- 显示 ----------
    def _refresh_state(self):
        pal = _palette()
        if self._mode == MODE_CONFIRM:
            if self._unconfirmed in (UNCONFIRMED_REPEAT, UNCONFIRMED_DROP):
                text, color, bg = f'{self._remaining} 秒后收起', pal['hint'], '#F5F5F5'
            else:
                text, color, bg = '待完成', '#8A6D1F', '#FBF3DC'
        else:
            text, color, bg = f'{self._remaining} 秒', pal['hint'], '#F5F5F5'
        self.state_l.setText(text)
        self.state_l.setStyleSheet(
            f'color: {color}; background: {bg}; border-radius: 9px;'
            f' padding: 3px 10px; font-size: {_pt(10)};')

    # ---------- 样式（每次显示时同步主题色） ----------
    def apply_style(self):
        pal = _palette()
        scale = tokens.current_font_scale()
        tick = max(26, int(round(32 * scale)))
        radius = max(7, int(round(9 * scale)))
        self._min_height = max(64, int(round(72 * scale)))
        self.setMinimumHeight(self._min_height)
        self.check.setFixedSize(tick, tick)
        self.check.setStyleSheet(f'''
            QPushButton#reminderTick {{
                border: 2px solid #D6D6D6;
                border-radius: {radius}px;
                background: {pal['white']};
                color: transparent;
                padding: 0; margin: 0;
                font-size: {_pt(14)}; font-weight: bold;
            }}
            QPushButton#reminderTick:hover {{
                border: 2px solid {pal['primary']};
                background: {pal['primary_soft']};
            }}
            QPushButton#reminderTick:checked {{
                border: 2px solid {pal['primary']};
                background: {pal['primary']};
                color: {tokens.contrast_ink(pal['primary'])};
            }}
        ''')
        self.title_l.setStyleSheet(
            f'color: {pal["accent_text"]}; font-size: {_pt(17)}; font-weight: bold;'
            ' background: transparent;')
        self.note_l.setStyleSheet(
            f'color: {pal["text_soft"]}; font-size: {_pt(10.5)};'
            ' background: transparent;')
        self._refresh_state()


class ReminderCard(QWidget):
    """右下角清单窗口。"""

    cleared = Signal()
    nagged = Signal(dict)
    item_finished = Signal(dict)     # 某一条被处理完（勾掉/自动收起/全部完成）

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

        self._rows = {}
        self._avoid_rects = []
        self._closing = False
        self._close_anim = None
        self._sync_pending = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(SHADOW, SHADOW, SHADOW, SHADOW)

        self.frame = QFrame()
        self.frame.setObjectName('reminderCard')
        outer.addWidget(self.frame)

        self._shadow = QGraphicsDropShadowEffect(self.frame)
        self._shadow.setBlurRadius(34)
        self._shadow.setOffset(0, 8)
        self._shadow.setColor(QColor(0, 0, 0, 55))
        self.frame.setGraphicsEffect(self._shadow)

        root = QVBoxLayout(self.frame)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 标题栏 ----
        header = QHBoxLayout()
        header.setContentsMargins(22, 18, 18, 12)
        header.setSpacing(10)
        self.accent = QFrame()
        self.accent.setFixedSize(5, 22)
        header.addWidget(self.accent)
        self.title_l = QLabel('现在要做')
        header.addWidget(self.title_l)
        self.count_l = QLabel('')
        self.count_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.count_l)
        header.addStretch(1)
        root.addLayout(header)

        # ---- 条目区（多则滚动）----
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet('QScrollArea { background: transparent; }')
        holder = QWidget()
        holder.setStyleSheet('background: transparent;')
        self._rows_box = QVBoxLayout(holder)
        self._rows_box.setContentsMargins(0, 0, 0, 0)
        self._rows_box.setSpacing(0)
        self._rows_box.addStretch(1)
        self._scroll.setWidget(holder)
        root.addWidget(self._scroll, 1)

        # ---- 底部 ----
        footer = QHBoxLayout()
        footer.setContentsMargins(20, 10, 20, 16)
        self.done_all_btn = QPushButton('全部完成')
        self.done_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_all_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.done_all_btn.clicked.connect(self.dismiss_all)
        footer.addStretch(1)
        footer.addWidget(self.done_all_btn)
        root.addLayout(footer)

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
                'reminder': dict(reminder),      # 处理完时用它判断是不是一次性
            }
            row = _Row(item, self._remove, self.nagged.emit, self.frame)
            self._rows[key] = row
            self._rows_box.insertWidget(self._rows_box.count() - 1, row)
            added = True
        if added:
            self._cancel_close()
            self.apply_style()
            self._retitle()
            self._resize_card()
            self.show()
            self._place()
            self._schedule_settle()

    def dismiss_all(self):
        for key in list(self._rows):
            self._remove(key)

    def row_count(self) -> int:
        return len(self._rows)

    def keys(self):
        return list(self._rows)

    def set_avoid_rect(self, rect):
        """单障碍兼容写法（旧调用）。"""
        self.set_avoid_rects([rect] if rect is not None else [])

    def set_avoid_rects(self, rects):
        """传入所有要避开的全局矩形（顶条、右下角入口），逐个避让。"""
        cleaned = [QRect(rect) for rect in (rects or [])]
        if cleaned == self._avoid_rects:
            return
        self._avoid_rects = cleaned
        if self.isVisible():
            self._place()

    def apply_style(self):
        """主题色 / 字号变化后重刷（新建卡片时也会调用）。"""
        pal = _palette()
        self.frame.setStyleSheet(f'''
            QFrame#reminderCard {{
                background: {pal['white']};
                border-radius: 18px;
                border: 1px solid #ECECEC;
            }}
        ''')
        self.accent.setStyleSheet(
            f'background: {pal["primary"]}; border-radius: 2px;')
        self.title_l.setStyleSheet(
            f'color: {pal["accent_text"]}; font-size: {_pt(19)}; font-weight: bold;'
            ' background: transparent;')
        self.count_l.setStyleSheet(
            f'color: {pal["accent_text"]}; background: {pal["primary_soft"]};'
            f' border-radius: 10px; padding: 2px 10px;'
            f' font-size: {_pt(10.5)}; font-weight: bold;')
        self.done_all_btn.setStyleSheet(f'''
            QPushButton {{
                background: {pal['primary']}; color: {tokens.contrast_ink(pal['primary'])};
                border: none; border-radius: 10px;
                padding: 9px 26px; margin: 0;
                font-size: {_pt(12.5)}; font-weight: bold;
            }}
            QPushButton:hover {{ background: {pal["primary_hover"]}; color: {tokens.contrast_ink(pal["primary_hover"])}; }}
            QPushButton:pressed {{ background: {pal["primary_pressed"]}; color: {tokens.contrast_ink(pal["primary_pressed"])}; }}
        ''')
        self._scroll.setStyleSheet(f'''
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{
                width: 8px; background: transparent; margin: 2px;
            }}
            QScrollBar::handle:vertical {{
                background: #CCCCCC;
                border-radius: 4px; min-height: 30px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0;
            }}
        ''')
        for row in self._rows.values():
            row.apply_style()

    # ---------- 内部 ----------
    def _remove(self, key, nagged=True):
        """启动一行的收起动画；动画结束再真正删掉并决定是否关窗。"""
        row = self._rows.get(key)
        if row is None or row._removing:
            return
        row.start_removal(lambda: self._finish_remove(key))

    def _finish_remove(self, key):
        row = self._rows.pop(key, None)
        if row is not None:
            finished = dict(row.item)
            row.setParent(None)
            row.deleteLater()
            self.item_finished.emit(finished)
        self._after_change()

    def _after_change(self):
        if self._rows:
            self._retitle()
            self._resize_card()
            self._place()
            self._schedule_settle()
            return
        self._animate_close()

    def _animate_close(self):
        """最后一条处理完：整张卡片淡出再隐藏，不要"啪"地消失。"""
        if self._closing:
            return
        self._closing = True
        anim = QPropertyAnimation(self, b'windowOpacity', self)
        anim.setDuration(ANIM_CLOSE_MS)
        anim.setStartValue(self.windowOpacity() or 1.0)
        anim.setEndValue(0.0)
        anim.finished.connect(self._finish_close)
        self._close_anim = anim
        anim.start()

    def _finish_close(self):
        self.hide()
        self.setWindowOpacity(1.0)          # 下次显示要恢复不透明
        self._closing = False
        self.cleared.emit()

    def _cancel_close(self):
        if not self._closing:
            return
        try:
            self._close_anim.stop()
        except Exception:                   # noqa: BLE001
            pass
        self.setWindowOpacity(1.0)
        self._closing = False

    def _retitle(self):
        count = len(self._rows)
        self.title_l.setText('现在要做')
        self.count_l.setText(f'{count} 项' if count > 1 else '')
        self.count_l.setVisible(count > 1)

    def _resize_card(self):
        """按真实内容算高度：5 条以内随内容长，超出后内部滚动。"""
        screen = self.screen() or QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        width = int(geo.width() * 0.34)
        width = max(460, min(620, width))
        self.setFixedWidth(width + SHADOW * 2)

        rows = list(self._rows.values())
        # 出现滚动条时，文字可用宽度要减掉它，重新算换行高度
        scrollbar = SCROLLBAR_W if len(rows) > MAX_ROWS_VISIBLE else 0
        row_width = max(200, width - scrollbar)
        for row in rows:
            row.ensurePolished()
            row.setMinimumHeight(row.preferred_height(row_width))

        self._rows_box.activate()
        content = max(self._rows_box.sizeHint().height(),
                      self._rows_box.minimumSize().height())
        holder = self._scroll.widget()
        holder.setMinimumHeight(content)

        if len(rows) > MAX_ROWS_VISIBLE:
            visible = rows[:MAX_ROWS_VISIBLE]
            target = min(content,
                         sum(row.minimumHeight() for row in visible))
        else:
            target = content
        target = max(1, min(target, int(geo.height() * 0.6)))
        self._scroll.setFixedHeight(target)

        # 头部 / 底部用布局真实 sizeHint，不再靠固定常量反推
        self.frame.layout().activate()
        total = self.layout().sizeHint().height()
        max_total = max(260, int(geo.height() * 0.72))
        if total > max_total:
            target = max(80, target - (total - max_total))
            self._scroll.setFixedHeight(target)
            self.frame.layout().activate()
            total = self.layout().sizeHint().height()
        self.setFixedHeight(total)

    def _schedule_settle(self):
        """窗口显示后再按真实 viewport 宽度校正一次，避免预估值残留。"""
        if self._sync_pending:
            return
        self._sync_pending = True
        QTimer.singleShot(0, self._settle_geometry)

    def _settle_geometry(self):
        self._sync_pending = False
        if not self._rows or not self.isVisible():
            return
        self._resize_card()
        self._place()

    def _place(self):
        """右下角为锚点，逐个避开顶条和右下角入口。"""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        point = choose_card_position(
            geo, QSize(self.width(), self.height()), self._avoid_rects)
        self.move(point)
