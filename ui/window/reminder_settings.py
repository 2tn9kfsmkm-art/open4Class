"""设置 → 「提醒」页签：提醒列表 + 新增/编辑对话框。"""

from datetime import datetime

from ui.component.date_picker import DateButton
from ui.component.switch import Switch, ChoiceBox, SwitchDelegate
from PySide6.QtCore import QDate, QTime, Qt
from ui.component.time_picker import ScheduleTimeEdit, TimePicker
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget, QAbstractItemView, QHeaderView,
)

from config import load_user_settings, save_user_settings
from core.reminder import (
    DEFAULT_AUTO_SECONDS, KIND_AFTER, KIND_BEFORE, KIND_CLOCK, MAX_OFFSET_MINUTES,
    MAX_REMINDERS, MODE_AUTO, MODE_CONFIRM, REPEAT_DAILY, REPEAT_ONCE,
    REPEAT_WEEKDAYS, REPEAT_WEEKLY, UNCONFIRMED_DROP,
    UNCONFIRMED_KEEP, UNCONFIRMED_REPEAT, default_reminders, describe_dismiss,
    describe_trigger, new_reminder, normalize_all, normalize_reminder,
    parse_hhmm, weekday_label,
)
from tools.SettingsWidgetBase import SettingsWidgetBase


def notify_saved(widget, text: str = '已保存'):
    """沿父链找设置窗口，在底部闪一条提示（与其它页签一致）。"""
    node = widget
    for _ in range(8):
        if node is None:
            break
        if hasattr(node, 'show_saved'):
            node.show_saved(text)
            return
        node = node.parent()


