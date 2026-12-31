"""作息编辑控件：表头选星期，一张表里编五天的节次时间。

向导和设置页共用这一个控件，保证两边行为一致。
"""

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidget, QVBoxLayout, QWidget,
)

from config import CLASS_WEEKDAYS, DEFAULT_CLASS_ROWS
from ui.component.time_picker import ScheduleTimeEdit


class ScheduleEditor(QWidget):
    def __init__(self, parent=None, rows: int = DEFAULT_CLASS_ROWS):
        super().__init__(parent)
        self._loading = False
        self._current = 1
        self._days = {d: [] for d in range(1, 6)}
        self._default_rows = max(1, int(rows))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel('星期'))
        self.day_cb = QComboBox()
        self.day_cb.addItems(CLASS_WEEKDAYS)
        self.day_cb.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.day_cb.currentIndexChanged.connect(self._on_day_changed)
        top.addWidget(self.day_cb)

        self.copy_btn = QPushButton('把本日复制到其余四天')
        self.copy_btn.clicked.connect(self._copy_all)
        top.addWidget(self.copy_btn)
        top.addStretch(1)
        lay.addLayout(top)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(
            ['开始时间', '结束时间'])
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        lay.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.add_btn = QPushButton('加一节')
        self.add_btn.clicked.connect(self._add_row)
        self.del_btn = QPushButton('删末节')
        self.del_btn.clicked.connect(self._del_last)
        for b in (self.add_btn, self.del_btn):
            b.setMinimumHeight(36)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        self._render()

    # ---------- 单元格 ----------
    def _render(self):
        rows = self._days[self._current] or [
            (7, 40, 8, 20) for _ in range(self._default_rows)]
        self._days[self._current] = list(rows)
        self._loading = True
        self.table.setRowCount(len(rows))
        for r, (sh, sm, eh, em) in enumerate(rows):
            for col, (name, hour, minute) in enumerate((
                    ('开始时间', sh, sm), ('结束时间', eh, em))):
                edit = ScheduleTimeEdit(f'{self.day_cb.currentText()} 第 {r + 1} 节{name}', self.table)
                edit.setTime(QTime(hour, minute))
                self.table.setCellWidget(r, col, edit)
        self.table.resizeRowsToContents()
        self.table.setMinimumHeight(self.table.verticalHeader().length()
                                    + self.table.horizontalHeader().sizeHint().height() + 4)
        self._loading = False

    def _save_current(self):
        if self._loading:
            return
        rows = []
        for r in range(self.table.rowCount()):
            start = self.table.cellWidget(r, 0).time()
            end = self.table.cellWidget(r, 1).time()
            rows.append((start.hour(), start.minute(), end.hour(), end.minute()))
        if rows:
            self._days[self._current] = rows

    def _on_day_changed(self, index):
        self._save_current()
        self._current = index + 1
        self.copy_btn.setText('把本日复制到其余四天' if self._current <= 5 else '复制到周末另一天')
        self._render()

    def _copy_all(self):
        self._save_current()
        rows = list(self._days[self._current])
        for d in (range(1, 6) if self._current <= 5 else (6, 7)):
            if d != self._current:
                self._days[d] = list(rows)

    def _add_row(self):
        self._save_current()
        last = self._days[self._current][-1] if self._days[self._current] else (7, 40, 8, 20)
        self._days[self._current].append(last)
        self._render()

    def _del_last(self):
        self._save_current()
        if len(self._days[self._current]) > 1:
            self._days[self._current].pop()
            self._render()

    # ---------- 对外 ----------
    def set_row_count(self, count: int) -> None:
        """把每一天的节数调整到 count（多退少补）。"""
        count = max(1, int(count))
        self._save_current()
        for d in range(1, 6):
            rows = list(self._days[d])
            if len(rows) > count:
                rows = rows[:count]
            while len(rows) < count:
                rows.append(rows[-1] if rows else (7, 40, 8, 20))
            self._days[d] = rows
        self._render()

    def set_weekends(self, enabled):
        days = [*CLASS_WEEKDAYS, '周六', '周日'] if enabled else CLASS_WEEKDAYS
        if self.day_cb.count() == len(days):
            return
        self.day_cb.blockSignals(True)
        self.day_cb.clear()
        self.day_cb.addItems(days)
        self._current = 1
        self.day_cb.blockSignals(False)
        self.copy_btn.setText('把本日复制到其余四天')

    def set_times(self, mapping: dict, *, replace=False) -> None:
        if not mapping and not replace:
            return
        days = {d: [] for d in range(1, self.day_cb.count()+1)} if replace else self._days.copy()
        mapping = mapping or {}
        for weekday in days:
            slots = mapping.get(weekday) or mapping.get(str(weekday))
            if not slots:
                continue
            rows = []
            for start, end in slots:
                sh, sm = (int(x) for x in str(start).split(':'))
                eh, em = (int(x) for x in str(end).split(':'))
                rows.append((sh, sm, eh, em))
            days[weekday] = rows
        self._days = days
        self._render()

    def collect(self) -> dict:
        self._save_current()
        return {
            d: [(f'{sh:02d}:{sm:02d}', f'{eh:02d}:{em:02d}')
                for sh, sm, eh, em in rows]
            for d, rows in self._days.items() if rows
        }
