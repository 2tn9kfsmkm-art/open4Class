"""「临时作息（仅今天）」面板：逐节编辑今天的时间，不动周模板。

用在「调整课表」窗口的左侧（``TableEditor(side_widget=...)``）：

- 行数跟着课表行数走（加/删一节，面板同步加/删）；
- 已编辑的时间在增删行时尽量保留，新增行按上一节结束时间顺延；
- 「恢复原作息」把面板恢复成周模板；
- 保存时由 ``main_window`` 比较面板值和原作息：一样就删掉当天的覆盖，
  不一样才写 ``lesson_time_overrides``。所以第二天打开自然回退周模板。
"""

from PySide6.QtCore import QEvent, QTime, Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
    QStyle, QVBoxLayout, QWidget,
)

from core.schedule import DEFAULT_LESSON_TIMES
from ui.component.time_picker import ScheduleTimeEdit

SLOT_MINUTES = 40                 # 新增一节默认的时长（分钟）
_MAX_SLOT_MINUTES = 180           # 上一节时长离谱时不照抄，退回默认 40 分钟
_FALLBACK_START = QTime(7, 40)    # 完全没有上一节时的默认开始时间

LABEL_MIN_WIDTH = 56              # “第 N 节”标签的最小宽度（字体更大时按文本加宽）
ROW_SPACING = 6                   # 一行内 label/时间/波浪号的间距
# 侧栏可以在“所需宽度”之外再宽一点（看起来不那么挤），但绝不无限 Expand：
# 窗口拉大时多出来的宽度应该给表格。
SIDE_WIDTH_EXTRA = 100


def time_edit_min_width(edit: ScheduleTimeEdit) -> int:
    edit.ensurePolished()
    return max(edit.fontMetrics().horizontalAdvance('00:00') + 32, edit.sizeHint().width())


def _parse_hhmm(value) -> QTime:
    """把 ``"07:40"`` / ``"07:40:00"`` / ``QTime`` / ``datetime.time`` 解析成 QTime。"""
    if isinstance(value, QTime):
        return QTime(value)
    text = str(value).strip()
    for fmt in ('HH:mm', 'H:mm', 'HH:mm:ss', 'H:mm:ss'):
        parsed = QTime.fromString(text, fmt)
        if parsed.isValid():
            return parsed
    return QTime(_FALLBACK_START)


def _fmt(moment: QTime) -> str:
    return moment.toString('HH:mm')


def _normalize_slot(slot) -> tuple[str, str]:
    """任意来源的一个时间段 → ``("HH:MM", "HH:MM")``。"""
    try:
        start, end = slot
    except (TypeError, ValueError):
        return (_fmt(_FALLBACK_START), '08:20')
    return (_fmt(_parse_hhmm(start)), _fmt(_parse_hhmm(end)))


def _next_slot(previous) -> tuple[str, str]:
    """下一节的默认时间：从上一节结束时间接着排，时长沿用上一节。"""
    if not previous:
        return (_fmt(_FALLBACK_START), '08:20')
    previous = _normalize_slot(previous)
    start = _parse_hhmm(previous[1])
    previous_start = _parse_hhmm(previous[0])
    minutes = SLOT_MINUTES
    if start.isValid() and previous_start.isValid():
        span = previous_start.secsTo(start) // 60
        if 0 < span <= _MAX_SLOT_MINUTES:
            minutes = span
    end = start.addSecs(minutes * 60)
    if not end.isValid() or end <= start:      # 靠近午夜时顺延会跨天，兜底到当天最后一分钟
        end = QTime(23, 59)
    return (_fmt(start), _fmt(end))


def fill_slots(slots, count: int) -> list[tuple[str, str]]:
    """把 ``slots`` 补齐/截断到 ``count`` 节（新增行按上一节顺延）。"""
    count = max(0, int(count))
    values = [_normalize_slot(slot) for slot in list(slots or [])[:count]]
    while len(values) < count:
        values.append(_next_slot(values[-1] if values else None))
    return values