# ============================================================
# 编辑对话框
# ============================================================
class ReminderEditor(QDialog):
    """新增 / 编辑一条提醒。"""

    def __init__(self, reminder=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('编辑提醒')
        self.setMinimumWidth(520)
        self._reminder = normalize_reminder(reminder or new_reminder())
        self._build_ui()
        self._fill(self._reminder)

    # ---------- 界面 ----------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.title_le = QLineEdit()
        self.title_le.setPlaceholderText('例如：擦黑板')
        self.title_le.setMaxLength(60)
        form.addRow('标题：', self.title_le)

        self.note_le = QLineEdit()
        self.note_le.setPlaceholderText('可选，比如「投影也要擦」')
        self.note_le.setMaxLength(120)
        form.addRow('备注：', self.note_le)

        self.kind_cb = QComboBox()
        self.kind_cb.addItems(['每节课上课前', '每节课下课后', '自定义时刻'])
        self.kind_cb.currentIndexChanged.connect(self._on_kind_changed)
        form.addRow('触发方式：', self.kind_cb)

        # 上课前 / 下课后共用同一组控件：以前建了两个页面，属性被第二次
        # 创建覆盖，用户改的是可见页面、保存读的却是隐藏页面（N 永远是 0）。
        self.params = QStackedWidget()
        self.period_page = self._build_period_page()
        self.clock_page = self._build_clock_page()
        self.params.addWidget(self.period_page)
        self.params.addWidget(self.clock_page)
        form.addRow('', self.params)

        self.mode_cb = QComboBox()
        self.mode_cb.addItems(['自动消失', '必须勾掉'])
        self.mode_cb.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow('消失方式：', self.mode_cb)

        self.seconds_sb = QSpinBox()
        self.seconds_sb.setRange(3, 120)
        self.seconds_sb.setSuffix(' 秒')
        form.addRow('显示时长：', self.seconds_sb)

        self.unconfirmed_cb = QComboBox()
        self.unconfirmed_cb.addItems(['一直留着', '隔一会儿再提醒', '没勾也收起'])
        self.unconfirmed_cb.currentIndexChanged.connect(self._on_unconfirmed_changed)
        form.addRow('没勾掉时：', self.unconfirmed_cb)

        self.retry_sb = QSpinBox()
        self.retry_sb.setRange(1, 60)
        self.retry_sb.setSuffix(' 分钟后再提醒')
        form.addRow('', self.retry_sb)

        self.sound_cb = QComboBox()
        self.sound_cb.addItems(['跟随全局设置', '这条一定要响', '这条不响'])
        form.addRow('声音：', self.sound_cb)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _build_period_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)

        row = QHBoxLayout()
        self.offset_sb = QSpinBox()
        self.offset_sb.setRange(0, MAX_OFFSET_MINUTES)
        self.offset_sb.setSuffix(' 分钟')
        row.addWidget(QLabel('提前 / 延后：'))
        row.addWidget(self.offset_sb)
        row.addStretch(1)
        box.addLayout(row)

        self.all_periods_cb = Switch('全部节次')
        self.all_periods_cb.setChecked(True)
        self.all_periods_cb.toggled.connect(self._on_all_periods)
        box.addWidget(self.all_periods_cb)

        grid = QGridLayout()
        self.period_cbs = []
        for index in range(10):
            cb = ChoiceBox(f'第 {index + 1} 节')
            cb.setEnabled(False)
            self.period_cbs.append(cb)
            grid.addWidget(cb, index // 5, index % 5)
        box.addLayout(grid)
        return page

    def _build_clock_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)

        time_header = QHBoxLayout()
        time_header.addWidget(QLabel('提醒时间'), 1)
        self.add_time_btn = QPushButton('添加时间')
        self.add_time_btn.clicked.connect(self._add_time)
        time_header.addWidget(self.add_time_btn)
        box.addLayout(time_header)
        self.time_scroll = QScrollArea()
        self.time_scroll.setWidgetResizable(True)
        self.time_scroll.setFrameShape(QScrollArea.NoFrame)
        holder = QWidget()
        self.time_rows = QVBoxLayout(holder)
        self.time_rows.setContentsMargins(0, 0, 0, 0)
        self.time_rows.setSpacing(6)
        self.time_rows.setAlignment(Qt.AlignTop)
        self.time_scroll.setWidget(holder)
        box.addWidget(self.time_scroll)

        self.repeat_cb = QComboBox()
        self.repeat_cb.addItems(['每天', '仅工作日', '每周指定几天', '只这一次'])
        self.repeat_cb.currentIndexChanged.connect(self._on_repeat_changed)
        box.addWidget(self.repeat_cb)

        self.weekday_box = QWidget()
        weekday_row = QHBoxLayout(self.weekday_box)
        weekday_row.setContentsMargins(0, 0, 0, 0)
        self.weekday_cbs = []
        for index in range(1, 8):
            cb = ChoiceBox('一二三四五六日'[index - 1])
            self.weekday_cbs.append(cb)
            weekday_row.addWidget(cb)
        weekday_row.addStretch(1)
        box.addWidget(self.weekday_box)

        self.once_de = DateButton(QDate.currentDate())
        box.addWidget(self.once_de)
        return page

    def _add_time(self):
        picker = TimePicker(self.time_fields[-1].time(), '添加提醒时间', self)
        if picker.exec() == QDialog.Accepted:
            self._append_time(picker.time())
            self.time_scroll.ensureWidgetVisible(self.time_fields[-1])
        picker.deleteLater()

    def _append_time(self, time):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        field = ScheduleTimeEdit('提醒时间')
        field.setTime(time)
        line.addWidget(field, 1)
        remove = QPushButton('删除')
        remove.setProperty('danger', True)
        line.addWidget(remove)
        self.time_fields.append(field)
        self.remove_time_buttons.append(remove)
        self.time_rows.addWidget(row)

        def delete_time():
            self.time_fields.remove(field)
            self.remove_time_buttons.remove(remove)
            self.time_rows.removeWidget(row)
            row.hide()
            row.deleteLater()
            self._sync_times()

        remove.clicked.connect(delete_time)
        self._sync_times()

    def _sync_times(self):
        count = len(self.time_fields)
        for button in self.remove_time_buttons:
            button.setEnabled(count > 1)
        height = self.time_fields[0].parentWidget().sizeHint().height()
        self.time_scroll.setFixedHeight((height + 6) * min(3, count))

    # ---------- 数据 <-> 控件 ----------
    def _fill(self, reminder):
        self.title_le.setText(reminder['title'])
        self.note_le.setText(reminder['note'])
        trigger = reminder['trigger']
        kind = trigger['kind']
        self.kind_cb.setCurrentIndex(0 if kind == KIND_BEFORE
                                     else 1 if kind == KIND_AFTER else 2)
        self.offset_sb.setValue(int(trigger['offset_minutes']))

        periods = trigger.get('periods') or 'all'
        self.all_periods_cb.setChecked(periods == 'all')
        for index, cb in enumerate(self.period_cbs, 1):
            cb.setChecked(periods == 'all' or index in periods)

        self.time_fields = []
        self.remove_time_buttons = []
        for text in trigger.get('times') or ['07:30']:
            self._append_time(QTime.fromString(text, 'HH:mm'))
        repeat = trigger.get('repeat') or {}
        repeat_type = repeat.get('type') or REPEAT_DAILY
        self.repeat_cb.setCurrentIndex(
            {REPEAT_DAILY: 0, REPEAT_WEEKDAYS: 1,
             REPEAT_WEEKLY: 2, REPEAT_ONCE: 3}.get(repeat_type, 0))
        chosen = repeat.get('weekdays') or [1, 2, 3, 4, 5]
        for index, cb in enumerate(self.weekday_cbs, 1):
            cb.setChecked(index in chosen)
        moment = QDate.fromString(str(repeat.get('date') or ''),
                                  'yyyy-MM-dd')
        if moment.isValid():
            self.once_de.setDate(moment)

        dismiss = reminder['dismiss']
        self.mode_cb.setCurrentIndex(0 if dismiss['mode'] == MODE_AUTO else 1)
        self.seconds_sb.setValue(int(dismiss['seconds']))
        self.unconfirmed_cb.setCurrentIndex(
            {UNCONFIRMED_KEEP: 0, UNCONFIRMED_REPEAT: 1,
             UNCONFIRMED_DROP: 2}.get(dismiss['unconfirmed'], 0))
        self.retry_sb.setValue(int(dismiss['retry_minutes']))

        sound = reminder.get('sound')
        self.sound_cb.setCurrentIndex(
            0 if sound is None else (1 if sound else 2))

        self._on_kind_changed()
        self._on_mode_changed()
        self._on_unconfirmed_changed()
        self._on_repeat_changed()
        self._on_all_periods(self.all_periods_cb.isChecked())

    def _on_kind_changed(self):
        # combo 的 0/1 是上课前/下课后，共用 period_page；2 才是自定义时刻
        clock = self.kind_cb.currentIndex() == 2
        self.params.setCurrentWidget(
            self.clock_page if clock else self.period_page)

    def _on_all_periods(self, all_checked):
        for cb in self.period_cbs:
            cb.setEnabled(not all_checked)
        if all_checked:
            for cb in self.period_cbs:
                cb.setChecked(True)

    def _on_mode_changed(self):
        confirm = self.mode_cb.currentIndex() == 1
        self.unconfirmed_cb.setEnabled(confirm)
        self.retry_sb.setVisible(
            confirm and self.unconfirmed_cb.currentIndex() == 1)
        self.seconds_sb.setEnabled(True)

    def _on_unconfirmed_changed(self):
        confirm = self.mode_cb.currentIndex() == 1
        self.retry_sb.setVisible(
            confirm and self.unconfirmed_cb.currentIndex() == 1)

    def _on_repeat_changed(self):
        index = self.repeat_cb.currentIndex()
        self.weekday_box.setVisible(index == 2)
        self.once_de.setVisible(index == 3)

    # ---------- 校验 ----------
    def _on_ok(self):
        reminder = self._collect()
        if reminder is None:
            return
        self._reminder = reminder
        self.accept()

    def _collect(self):
        title = self.title_le.text().strip()
        if not title:
            QMessageBox.warning(self, '还没填标题', '提醒要有个标题，比如「擦黑板」。')
            return None

        kind_index = self.kind_cb.currentIndex()
        kind = (KIND_BEFORE, KIND_AFTER, KIND_CLOCK)[kind_index]

        times = []
        repeat = {'type': REPEAT_DAILY, 'weekdays': [], 'date': ''}
        if kind == KIND_CLOCK:
            times = list(dict.fromkeys(field.time().toString('HH:mm')
                                       for field in self.time_fields))
            repeat_type = (REPEAT_DAILY, REPEAT_WEEKDAYS,
                           REPEAT_WEEKLY, REPEAT_ONCE)[self.repeat_cb.currentIndex()]
            weekdays = [i for i, cb in enumerate(self.weekday_cbs, 1)
                        if cb.isChecked()]
            if repeat_type == REPEAT_WEEKLY and not weekdays:
                QMessageBox.warning(self, '还没选星期', '请至少勾一天。')
                return None
            repeat = {
                'type': repeat_type,
                'weekdays': weekdays,
                'date': self.once_de.date().toString('yyyy-MM-dd'),
            }

            # 一次性 + 时间已过：存下来也不会响，先问一句
            if repeat_type == REPEAT_ONCE:
                chosen = self.once_de.date().toPython()
                first = parse_hhmm(times[0])
                if first is not None:
                    moment = datetime.combine(chosen, first)
                    if moment <= datetime.now():
                        ans = QMessageBox.question(
                            self, '这个时间已经过了',
                            f'{moment:%m月%d日 %H:%M} 已经过了，保存后今天不会响。\n\n'
                            '选「是」回去改时间；选「否」仍然保存。',
                            QMessageBox.StandardButton.Yes
                            | QMessageBox.StandardButton.No)
                        if ans == QMessageBox.StandardButton.Yes:
                            return None

        periods = 'all'
        if not self.all_periods_cb.isChecked():
            periods = [i for i, cb in enumerate(self.period_cbs, 1)
                       if cb.isChecked()]
            if not periods:
                QMessageBox.warning(self, '还没选节次', '请至少勾一节，或者勾「全部节次」。')
                return None

        mode = MODE_AUTO if self.mode_cb.currentIndex() == 0 else MODE_CONFIRM
        unconfirmed = (UNCONFIRMED_KEEP, UNCONFIRMED_REPEAT,
                       UNCONFIRMED_DROP)[self.unconfirmed_cb.currentIndex()]

        payload = dict(self._reminder or {})
        payload.update({
            'title': title,
            'note': self.note_le.text().strip(),
            'trigger': {
                'kind': kind,
                'offset_minutes': self.offset_sb.value(),
                'periods': periods,
                'times': times,
                'repeat': repeat,
            },
            'dismiss': {
                'mode': mode,
                'seconds': self.seconds_sb.value(),
                'unconfirmed': unconfirmed,
                'retry_minutes': self.retry_sb.value(),
            },
            'sound': (None, True, False)[self.sound_cb.currentIndex()],
        })
        return normalize_reminder(payload)

    def result_reminder(self) -> dict:
        return self._reminder