class TempScheduleEditor(QWidget):
    """「临时作息（仅今天）」面板。"""

    def __init__(self, parent=None, rows: int = 8, *, sparse=False):
        super().__init__(parent)
        self._sparse = sparse
        self.reset_requested = False
        self._original: list[tuple[str, str]] = []
        self._rows: list[tuple[ScheduleTimeEdit, ScheduleTimeEdit]] = []
        self._row_widgets: list[QWidget] = []
        self._row_labels: list[QLabel] = []
        self._scratch_edit: ScheduleTimeEdit | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(8)

        self.title_l = QLabel('临时作息（仅今天）', self)
        title_font = self.title_l.font()
        title_font.setBold(True)
        self.title_l.setFont(title_font)
        self.title_l.setToolTip('只影响今天，不改周模板')
        self._table = None

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content = QWidget(self._scroll)
        self._rows_layout = QVBoxLayout(self._content)
        self._rows_layout.setContentsMargins(0, 0, 4, 0)
        self._rows_layout.setSpacing(0)
        self._heading = QWidget()
        header = QHBoxLayout(self._heading)
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.title_l, 1)
        self._rows_layout.addWidget(self._heading)
        self._rows_layout.addStretch(1)
        self._scroll.setWidget(self._content)
        layout.addWidget(self._scroll, 1)

        self.reset_btn = QPushButton('恢复原作息', self)
        self.reset_btn.clicked.connect(self.reset)
        header.addWidget(self.reset_btn)

        # 侧栏宽度完全由字体动态算（见 _apply_dynamic_width）：
        # 横向不无限 Expand，窗口拉大时多余宽度留给表格；纵向跟着表格长高。
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Expanding)
        self._apply_slots(fill_slots(DEFAULT_LESSON_TIMES, rows))

    # ---------- 字体 / 宽度 ----------
    def bind_table(self, table):
        # 日期行和时间栏标题一起滚动，缩小窗口时两边仍对齐。
        self._table = table
        frame = table.frameWidth()
        self.layout().setContentsMargins(0, frame, 8, frame)
        table.setVerticalScrollMode(table.ScrollMode.ScrollPerPixel)
        left = self._scroll.verticalScrollBar()
        right = table.verticalScrollBar()
        left.valueChanged.connect(right.setValue)
        right.valueChanged.connect(left.setValue)
        self.align_rows()

    def align_rows(self):
        table = self._table
        if table is None or not table.model().rowCount():
            return
        header = table.verticalHeader()
        header.setSectionResizeMode(header.ResizeMode.Fixed)
        height = max(header.minimumSectionSize(), self._heading.sizeHint().height() + 8)
        self._heading.setFixedHeight(height)
        table.setRowHeight(0, height)
        for i, row in enumerate(self._row_widgets, 1):
            height = max(header.minimumSectionSize(), row.sizeHint().height() + ROW_SPACING)
            row.setFixedHeight(height)
            table.setRowHeight(i, height)

    def sizeHint(self):
        hint = super().sizeHint()
        # QScrollArea 默认只为部分内容预留空间。首开时尽量展示所有节次。
        if hasattr(self, '_rows_layout'):
            hint.setHeight(hint.height() - self._scroll.sizeHint().height()
                           + self._rows_layout.sizeHint().height())
        return hint

    def _time_min_width(self) -> int:
        """当前字体下 ScheduleTimeEdit 的最小宽度（没有行时用一份临时控件量）。"""
        if self._rows:
            return max(time_edit_min_width(start)
                       for start, _ in self._rows)
        if self._scratch_edit is None:
            self._scratch_edit = ScheduleTimeEdit('', self)
            self._scratch_edit.hide()       # 只用于量尺寸，绝不能出现在面板上
        self._scratch_edit.setFont(self.font())
        return time_edit_min_width(self._scratch_edit)

    def _row_required_width(self) -> int:
        """最大一行需要的宽度：label + 起 + ~ + 止 + 行内 spacing。"""
        fm = self.fontMetrics()
        label_width = max(
            [LABEL_MIN_WIDTH]
            + [fm.horizontalAdvance(label.text()) for label in self._row_labels])
        tilde_width = fm.horizontalAdvance('~')
        return (label_width + 2 * self._time_min_width() + tilde_width
                + 3 * ROW_SPACING)

    def _chrome_width(self) -> int:
        """侧栏除行内容外占的宽度：外层/内容边距 + 纵向滚动条 + 余量。"""
        outer = self.layout().contentsMargins()
        content = self._rows_layout.contentsMargins()
        scrollbar = max(
            self._scroll.verticalScrollBar().sizeHint().width(),
            self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent))
        return (outer.left() + outer.right()
                + content.left() + content.right() + scrollbar + 4)

    def _apply_dynamic_width(self) -> None:
        """按当前字体重算 ScheduleTimeEdit/每行/整个侧栏的宽度。

        - ScheduleTimeEdit 最小宽度 = 完整显示 ``HH:mm``（文本 + 内边距）；
        - 侧栏最小宽度 = 最大一行所需宽度 + 滚动条/边距；
        - 侧栏最大宽度 = 最小宽度 + 一点余量（不无限 Expand，多余宽度给表格）。
        字体变化（高 DPI / 系统字号）时由 :meth:`changeEvent` /
        :meth:`showEvent` 重新调用。
        """
        # 字体变化先同步到每一行：字体传播的先后顺序不可控，这里显式统一，
        # 保证 sizeHint/文本宽度都是按侧栏当前字体算的。
        font = self.font()
        for start_edit, end_edit in self._rows:
            start_edit.setFont(font)
            end_edit.setFont(font)
        for label in self._row_labels:
            label.setFont(font)

        time_width = self._time_min_width()
        for start_edit, end_edit in self._rows:
            start_edit.setMinimumWidth(time_width)
            end_edit.setMinimumWidth(time_width)
        label_width = max([LABEL_MIN_WIDTH] + [
            self.fontMetrics().horizontalAdvance(label.text()) for label in self._row_labels])
        for label in self._row_labels:
            label.setFixedWidth(label_width)
        needed = self._row_required_width() + self._chrome_width()
        self.setMinimumWidth(needed)
        self.setMaximumWidth(needed + SIDE_WIDTH_EXTRA)
        self.align_rows()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._apply_dynamic_width()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_dynamic_width()

    # ---------- 行 ----------
    def _append_row(self, start, end):
        index = len(self._rows)
        row = QWidget(self._content)
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(ROW_SPACING)

        text = f'第 {index + 1} 节'
        label = QLabel(text, row)
        label.setFont(self.font())
        label.setMinimumWidth(max(
            LABEL_MIN_WIDTH, self.fontMetrics().horizontalAdvance(text)))
        start_edit = self._make_time_edit(start, row, text + '开始时间')
        end_edit = self._make_time_edit(end, row, text + '结束时间')

        line.addWidget(label)
        line.addWidget(start_edit, 1)
        line.addWidget(QLabel('~', row))
        line.addWidget(end_edit, 1)

        self._rows_layout.insertWidget(self._rows_layout.count() - 1, row)
        self._rows.append((start_edit, end_edit))
        self._row_widgets.append(row)
        self._row_labels.append(label)

    def _make_time_edit(self, value, parent, title) -> ScheduleTimeEdit:
        edit = ScheduleTimeEdit(title, parent)
        edit.setFont(self.font())
        edit.setTime(_parse_hhmm(value))
        edit.setMinimumWidth(time_edit_min_width(edit))
        return edit

    def _apply_slots(self, slots):
        """把行数调整到 ``len(slots)`` 并逐行回填时间。"""
        values = [_normalize_slot(slot) for slot in slots]
        while len(self._rows) > len(values):
            self._rows.pop()
            self._row_labels.pop()
            widget = self._row_widgets.pop()
            self._rows_layout.removeWidget(widget)
            widget.setParent(None)
            widget.deleteLater()
        while len(self._rows) < len(values):
            self._append_row(*values[len(self._rows)])
        for (start_edit, end_edit), (start, end) in zip(self._rows, values):
            start_edit.setTime(_parse_hhmm(start))
            end_edit.setTime(_parse_hhmm(end))
        self._apply_dynamic_width()

    # ---------- 对外 ----------
    def row_count(self) -> int:
        return len(self._rows)

    def time_edits(self, index: int) -> tuple[ScheduleTimeEdit, ScheduleTimeEdit]:
        """第 ``index`` 节的 ``(开始 ScheduleTimeEdit, 结束 ScheduleTimeEdit)``。"""
        return self._rows[index]

    def _values(self) -> list[tuple[str, str]]:
        return [(_fmt(start.time()), _fmt(end.time()))
                for start, end in self._rows]

    def set_row_count(self, count: int) -> None:
        """随课表行数增删：保留已有编辑值，新增行按上一节顺延。"""
        self._apply_slots(self._fit_rows(self._values(), max(0, int(count))))

    def _fit_rows(self, slots, count):
        # 云端允许只排课程、暂不排作息，空节不能自动变成有效时段。
        if self._sparse:
            return (list(slots or []) + [('00:00', '00:00')] * count)[:count]
        return fill_slots(slots, count)

    def set_times(self, slots) -> None:
        """回填当天生效的作息；行数不变（不够的行用默认/顺延补上）。"""
        self.reset_requested = False
        if slots or self._sparse:
            values = self._fit_rows(slots, self.row_count())
        else:
            values = fill_slots(DEFAULT_LESSON_TIMES, self.row_count())
        self._apply_slots(values)

    def set_original(self, slots) -> None:
        """记录"原作息"（今天的周模板），供「恢复原作息」和保存前比较。"""
        self._original = [_normalize_slot(slot) for slot in (slots or [])]

    def reset(self) -> None:
        """恢复原作息（行数不变）。"""
        self.reset_requested = True
        self._apply_slots(self._fit_rows(self._original, self.row_count()))

    def collect(self) -> list[tuple[str, str]]:
        """面板上的 ``[(开始, 结束), ...]``。

        Raises:
            ValueError: 某一节结束时间不晚于开始时间。
        """
        slots = []
        for index, (start_edit, end_edit) in enumerate(self._rows, 1):
            start = _fmt(start_edit.time())
            end = _fmt(end_edit.time())
            if start >= end and not (self._sparse and start == end == '00:00'):
                raise ValueError(
                    f'第 {index} 节结束时间必须晚于开始时间（{start}~{end}）')
            slots.append((start, end))
        return slots

    def matches_original(self) -> bool:
        """面板值是否等于原作息（相等时保存应删除当天覆盖）。"""
        return self.collect() == self._fit_rows(self._original, self.row_count())