# ============================================================
# 设置页签
# ============================================================
class ReminderSettingsWidget(SettingsWidgetBase):
    """提醒列表：增删改、上下移、全局开关。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._build_ui()
        self._load()

    # ---------- 界面 ----------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        self._filling = False          # 重建表格时屏蔽 itemChanged，避免误存

        top = QHBoxLayout()
        self.sound_cb = Switch('启用提示音')
        self.sound_cb.setToolTip('默认关闭；开启后到点会响一声')
        self.paused_cb = Switch('暂停全部提醒')
        self.paused_cb.setToolTip('考试、放假时用，暂停期间不弹卡片')
        top.addWidget(self.sound_cb)
        top.addWidget(self.paused_cb)
        top.addStretch(1)
        layout.addLayout(top)

        layout.addWidget(QLabel(
            '到点会在右下角弹一张卡片；跟随作息的时间取自「作息」页。'))

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['标题', '触发', '消失', '启用'])
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setItemDelegateForColumn(3, SwitchDelegate(self.table))
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.verticalHeader().setMinimumSectionSize(44)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _item: self._on_edit())
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.add_btn = QPushButton('新增…')
        self.edit_btn = QPushButton('编辑…')
        self.del_btn = QPushButton('删除')
        self.del_btn.setProperty('danger', True)
        self.up_btn = QPushButton('上移')
        self.down_btn = QPushButton('下移')
        for btn in (self.add_btn, self.edit_btn, self.del_btn,
                    self.up_btn, self.down_btn):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        self.reset_btn = QPushButton('重置')
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        buttons.addWidget(self.reset_btn)
        buttons.addWidget(self.save_btn)
        layout.addLayout(buttons)

        self.add_btn.clicked.connect(self._on_add)
        self.edit_btn.clicked.connect(self._on_edit)
        self.del_btn.clicked.connect(self._on_delete)
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn.clicked.connect(lambda: self._move(1))
        self.reset_btn.clicked.connect(self._load)
        self.save_btn.clicked.connect(self.save)

    # ---------- 数据 ----------
    def _load(self):
        cfg = load_user_settings()
        stored = cfg.get('reminders')
        self._items = normalize_all(
            stored if stored is not None else default_reminders())
        self.sound_cb.setChecked(bool(cfg.get('reminder_sound')))
        self.paused_cb.setChecked(bool(cfg.get('reminders_paused')))
        self._refresh_table()

    def save(self):
        for row, item in enumerate(self._items):
            cell = self.table.item(row, 3)
            if cell is not None:
                item['enabled'] = cell.checkState() == Qt.CheckState.Checked
        cfg = load_user_settings()
        cfg['reminders'] = self._items
        cfg['reminder_sound'] = self.sound_cb.isChecked()
        cfg['reminders_paused'] = self.paused_cb.isChecked()
        save_user_settings(cfg)
        self.changed.emit()
        notify_saved(self)

    def reset(self):
        self._load()

    # ---------- 列表 ----------
    def _refresh_table(self):
        self._filling = True
        try:
            table = self.table
            table.setRowCount(len(self._items))
            for row, item in enumerate(self._items):
                table.setItem(row, 0, QTableWidgetItem(item['title']))
                table.setItem(row, 1, QTableWidgetItem(describe_trigger(item)))
                table.setItem(row, 2, QTableWidgetItem(
                    describe_dismiss(item['dismiss'])))
                flag = QTableWidgetItem('')
                flag.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                              | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                flag.setCheckState(Qt.CheckState.Checked if item['enabled']
                                   else Qt.CheckState.Unchecked)
                table.setItem(row, 3, flag)
        finally:
            self._filling = False
        self._sync_buttons()

    def _on_item_changed(self, item):
        """勾/取消「启用」即时保存，不用再点保存按钮。"""
        if self._filling or item.column() != 3:
            return
        self._autosave()

    def _autosave(self):
        """增删改都即时落盘 —— 避免"改了内存但忘了点保存"。"""
        self.save()

    def _sync_buttons(self):
        has_rows = bool(self._items)
        for btn in (self.edit_btn, self.del_btn):
            btn.setEnabled(has_rows)
        row = self.table.currentRow()
        self.up_btn.setEnabled(has_rows and row > 0)
        self.down_btn.setEnabled(has_rows and 0 <= row < len(self._items) - 1)

    def _selected(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._items):
            return row
        return None

    # ---------- 操作 ----------
    def _on_add(self):
        if len(self._items) >= MAX_REMINDERS:
            QMessageBox.information(
                self, '太多了',
                f'最多 {MAX_REMINDERS} 条，清单一屏放不下。先删几条吧。')
            return
        dialog = ReminderEditor(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._items.append(dialog.result_reminder())
        self._refresh_table()
        self.table.selectRow(len(self._items) - 1)
        self._autosave()

    def _on_edit(self):
        row = self._selected()
        if row is None:
            return
        dialog = ReminderEditor(self._items[row], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._items[row] = dialog.result_reminder()
        self._refresh_table()
        self.table.selectRow(row)
        self._autosave()

    def _on_delete(self):
        row = self._selected()
        if row is None:
            return
        if QMessageBox.question(
                self, '删除提醒',
                f'确定删除「{self._items[row]["title"]}」？'
        ) != QMessageBox.StandardButton.Yes:
            return
        del self._items[row]
        self._refresh_table()
        self._autosave()

    def _move(self, delta):
        row = self._selected()
        if row is None:
            return
        target = row + delta
        if not 0 <= target < len(self._items):
            return
        self._items[row], self._items[target] = (
            self._items[target], self._items[row])
        self._refresh_table()
        self.table.selectRow(target)
        self._autosave()
