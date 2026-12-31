import os
from datetime import datetime
from collections import Counter
from functools import partial

from ui.component.number_input import NumberInput
from ui.component.date_picker import DateButton
from ui.component.switch import Switch, ChoiceBox, SwitchDelegate
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QScrollArea,
    QLabel, QLineEdit, QPushButton, QDoubleSpinBox, QCheckBox,
    QToolButton,
    QTextBrowser, QTabWidget, QMessageBox, QFileDialog, QApplication,
    QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem, QFrame,
    QAbstractItemView, QHeaderView, QComboBox, QSizePolicy, QTextEdit,
    QInputDialog, QColorDialog,
)
from PySide6.QtCore import Qt, QDate, Signal, QTimer, QSize
from PySide6.QtGui import QPixmap, QColor
from ui.component.settings_icons import navigation_icon
from pandas import DataFrame, read_csv
import pandas as pd

import bootstrap
from data.store import shared_store
from ui.component.dropable_table import (
    dragdropQTableView, QComboBoxDelegate, QNoDelegate,
)
from tools.PandasQModel import PandasQItemModel

from config import (
    FILE_DIR, ENCODING, wordday, today, str_date,
    load_user_settings, save_user_settings,
)
from ondutySpawn import (
    TIME_FORMAT,
    build_onduty_df, build_onduty_df_from_groups,
    read_names, read_groups, compute_stats, collect_cell_problems,
    next_workday, planned_dates, week_chunks, weekday_label,
    write_sample_name_csv, write_sample_group_csv, open_file_external,
)
from services.imports import read_table, write_template
from ui.component.touch import enable_touch_scroll
from ui.window.reminder_settings import ReminderSettingsWidget
from tools.SettingsWidgetBase import SettingsWidgetBase


def _current_version() -> str:
    """当前程序版本（打包版读同目录的 version.txt，源码运行显示 0.0.0-dev）。"""
    from services import updater
    return updater.current_version()


# ScheduleEditor 切到还没有数据的星期时，会用这个默认占位节次填满表格
# （见 ui/component/schedule_editor.py 的 _render）。作息页的未保存指纹
# 把"全是默认占位"的一天和"还没有数据"看成同一件事，否则只是点开某个
# 星期、编辑器补出默认节次，就会被误判成"改了没保存"。
_SCHEDULE_DEFAULT_SLOT = ('07:40', '08:20')


# ============================================================
# Tab 1：值日生生成（现有功能 + 直接编辑按钮）
# ============================================================
class OndutySpawnWidget(SettingsWidgetBase):
    config_saved = Signal()

    def __init__(self, parent=None, *, open_roster=None):
        super().__init__(parent)
        self._has_roster_page = open_roster is not None
        self._build_ui()
        if open_roster is not None:
            self.roster_btn.clicked.connect(open_roster)
        self.refresh_preview()

    # ---------- UI ----------
    def _build_ui(self):
        cfg = load_user_settings()
        layout = QVBoxLayout(self)
        self.layout_form = QFormLayout()

        # 起始日期可以是任意工作日；周末自动顺延到下一个周一
        default_start = next_workday(datetime.now().date())
        self.start_date_de = DateButton(
            QDate(default_start.year, default_start.month, default_start.day))
        self.start_date_de.setToolTip(
            '可以是周一到周五的任意一天；选到周末会自动从下个周一开始')
        self.layout_form.addRow('起始日期：', self.start_date_de)

        self.weeks_sb = NumberInput('生成周数', 1, 100, ' 周')
        self.weeks_sb.setValue(22)
        self.layout_form.addRow('周数：', self.weeks_sb)

        self.mode_cb = QComboBox()
        self.mode_cb.addItems(['名单顺序轮值', '分组表格轮值'])
        self.layout_form.addRow('生成模式：', self.mode_cb)

        # 名单模式
        self.name_row_widget = QWidget()
        name_row = QHBoxLayout(self.name_row_widget)
        name_row.setContentsMargins(0, 0, 0, 0)
        self.name_le = QLineEdit('')
        self.name_le.setPlaceholderText('留空则使用「名单」页已保存的名单')
        self.name_btn = QPushButton('...')
        self.name_btn.setMinimumWidth(40)
        self.name_btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.sample_btn = QPushButton('样板')
        self.sample_btn.setMinimumWidth(64)
        self.sample_btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        name_row.addWidget(self.name_le)
        name_row.addWidget(self.name_btn)
        name_row.addWidget(self.sample_btn)
        self.layout_form.addRow('名单文件：', self.name_row_widget)

        self.daily_sb = NumberInput('每天值日人数', 1, 20, ' 人/天')
        self.daily_sb.setValue(5)
        self.layout_form.addRow('每日人数：', self.daily_sb)

        # 分组模式
        self.group_row_widget = QWidget()
        group_row = QHBoxLayout(self.group_row_widget)
        group_row.setContentsMargins(0, 0, 0, 0)
        self.group_le = QLineEdit(FILE_DIR + '分组.csv')
        self.group_btn = QPushButton('...')
        self.group_btn.setMinimumWidth(40)
        self.group_btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.group_sample_btn = QPushButton('样板')
        self.group_sample_btn.setMinimumWidth(64)
        self.group_sample_btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        group_row.addWidget(self.group_le)
        group_row.addWidget(self.group_btn)
        group_row.addWidget(self.group_sample_btn)
        self.layout_form.addRow('分组文件：', self.group_row_widget)

        # 共享配置
        self.jobs_enum_le = QLineEdit(','.join(cfg['onduty_jobs']))
        self.layout_form.addRow('职务枚举：', self.jobs_enum_le)

        self.jobs_le = QLineEdit(','.join(cfg['onduty_daily_template']))
        self.layout_form.addRow('职务模板：', self.jobs_le)

        self.skip_weekend_cb = Switch('跳过周末（周一至周五）')
        self.skip_weekend_cb.setChecked(True)
        self.layout_form.addRow('', self.skip_weekend_cb)

        # 实时说明：从哪天开始、到哪天结束（选到周末时说明会顺延）
        self.start_hint = QLabel('')
        self.start_hint.setWordWrap(True)
        self.start_hint.setStyleSheet('color: #666666; font-size: 10pt;')
        self.layout_form.addRow('', self.start_hint)

        self.overwrite_cb = Switch('覆盖现有值日表')
        self.layout_form.addRow('', self.overwrite_cb)

        layout.addLayout(self.layout_form)

        # 高级选项
        self._build_adv_panel(layout)

        # 预览
        layout.addWidget(QLabel('预览（前两周 + 统计）：'))
        self.preview_tb = QTextBrowser()
        self.preview_tb.setMinimumHeight(160)
        layout.addWidget(self.preview_tb)

        self.empty_preview = QFrame()
        self.empty_preview.setObjectName('settingsSection')
        self.empty_preview.setMinimumHeight(160)
        empty = QVBoxLayout(self.empty_preview)
        empty.addStretch()
        hint = QLabel('还没有学生名单。添加或导入学生并保存后，返回这里查看预览。')
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignCenter)
        empty.addWidget(hint)
        self.roster_btn = QPushButton('前往名单')
        empty.addWidget(self.roster_btn, 0, Qt.AlignHCenter)
        empty.addStretch()
        layout.addWidget(self.empty_preview)

        # 操作按钮
        btn_row = QHBoxLayout()
        self.refresh_btn = QPushButton('刷新预览')
        self.spawn_btn = QPushButton('生成')
        self.spawn_btn.setProperty('primary', True)
        self.edit_btn = QPushButton('直接编辑未来值日')
        self.open_csv_btn = QPushButton('打开值日生表')
        for b in (self.refresh_btn, self.spawn_btn,
                  self.edit_btn, self.open_csv_btn):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        bottom_row = QHBoxLayout()
        self.reset_btn = QPushButton('重置配置')
        self.save_btn = QPushButton('保存配置')
        self.save_btn.setProperty('primary', True)
        bottom_row.addStretch(1)
        bottom_row.addWidget(self.reset_btn)
        bottom_row.addWidget(self.save_btn)
        layout.addLayout(bottom_row)

        # 连接
        self.mode_cb.currentIndexChanged.connect(self._on_mode_changed)
        self.name_btn.clicked.connect(self._choose_name)
        self.sample_btn.clicked.connect(self._write_sample)
        self.group_btn.clicked.connect(self._choose_group)
        self.group_sample_btn.clicked.connect(self._write_group_sample)
        self.refresh_btn.clicked.connect(self.refresh_preview)
        self.spawn_btn.clicked.connect(self.generate)
        self.edit_btn.clicked.connect(self._open_editor)
        self.open_csv_btn.clicked.connect(self._open_onduty_csv)
        self.reset_btn.clicked.connect(self.reset)
        self.save_btn.clicked.connect(self.save)
        self.start_date_de.dateChanged.connect(self._update_start_hint)
        self.weeks_sb.valueChanged.connect(self._update_start_hint)
        self.skip_weekend_cb.toggled.connect(self._update_start_hint)

        self._update_start_hint()
        self._on_mode_changed()
        self.mode_cb.currentIndexChanged.connect(self.refresh_preview)

    def _build_adv_panel(self, parent_layout):
        self.adv_btn = QToolButton()
        self.adv_btn.setText('▶ 高级选项')
        self.adv_btn.setCheckable(True)
        self.adv_btn.setChecked(False)
        self.adv_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.adv_btn.setStyleSheet(
            'QToolButton { border: none; font-weight: bold; padding: 4px 0; }')
        self.adv_btn.toggled.connect(self._toggle_advanced)
        parent_layout.addWidget(self.adv_btn)

        self.adv_panel = QWidget()
        adv = QFormLayout(self.adv_panel)
        adv.setContentsMargins(20, 4, 0, 4)

        self.offset_sb = NumberInput('起始偏移', 0, 9999)
        self.offset_sb.setValue(0)
        self.offset_sb.setToolTip(
            '名单模式：从第 N 位开始（0=首位）\n分组模式：从第 N 组开始')
        adv.addRow('起始偏移：', self.offset_sb)

        self.stride_sb = NumberInput('轮换步长', 1, 9999)
        self.stride_sb.setValue(1)
        self.stride_sb.setToolTip(
            '每次前进位数\n1=顺序；>1 可形成不同组合\n'
            '注意：若与人数不互质，可能有部分人永远轮不到（统计会预警）')
        adv.addRow('轮换步长：', self.stride_sb)

        self.shuffle_cb = Switch('生成前随机打乱（名单/组内顺序）')
        adv.addRow('', self.shuffle_cb)

        self.seed_sb = NumberInput('随机种子', 0, 999999)
        self.seed_sb.setValue(0)
        self.seed_sb.setToolTip('0 = 每次不同；填入固定值可复现结果')
        adv.addRow('随机种子：', self.seed_sb)

        adv.addRow(QLabel('跳过名单（每行一个，仅本次生成生效）：'))
        self.skip_te = QTextEdit()
        self.skip_te.setMaximumHeight(90)
        self.skip_te.setPlaceholderText('例如：\n张三\n李四')
        adv.addRow(self.skip_te)

        self.adv_panel.setVisible(False)
        parent_layout.addWidget(self.adv_panel)

    def _toggle_advanced(self, checked):
        self.adv_panel.setVisible(checked)
        self.adv_btn.setText(('▼' if checked else '▶') + ' 高级选项')

    def _set_row_visible(self, widget, visible):
        widget.setVisible(visible)
        lbl = self.layout_form.labelForField(widget)
        if lbl is not None:
            lbl.setVisible(visible)

    def _on_mode_changed(self):
        is_group = self.mode_cb.currentIndex() == 1
        self._set_row_visible(self.name_row_widget, not is_group)
        self._set_row_visible(self.daily_sb, not is_group)
        self._set_row_visible(self.group_row_widget, is_group)
        # 分组模式不需要每日人数、步长
        self.stride_sb.setEnabled(not is_group)

    # ---------- 选文件 / 样板 ----------
    def _choose_name(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择名单文件', FILE_DIR, 'CSV (*.csv)')
        if path:
            self.name_le.setText(path)
            self.refresh_preview()

    def _choose_group(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择分组文件', FILE_DIR,
            '表格 (*.csv *.xlsx);;CSV (*.csv);;Excel (*.xlsx)')
        if path:
            self.group_le.setText(path)
            self.refresh_preview()

    def _write_sample(self):
        default_path = FILE_DIR + '名单样板.csv'
        path, _ = QFileDialog.getSaveFileName(
            self, '保存样板名单', default_path, 'CSV (*.csv)')
        if not path:
            return
        try:
            write_sample_name_csv(path)
        except Exception as e:
            QMessageBox.warning(self, '保存失败', f'{e!r}')
            return
        QMessageBox.information(self, '完成', f'样板已保存到：\n{path}')

    def _write_group_sample(self):
        default_path = FILE_DIR + '分组样板.csv'
        path, _ = QFileDialog.getSaveFileName(
            self, '保存样板分组', default_path, 'CSV (*.csv)')
        if not path:
            return
        try:
            write_sample_group_csv(path)
        except Exception as e:
            QMessageBox.warning(self, '保存失败', f'{e!r}')
            return
        QMessageBox.information(self, '完成', f'样板已保存到：\n{path}')

    # ---------- 参数 / 数据 ----------
    def _read_params(self):
        start_date = self.start_date_de.date().toPython()
        start_dt = datetime.combine(start_date, datetime.min.time())
        weeks = self.weeks_sb.value()
        daily = self.daily_sb.value()
        skip_weekend = self.skip_weekend_cb.isChecked()
        name_path = self.name_le.text().strip()
        group_path = self.group_le.text().strip()
        jobs = [j.strip() for j in self.jobs_le.text().split(',') if j.strip()]
        mode = self.mode_cb.currentIndex()
        offset = self.offset_sb.value()
        stride = self.stride_sb.value()
        shuffle = self.shuffle_cb.isChecked()
        seed = self.seed_sb.value() or None
        skip_names = [s.strip() for s in self.skip_te.toPlainText().splitlines()
                      if s.strip()]
        return (start_dt, weeks, daily, skip_weekend,
                name_path, group_path, jobs, mode,
                offset, stride, shuffle, seed, skip_names)

    def _build_dataframe(self):
        (start_dt, weeks, daily, skip_weekend,
         name_path, group_path, jobs, mode,
         offset, stride, shuffle, seed, skip_names) = self._read_params()

        if mode == 0:
            if name_path:
                if not os.path.isfile(name_path):
                    raise FileNotFoundError(name_path)
                names = read_names(name_path)
            else:
                names = shared_store().load_names()['name'].tolist()
            df = build_onduty_df(
                start=start_dt, weeks=weeks, daily=daily,
                names=names, jobs=jobs, skip_weekend=skip_weekend,
                offset=offset, stride=stride,
                skip_names=skip_names, shuffle=shuffle, seed=seed,
            )
            parts = [f'名单模式（{len(names)} 人']
            if skip_names:
                parts.append(f'跳过 {len(skip_names)} 人')
            if offset:
                parts.append(f'起始偏移 {offset}')
            if stride > 1:
                parts.append(f'步长 {stride}')
            if shuffle:
                parts.append(f'随机打乱(seed={seed or "每次不同"})')
            parts.append('）')
            return df, ''.join(parts)
        else:
            if group_path.lower().endswith(('.xlsx', '.xlsm')):
                from core.onduty import read_groups_from_df
                groups = read_groups_from_df(read_table(group_path))
            else:
                groups = read_groups(group_path)
            df = build_onduty_df_from_groups(
                start=start_dt, weeks=weeks,
                groups=groups, jobs=jobs, skip_weekend=skip_weekend,
                offset=offset, skip_names=skip_names,
                shuffle=shuffle, seed=seed,
            )
            parts = [f'分组模式（{len(groups)} 组']
            if skip_names:
                parts.append(f'跳过 {len(skip_names)} 人')
            if offset:
                parts.append(f'起始组偏移 {offset}')
            if shuffle:
                parts.append(f'组内打乱(seed={seed or "每次不同"})')
            parts.append('）')
            return df, ''.join(parts)

    # ---------- 起始日期提示 ----------
    def _update_start_hint(self):
        """实时告诉用户：从哪天开始、到哪天结束；选到周末时说明会顺延。"""
        start = self.start_date_de.date().toPython()
        weeks = self.weeks_sb.value()
        skip = self.skip_weekend_cb.isChecked()

        real = next_workday(start) if skip else start
        dates = planned_dates(real, weeks, skip)
        if not dates:
            self.start_hint.setText('')
            return

        first, last = dates[0], dates[-1]
        if skip and real != start:
            head = (f'{start:%Y-%m-%d} 是{weekday_label(start)}，周末不排，'
                    f'从 {first:%Y-%m-%d}（{weekday_label(first)}）起')
        else:
            head = f'从 {first:%Y-%m-%d}（{weekday_label(first)}）起'

        if skip:
            body = f'连续 {len(dates)} 个工作日（{weeks} 周）'
        else:
            body = f'连续 {len(dates)} 天（{weeks} 周，含周末）'

        self.start_hint.setText(
            f'{head}{body}，到 {last:%Y-%m-%d}（{weekday_label(last)}）')

    # ---------- 预览 / 生成 ----------
    def _preview_error(self, error):
        source = '分组' if self.mode_cb.currentIndex() else '名单'
        if isinstance(error, FileNotFoundError):
            return f'找不到{source}文件，请重新选择文件。'
        if isinstance(error, PermissionError):
            return f'无法读取{source}文件，请检查文件权限或关闭占用它的程序。'
        if isinstance(error, ValueError):
            return {
                '名单为空': ('名单文件中没有学生，请检查文件内容。' if self.name_le.text().strip()
                         else '还没有学生名单。请在「名单」页添加或导入学生，保存后返回这里查看预览。'),
                '分组为空': '还没有可用的分组，请选择填写好的分组文件。',
                '职务列表为空': '请在职务模板中填写至少一个职务。',
                '跳过名单后无可安排人员': '所有人都被跳过了，请在高级选项中调整跳过名单。',
            }.get(str(error), f'请检查{source}文件格式和排班参数。')
        print(f'[settings] 值日排班失败: {error!r}')
        return '无法生成值日安排，请检查数据后重试。'

    def refresh_preview(self):
        self.empty_preview.hide()
        self.preview_tb.show()
        try:
            df, summary = self._build_dataframe()
        except Exception as e:
            self.preview_tb.setPlainText(self._preview_error(e))
            if (isinstance(e, ValueError) and str(e) == '名单为空'
                    and not self.name_le.text().strip() and self.mode_cb.currentIndex() == 0
                    and self._has_roster_page):
                self.preview_tb.hide()
                self.empty_preview.show()
            return

        # 按自然周分组显示：周三开始时不会被看成「排错了」
        days = []
        for col in df.columns:
            try:
                days.append(datetime.strptime(str(col), TIME_FORMAT).date())
            except ValueError:
                continue

        blocks = []
        shown = 0
        for index, (_monday, chunk) in enumerate(week_chunks(days), 1):
            if index > 2:
                break
            cols = [d.strftime(TIME_FORMAT) for d in chunk]
            sub = df[cols].copy()
            sub.columns = [weekday_label(d) for d in chunk]
            span = f'{chunk[0]:%m-%d} ~ {chunk[-1]:%m-%d}'
            blocks.append(
                f'第 {index} 周（{span}，{len(chunk)} 天）\n{sub.to_string()}')
            shown += len(chunk)

        preview = '\n\n'.join(blocks) if blocks else '（没有可预览的日期）'
        more = '' if shown >= len(days) else '（只列前两周）'

        # 统计与自检都需要职务词表/名单：职务里可能带空格，靠词表才切得准
        jobs_vocab = [j.strip() for j in self.jobs_le.text().split(',') if j.strip()]
        try:
            names_vocab = shared_store().load_names()['name'].tolist()
        except Exception:                       # noqa: BLE001
            names_vocab = []

        counter, n_days = compute_stats(df, jobs=jobs_vocab, names=names_vocab)
        stat_section = ''
        if counter:
            counts = list(counter.values())
            min_c, max_c = min(counts), max(counts)
            warnings = []
            if min_c == 0:
                warnings.append('有人 0 次值日（检查跳过/步长）')
            if max_c - min_c > 1:
                warnings.append(f'分布不均：最多 {max_c} 次、最少 {min_c} 次')
            # 预期次数 & 偏差
            expected = (n_days * df.shape[0]) / len(counter) if len(counter) else 0
            warn_str = ('  ⚠ ' + '；'.join(warnings)) if warnings else ''
            lines = '\n'.join(
                f'  {name}: {c} 次'
                for name, c in sorted(counter.items(), key=lambda x: -x[1])
            )
            stat_section = (
                f'\n\n值日统计（{len(counter)} 人，'
                f'平均 {expected:.1f} 次/人）{warn_str}\n{lines}')

        # 自检：列出与名单/职务词表对不上的单元格（多见于手改过的旧数据）
        problems = collect_cell_problems(df, jobs=jobs_vocab, names=names_vocab)
        problem_section = ''
        if problems:
            shown = problems[:5]
            lines = '\n'.join(
                f'  {col} 第{row + 1}行「{text}」：{msg}'
                for col, row, text, msg in shown)
            more = (f'\n  …… 另有 {len(problems) - len(shown)} 处'
                    if len(problems) > len(shown) else '')
            problem_section = (
                '\n\n⚠ 有单元格和名单/职务对不上（可能是手改过的），'
                f'共 {len(problems)} 处：\n{lines}{more}')

        self.preview_tb.setPlainText(
            f'{summary}\n'
            f'共 {n_days} 天 × {df.shape[0]} 人/天{more}\n\n'
            f'{preview}{stat_section}{problem_section}'
        )

    def generate(self):
        try:
            df, summary = self._build_dataframe()
        except Exception as e:
            QMessageBox.warning(self, '生成失败', self._preview_error(e))
            return

        store = shared_store()
        has_existing = len(store.load_onduty()) > 0
        if not self.overwrite_cb.isChecked() and has_existing:
            ans = QMessageBox.question(
                self, '覆盖值日表', '已有值日表，是否覆盖？',
                QMessageBox.Yes | QMessageBox.No)
            if ans != QMessageBox.Yes:
                return

        try:
            store.save_onduty(df)
        except Exception as e:
            QMessageBox.warning(self, '写入失败', f'{e!r}')
            return

        days = [str(c) for c in df.columns]
        span = f'{days[0]} ~ {days[-1]}' if days else '—'
        QMessageBox.information(
            self, '完成',
            f'{summary}\n已生成 {df.shape[1]} 天值日表\n{span}')
        self.changed.emit()
        notify_saved(self)

    # ---------- 文件打开 / 编辑器 ----------
    def _open_onduty_csv(self):
        path = FILE_DIR + '未来值日.csv'
        if not os.path.exists(path):
            QMessageBox.information(self, '提示', '未来值日.csv 尚未生成')
            return
        try:
            open_file_external(path)
        except Exception as e:
            QMessageBox.warning(self, '打开失败', f'{e!r}')

    def _open_editor(self):
        from ui.window.table_editor import TableEditor
        from ui.component.dropable_table import QDateEditDelegate
        from tools.PandasQModel import PandasQItemModel
        store = shared_store()
        try:
            df = store.load_onduty()
            if len(df) == 0:
                QMessageBox.information(self, '提示', '还没有值日表')
                return
            model = PandasQItemModel(data=df)
            # 高度按实际行数（+1 表头行）算，不再写死 6 行：6 人/天时能看到全部
            show_size = f'{df.shape[0] + 1}x5'
            editor = TableEditor(
                model, title='直接编辑未来值日', title_filter=QDateEditDelegate,
                savepath=FILE_DIR + '未来值日.csv', extraHeader=True,
                default_simple=False, show_size=show_size,
                on_save=store.save_onduty,
            )
            editor.exec()
        except Exception as e:
            QMessageBox.warning(self, '打开失败', f'{e!r}')
            return
        self.changed.emit()
        notify_saved(self)

    # ---------- 配置 ----------
    def reset(self):
        cfg = load_user_settings()
        self.jobs_enum_le.setText(','.join(cfg['onduty_jobs']))
        self.jobs_le.setText(','.join(cfg['onduty_daily_template']))
        # 高级选项
        self.offset_sb.setValue(0)
        self.stride_sb.setValue(1)
        self.shuffle_cb.setChecked(False)
        self.seed_sb.setValue(0)
        self.skip_te.clear()
        self.refresh_preview()

    def save(self):
        enum = [s.strip() for s in self.jobs_enum_le.text().split(',') if s.strip()]
        tpl = [s.strip() for s in self.jobs_le.text().split(',') if s.strip()]
        if not enum:
            QMessageBox.warning(self, '保存失败', '值日职务枚举不能为空')
            return
        if not tpl:
            QMessageBox.warning(self, '保存失败', '每日值日模板不能为空')
            return

        cfg = load_user_settings()
        cfg['onduty_jobs'] = enum
        cfg['onduty_daily_template'] = tpl
        save_user_settings(cfg)
        self.config_saved.emit()
        self.changed.emit()
        notify_saved(self)



# ============================================================
# Tab 2：名单
# ============================================================
class StudentListWidget(SettingsWidgetBase):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()
        self._load()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('学生名单（顺序即值日轮值顺序）'))
        self.listw = QListWidget()
        self.listw.setEditTriggers(QListWidget.DoubleClicked)
        layout.addWidget(self.listw, 1)

        btn_row = QHBoxLayout()
        self.add_btn = QPushButton('新增')
        self.del_btn = QPushButton('删除选中')
        self.del_btn.setProperty('danger', True)
        self.imp_btn = QPushButton('导入 CSV')
        self.reset_btn = QPushButton('重置')
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        for b in (self.add_btn, self.del_btn, self.imp_btn,
                  self.reset_btn, self.save_btn):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.add_btn.clicked.connect(self._on_add)
        self.del_btn.clicked.connect(self._on_del)
        self.imp_btn.clicked.connect(self._on_import)
        self.reset_btn.clicked.connect(self._load)
        self.save_btn.clicked.connect(self.save)

    def _load(self):
        try:
            source = getattr(self, 'cloud_store', None)
            names = source.names('students') if source else shared_store().load_names()['name'].tolist()
        except Exception as e:
            QMessageBox.warning(self, '读取失败', f'{e!r}')
            names = []
        self.listw.clear()
        self.listw.addItems([str(n) for n in names if str(n).strip()])

    def _on_add(self):
        it = QListWidgetItem('新学生')
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        self.listw.addItem(it)
        self.listw.setCurrentItem(it)
        self.listw.editItem(it)

    def _on_del(self):
        for it in self.listw.selectedItems():
            self.listw.takeItem(self.listw.row(it))

    def _on_import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '导入名单', FILE_DIR, 'CSV (*.csv)')
        if not path:
            return
        try:
            names = read_names(path)
        except Exception as e:
            QMessageBox.warning(self, '读取失败', f'{e!r}')
            return
        ans = QMessageBox.question(
            self, '覆盖名单',
            f'将覆盖当前 {self.listw.count()} 条记录，继续？',
            QMessageBox.Yes | QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        self.listw.clear()
        self.listw.addItems(names)

    def _collect(self) -> list:
        result = []
        for i in range(self.listw.count()):
            s = self.listw.item(i).text().strip()
            if s:
                result.append(s)
        return result

    def reset(self):
        self._load()

    def save(self):
        names = self._collect()
        if not names:
            QMessageBox.warning(self, '保存失败', '名单不能为空')
            return
        dups = [n for n, c in Counter(names).items() if c > 1]
        if dups:
            QMessageBox.warning(self, '保存失败', f'存在重名：{dups}')
            return

        if getattr(self, 'cloud_store', None):
            self.cloud_store.save_students(names)
            self.changed.emit()
            notify_saved(self)
            return
        store = shared_store()
        store.save_names(DataFrame({'name': names}))

        if len(store.load_onduty()) > 0:
            QMessageBox.information(
                self, '提示',
                '名单已保存。\n已有的值日表仍按旧名单轮值，'
                '如需重新生成，请到「值日生生成」Tab。')
        self.changed.emit()
        notify_saved(self)

class CourseComboBoxDelegate(QComboBoxDelegate):
    """课程单元格编辑器：可下拉选，也可直接输入非选项。"""
    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        editor.setInsertPolicy(QComboBox.NoInsert)
        if editor.lineEdit():
            editor.lineEdit().setPlaceholderText('选择或输入')
        editor.setMinimumHeight(36)
        editor.view().setMinimumWidth(180)
        return editor


# ============================================================
# Tab 3：课程 & 课表
# ============================================================
class CourseEditorWidget(SettingsWidgetBase):
    WEEKDAYS = ['周一', '周二', '周三', '周四', '周五']
    DEFAULT_ROWS = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = None
        self._build_ui()
        self._load()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        layout.addWidget(QLabel('课程单（课程名列表，用于下拉候选）'))
        self.course_list = QListWidget()
        self.course_list.setEditTriggers(QListWidget.DoubleClicked)
        layout.addWidget(self.course_list, 1)

        row = QHBoxLayout()
        self.add_course_btn = QPushButton('新增课程')
        self.del_course_btn = QPushButton('删除选中')
        self.del_course_btn.setProperty('danger', True)
        row.addWidget(self.add_course_btn)
        row.addWidget(self.del_course_btn)
        row.addStretch(1)
        layout.addLayout(row)

        layout.addWidget(QLabel('周模板课表（双击进入编辑，可拖拽交换）'))
        self.table_view = dragdropQTableView(self)
        layout.addWidget(self.table_view, 2)

        row2 = QHBoxLayout()
        self.add_row_btn = QPushButton('增加一节')
        self.del_row_btn = QPushButton('删除一节')
        self.del_row_btn.setProperty('danger', True)
        self.row_count_l = QLabel()
        self.import_btn = QPushButton('导入课表...')
        row2.addWidget(self.add_row_btn)
        row2.addWidget(self.del_row_btn)
        row2.addWidget(self.import_btn)
        row2.addStretch(1)
        row2.addWidget(self.row_count_l)
        layout.addLayout(row2)

        bottom = QHBoxLayout()
        self.reset_btn = QPushButton('重置')
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        bottom.addStretch(1)
        bottom.addWidget(self.reset_btn)
        bottom.addWidget(self.save_btn)
        layout.addLayout(bottom)

        self.add_course_btn.clicked.connect(self._on_add_course)
        self.del_course_btn.clicked.connect(self._on_del_course)
        self.add_row_btn.clicked.connect(self._add_row)
        self.del_row_btn.clicked.connect(self._del_row)
        self.reset_btn.clicked.connect(self._load)
        self.save_btn.clicked.connect(self.save)
        self.import_btn.clicked.connect(self._on_import_classlist)

    # ---------- 课程单 ----------
    def _on_add_course(self):
        it = QListWidgetItem('新课程')
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        self.course_list.addItem(it)
        self.course_list.setCurrentItem(it)
        self.course_list.editItem(it)

    def _on_del_course(self):
        for it in self.course_list.selectedItems():
            self.course_list.takeItem(self.course_list.row(it))

    def _get_courses(self):
        return [self.course_list.item(i).text().strip()
                for i in range(self.course_list.count())
                if self.course_list.item(i).text().strip()]

    WEEKDAY_ALIASES = {
        '周一': ['周一', '星期一', '一', 'mon', 'monday', '周1', '星期1', '1'],
        '周二': ['周二', '星期二', '二', 'tue', 'tuesday', '周2', '星期2', '2'],
        '周三': ['周三', '星期三', '三', 'wed', 'wednesday', '周3', '星期3', '3'],
        '周四': ['周四', '星期四', '四', 'thu', 'thursday', '周4', '星期4', '4'],
        '周五': ['周五', '星期五', '五', 'fri', 'friday', '周5', '星期5', '5'],
    }

    @classmethod
    def _normalize_weekday_columns(cls, df):
        """把任意表格规整为列名 周一~周五、共 5 列。无法识别时返回 None。

        做成类方法是为了让首次启动向导也能复用同一套列名识别规则。
        """
        col_map = {}
        for col in df.columns:
            key = str(col).strip().lower()
            for wd, aliases in cls.WEEKDAY_ALIASES.items():
                if wd in col_map:
                    continue
                if key in [a.lower() for a in aliases]:
                    col_map[wd] = col
                    break
        if len(col_map) == 5:
            out = DataFrame()
            for wd in cls.WEEKDAYS:
                out[wd] = df[col_map[wd]].tolist()
            return out
        if df.shape[1] >= 5:
            out = df.iloc[:, :5].copy()
            out.columns = cls.WEEKDAYS
            return out
        return None

    def _on_import_classlist(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '导入课表', FILE_DIR,
            '表格文件 (*.csv *.xlsx);;CSV (*.csv);;Excel (*.xlsx)')
        if not path:
            return

        try:
            if path.lower().endswith('.xlsx'):
                src = pd.read_excel(path)
            elif path.lower().endswith('.xls'):
                QMessageBox.warning(
                    self, '不支持的格式',
                    '旧版 .xls 需要额外组件。\n'
                    '请用 Excel 打开后「另存为」.xlsx 或 .csv 再导入。')
                return
            else:
                src = pd.read_csv(path)
        except ImportError:
            QMessageBox.warning(
                self, '缺少依赖',
                '读取 Excel 需要 openpyxl 组件。\n\n'
                '请在命令行执行：\n'
                '    python -m pip install openpyxl\n\n'
                '或把表格另存为 CSV 后再导入。')
            return
        except Exception as e:
            QMessageBox.warning(self, '读取失败', f'{e!r}')
            return

        normalized = self._normalize_weekday_columns(src)
        if normalized is None or len(normalized) == 0:
            QMessageBox.warning(
                self, '导入失败',
                '无法识别课表结构：需要 5 列（周一~周五）或至少 5 列数据')
            return

        n_rows = len(normalized)
        ans = QMessageBox.question(
            self, '确认导入',
            f'将导入 {n_rows} 行课表，覆盖当前编辑内容，继续？',
            QMessageBox.Yes | QMessageBox.No)
        if ans != QMessageBox.Yes:
            return

        # 规整：NaN → '', index 设为 第N节
        normalized.index = [f'第{i + 1}节' for i in range(n_rows)]
        normalized = normalized.where(pd.notna(normalized), None)

        # 询问是否把未知课程加入课程单
        existing = set(self._get_courses())
        new_courses = sorted({
            str(v).strip()
            for v in normalized.values.flatten()
            if pd.notna(v) and str(v).strip() and str(v).strip() not in existing
        })
        if new_courses:
            preview = '、'.join(new_courses[:10]) + ('…' if len(new_courses) > 10 else '')
            if getattr(self, 'cloud_store', None) and not self.course_list.isEnabled():
                QMessageBox.warning(self, '导入失败', f'请先让班主任在课程管理中添加：{preview}')
                return
            ans = QMessageBox.question(
                self, '发现新课程',
                f'课表中出现课程单没有的课程：\n{preview}\n\n是否加入课程单？',
                QMessageBox.Yes | QMessageBox.No)
            if ans == QMessageBox.Yes:
                for c in new_courses:
                    self.course_list.addItem(c)

        # 应用
        if len(self.WEEKDAYS) == 7:
            # 导入五天课表时保留已有周末安排。
            for day in self.WEEKDAYS[5:]:
                normalized[day] = self.model._df[day].reindex(normalized.index)
        self.model = PandasQItemModel(data=normalized)
        self.table_view.setModel(self.model)
        self._apply_touch_view()
        self._refresh_buttons()
        self._resize_later()

        QMessageBox.information(self, '完成',
                                f'已导入 {n_rows} 行课表，请点「保存」写回文件。')

    # ---------- 模型 ----------
    def _make_df(self, n_rows, src=None):
        index = [f'第{i + 1}节' for i in range(n_rows)]
        df = DataFrame(index=index, columns=self.WEEKDAYS)
        if src is not None:
            for i in range(min(n_rows, len(src))):
                for c in range(len(self.WEEKDAYS)):
                    v = src.iat[i, c] if c < src.shape[1] else None
                    df.iat[i, c] = v if pd.notna(v) else None
        return df

    def _apply_touch_view(self):
        tv = self.table_view
        tv.setAcceptDrops(True)
        tv.setDragEnabled(True)
        tv.setDragDropMode(QAbstractItemView.DragDrop)         # ← 问题1
        tv.setDefaultDropAction(Qt.MoveAction)
        tv.setSelectionMode(QAbstractItemView.SingleSelection) # ← 问题1
        tv.setEditTriggers(QAbstractItemView.DoubleClicked)    # ← 问题2
        tv.setTabKeyNavigation(False)

        tv.setTitleFilter(QNoDelegate)
        tv.setContentFilter(CourseComboBoxDelegate)
        tv.setupSelection(content_selections=self._get_courses())

        tv.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        tv.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

    def _resize_later(self):
        # 问题3：首开布局未刷新，等下一帧再算一次
        def _do():
            tv = self.table_view
            if tv.model() is not None:
                tv.resizeColumnsToContents()
                tv.resizeRowsToContents()
                tv.viewport().update()
        QTimer.singleShot(0, self, _do)

    def _refresh_buttons(self):
        n = self.model.rowCount() if self.model else 0
        self.row_count_l.setText(f'当前 {n} 节')

    # ---------- 加载 / 保存 ----------
    def _load(self):
        self.WEEKDAYS = type(self).WEEKDAYS + (['周六', '周日'] if getattr(self, 'cloud_store', None) else [])
        self.course_list.clear()
        store = getattr(self, 'cloud_store', None) or shared_store()
        try:
            cdf = store.load_courses()
            if len(cdf.columns):
                self.course_list.addItems(
                    [str(x) for x in cdf.iloc[:, 0] if pd.notna(x)])
        except Exception as e:
            QMessageBox.warning(self, '读取失败', f'课程单：{e!r}')

        n_rows = self.DEFAULT_ROWS
        src = None
        try:
            loaded = store.load_classlist()
            if len(loaded.columns):
                src = loaded.reindex(columns=self.WEEKDAYS)
                n_rows = max(1, len(src))
        except Exception as e:
            QMessageBox.warning(self, '读取失败', f'课表：{e!r}')
            src = None

        self.model = PandasQItemModel(data=self._make_df(n_rows, src))
        self.table_view.setModel(self.model)
        self._apply_touch_view()
        self._refresh_buttons()
        self._resize_later()

    def _add_row(self):
        if self.model is None:
            return
        n = self.model._df.shape[0]
        new_row = DataFrame([[''] * len(self.WEEKDAYS)],
                            columns=self.WEEKDAYS,
                            index=[f'第{n + 1}节'])
        self.model.concat([new_row])
        self._refresh_buttons()
        self._resize_later()

    def _del_row(self):
        if self.model is None:
            return
        df = self.model._df
        if df.shape[0] <= 1:
            return
        self.model.beginResetModel()
        try:
            self.model._bind_df(df.iloc[:-1])
        finally:
            self.model.endResetModel()
        self._refresh_buttons()
        self._resize_later()

    def reset(self):
        self._load()

    def save(self):
        courses = self._get_courses()
        if getattr(self, 'cloud_store', None):
            self.cloud_store.save_courses(courses, self.model._df.reindex(columns=self.WEEKDAYS))
            self.changed.emit()
            notify_saved(self)
            return
        store = shared_store()
        store.save_courses(DataFrame({'课程': courses}))

        if self.model is None:
            return
        df = self.model._df.reindex(columns=self.WEEKDAYS)
        store.save_classlist(df)

        if store.has_classlist_override(today.date()) and wordday in df.columns:
            ans = QMessageBox.question(
                self, '覆盖临时课表',
                f'今天（{str_date}）已有临时课表，是否按新模板覆盖？',
                QMessageBox.Yes | QMessageBox.No)
            if ans == QMessageBox.Yes:
                store.save_classlist_override(
                    today.date(), [str(v) for v in df[wordday].tolist()])

        self.changed.emit()
        notify_saved(self)

    def _on_add_course(self):
            it = QListWidgetItem('新课程')
            it.setFlags(it.flags() | Qt.ItemIsEditable)
            self.course_list.addItem(it)
            self.course_list.setCurrentItem(it)
            self.course_list.editItem(it)
    
    def _on_del_course(self):
        for it in self.course_list.selectedItems():
            self.course_list.takeItem(self.course_list.row(it))


# ============================================================
# Tab 4/5：外部对话框入口
# ============================================================
class ExternalToolTab(QWidget):
    clicked = Signal()

    def __init__(self, title, desc, btn_text, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addStretch(1)
        t = QLabel(title)
        t.setStyleSheet('font-size: 16pt; font-weight: bold;')
        t.setAlignment(Qt.AlignCenter)
        layout.addWidget(t)
        d = QLabel(desc)
        d.setAlignment(Qt.AlignCenter)
        layout.addWidget(d)
        btn = QPushButton(btn_text)
        btn.setMinimumWidth(220)
        btn.clicked.connect(self.clicked)
        layout.addWidget(btn, alignment=Qt.AlignCenter)
        layout.addStretch(1)


# ============================================================
# Tab 6：通用
# ============================================================
class GeneralWidget(SettingsWidgetBase):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()
        self._load()

    def _build_ui(self):
        sections = QVBoxLayout(self)
        sections.setSpacing(16)

        def section(title, *, danger=False):
            frame = QFrame()
            frame.setObjectName('settingsSection')
            form = QFormLayout(frame)
            form.setContentsMargins(20, 16, 20, 18)
            form.setVerticalSpacing(12)
            form.setHorizontalSpacing(16)
            heading = QLabel(title)
            heading.setObjectName('dangerTitle' if danger else 'sectionTitle')
            form.addRow(heading)
            sections.addWidget(frame)
            return form

        layout = section('班级信息')
        self.identity_section = layout.parentWidget()
        self.full_le = QLineEdit()
        self.school_le = QLineEdit()
        layout.addRow('班级名：', self.full_le)
        layout.addRow('学校名称：', self.school_le)

        # 主题色
        self._theme_pending = None
        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        self.theme_btn = QPushButton('选择颜色…')
        self.theme_btn.clicked.connect(self._choose_theme)
        self.theme_reset_btn = QPushButton('恢复默认')
        self.theme_reset_btn.clicked.connect(self._reset_theme)
        theme_row.addWidget(self.theme_btn)
        theme_row.addWidget(self.theme_reset_btn)
        theme_row.addStretch(1)
        layout.addRow('主题色：', theme_row)

        # 学校图标（显示在侧栏底部）
        self._logo_pending = None      # 待保存的新图路径
        self._logo_reset = False        # 是否要恢复默认
        logo_row = QHBoxLayout()
        self.logo_preview = QLabel()
        self.logo_preview.setFixedSize(88, 88)
        self.logo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo_preview.setStyleSheet(
            'border: 1px solid #E3E5E8; border-radius: 6px;')
        logo_row.addWidget(self.logo_preview)
        logo_col = QVBoxLayout()
        logo_col.setSpacing(8)
        self.logo_btn = QPushButton('选择图片…')
        self.logo_btn.clicked.connect(self._choose_logo)
        self.logo_reset_btn = QPushButton('恢复默认')
        self.logo_reset_btn.clicked.connect(self._reset_logo)
        logo_col.addWidget(self.logo_btn)
        logo_col.addWidget(self.logo_reset_btn)
        logo_row.addLayout(logo_col)
        logo_row.addStretch(1)
        layout.addRow('学校图标：', logo_row)

        layout = section('启动与显示')
        self.startup_display = QComboBox()
        self.startup_display.addItem('全屏启动', 'fullscreen')
        self.startup_display.addItem('最大化启动', 'maximized')
        self.startup_display.addItem('记住上次状态', 'remember')
        layout.addRow('启动显示：', self.startup_display)
        self.desktop_bar_cb = Switch('收起主页后常驻顶栏（关闭后使用悬浮条）')
        layout.addRow('', self.desktop_bar_cb)

        btn_row = QHBoxLayout()
        self.reset_btn = QPushButton('重置')
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        btn_row.addStretch(1)
        btn_row.addWidget(self.reset_btn)
        btn_row.addWidget(self.save_btn)
        sections.addLayout(btn_row)

        self.reset_btn.clicked.connect(self._load)
        self.save_btn.clicked.connect(self.save)

        # ---------- 更新 ----------
        layout = section('更新')
        self.auto_update_cb = Switch('启动时自动检查更新（每天最多一次）')
        self.auto_update_cb.setToolTip(
            '只向 GitHub 查询最新版本号；不上传班级数据，也不在后台自动安装')
        layout.addRow('', self.auto_update_cb)

        update_row = QHBoxLayout()
        self.version_l = QLabel(f'当前版本 {_current_version()}')
        self.version_l.setStyleSheet('color: #666666; font-size: 10pt;')
        self.update_btn = QPushButton('检查更新…')
        self.update_btn.clicked.connect(self._on_check_update)
        self._update_checker = None
        update_row.addWidget(self.version_l)
        update_row.addWidget(self.update_btn)
        update_row.addStretch(1)
        layout.addRow('', update_row)

        layout = section('工具与维护')
        layout.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.console_btn = QPushButton('打开调试控制台（开发用）…')
        self.console_btn.clicked.connect(self._on_open_console)
        layout.addRow('', self.console_btn)

        self.quit_btn = QPushButton('退出程序')
        self.quit_btn.clicked.connect(self._on_quit)
        layout.addRow('', self.quit_btn)

        self.template_btn = QPushButton('下载导入模板（Excel）…')
        self.template_btn.clicked.connect(self._on_template)
        layout.addRow('导入模板', self.template_btn)

        self.rerun_btn = QPushButton('重新运行设置向导（保留现有数据）…')
        self.rerun_btn.clicked.connect(self._on_rerun_wizard)
        layout.addRow('', self.rerun_btn)

        layout = section('危险操作', danger=True)
        layout.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        danger_desc = QLabel(
            '删除本机保存的班级数据（名单、课表、值日、消息与照片、倒计时、班级名称），'
            '然后重新进入首次使用向导。\n'
            '应用链接与存储方式会保留。\n'
            '删除前会自动备份到数据目录下的 backup\\ 里。')
        danger_desc.setWordWrap(True)
        danger_desc.setStyleSheet('font-size: 10pt; color: #666666;')
        layout.addRow(danger_desc)

        self.wipe_btn = QPushButton('删除全部数据，重新开始首次使用向导…')
        self.wipe_btn.setStyleSheet(
            'background-color: #ffffff; color: #C62828; border: 1px solid #C62828;'
            'border-radius: 6px; padding: 6px 16px; font-size: 11pt;')
        layout.addRow(self.wipe_btn)
        sections.addStretch(1)
        self.wipe_btn.clicked.connect(self._on_wipe_all)

    def _on_open_console(self):
        """以带控制台的方式重启一份进程，方便看 print 输出。"""
        import subprocess
        import sys

        import config
        main_py = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), 'main.py')
        try:
            subprocess.Popen(
                ['cmd', '/c', 'start', '班级管理系统（调试）',
                 sys.executable, main_py],
                cwd=os.path.dirname(main_py),
            )
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, '打开失败', f'{e!r}')
            return
        QMessageBox.information(
            self, '已打开',
            '已在新窗口启动一份带控制台的程序。\n本窗口可以关掉了。')

    def _on_quit(self):
        main = self.parent()
        if hasattr(main, 'quit_app'):
            main.quit_app()
        else:
            from PySide6.QtWidgets import QApplication
            QApplication.instance().quit()

    # ---------- 检查更新 ----------
    def _on_check_update(self):
        """手动检查更新：有新版本就打开更新窗口，否则提示已是最新。"""
        from core.release import is_newer
        from services import updater
        from ui.window.update_dialog import UpdateChecker, UpdateDialog

        if self._update_checker is not None:
            return

        self.update_btn.setEnabled(False)
        self.update_btn.setText('正在检查…')
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

        checker = UpdateChecker(self)

        def restore():
            QApplication.restoreOverrideCursor()
            self.update_btn.setEnabled(True)
            self.update_btn.setText('检查更新…')
            # 延后一拍再放掉引用：当前还在它自己的信号里，立刻置空会让对象被回收
            QTimer.singleShot(0, lambda: setattr(self, '_update_checker', None))

        def on_found(release, current):
            restore()
            if release.get('prerelease') or not is_newer(release.get('version'), current):
                QMessageBox.information(
                    self, '检查更新', f'已经是最新版本（{current}）。')
                return
            dlg = UpdateDialog(release, current, self,
                               can_auto_install=updater.is_installed_build())
            dlg.exec()

        def on_failed(message):
            restore()
            QMessageBox.warning(
                self, '检查更新失败',
                f'{message}\n\n可以稍后再试，或到发布页手动下载安装包。')

        checker.found.connect(on_found)
        checker.failed.connect(on_failed)
        self._update_checker = checker
        checker.start()

    # ---------- 导入模板 / 重跑向导 ----------
    def _on_template(self):
        default_path = FILE_DIR + '导入模板.xlsx'
        path, _ = QFileDialog.getSaveFileName(
            self, '保存导入模板', default_path, 'Excel (*.xlsx)')
        if not path:
            return
        try:
            write_template(path)
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, '保存失败', f'{e!r}')
            return
        try:
            open_file_external(path)
        except Exception:                       # noqa: BLE001
            pass

    def _ask_keep(self):
        """勾选这次要**保留**的内容；没勾的会以空白形式进入向导。"""
        dlg = QDialog(self)
        dlg.setWindowTitle('重新运行设置向导')
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel('勾选要保留的现有内容；没勾的部分会在向导里清空重填。\n'
                             '开始前仍会自动备份。'))
        boxes = {}
        for key, text in (
            ('info', '班级信息（校名、班级名）'),
            ('roster', '学生名单'),
            ('classlist', '课程表'),
            ('schedule', '作息时间'),
        ):
            cb = ChoiceBox(text)
            cb.setChecked(True)
            lay.addWidget(cb)
            boxes[key] = cb
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if not dlg.exec():
            return None
        return {k for k, cb in boxes.items() if cb.isChecked()}

    def _on_rerun_wizard(self):
        keep = self._ask_keep()
        if keep is None:
            return
        try:
            backup = bootstrap.backup_all()
        except Exception as e:                  # noqa: BLE001
            QMessageBox.critical(self, '备份失败', f'{e}')
            return
        from ui.window.setup_wizard import SetupWizard
        wizard = SetupWizard(self, prefill=True, keep=keep)
        if not wizard.exec():
            return
        parent = self.parent()
        if hasattr(parent, 'reload_data'):
            parent.reload_data()
        QMessageBox.information(
            self, '已完成', f'设置已更新。\n备份：{backup}')

    # ---------- 危险操作：三重确认 ----------
    def _on_wipe_all(self):
        from services.diag import log

        log('wipe', 'clicked')
        cfg = load_user_settings()
        class_name = cfg.get('class_full_name', '')

        # 第 1 重：说清楚删什么、留什么
        ans = QMessageBox.question(
            self, '删除全部数据',
            '将删除的内容：\n'
            '    · 学生名单、课程表、值日表\n'
            '    · 消息正文与班级照片\n'
            '    · 倒计时、班级名称等设置\n\n'
            '会保留：应用链接（这台电脑的配置）与存储方式。\n'
            '会先自动备份到数据目录的 backup\\ 下。\n\n'
            '删除完成后程序会退出，需要你手动重新打开，才会进入首次使用向导。\n\n'
            '确定继续吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return

        # 第 2 重：手打班级名
        text, ok = QInputDialog.getText(
            self, '确认删除',
            f'请输入当前班级名以确认：\n（{class_name}）')
        if not ok:
            return
        if text.strip() != class_name:
            QMessageBox.warning(self, '已取消', '输入的班级名不匹配，未做任何改动。')
            return

        # 第 3 重：最终确认
        ans = QMessageBox.question(
            self, '最后确认',
            '这是最后一次确认。\n\n'
            '删除后程序会立即退出，你需要手动重新打开，'
            '然后会进入「首次使用设置」向导。\n\n'
            '确定要删除全部数据吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return

        try:
            log('wipe', 'backup start')
            backup = bootstrap.backup_all()
            log('wipe', f'backup done {backup}')
            bootstrap.reset_all(keep_messages=False)
            log('wipe', 'reset done')
        except Exception as e:
            log('wipe', f'failed: {e!r}')
            QMessageBox.critical(self, '删除失败', f'{e}')
            return

        QMessageBox.information(
            self, '已完成',
            f'数据已清空，备份保存在：\n{backup}\n\n'
            '请手动重新打开程序，届时会进入首次使用设置向导。')

        node = self
        for _ in range(8):
            node = node.parent() if node is not None else None
            if node is None:
                break
            if hasattr(node, 'quit_app'):
                node.quit_app()                 # 真正退出，不被 closeEvent 拦成最小化
                return
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _paint_theme_btn(self, color: str):
        from ui.tokens import contrast_ink
        self.theme_btn.setText(color.upper())
        self.theme_btn.setStyleSheet(
            f'QPushButton {{ background-color: {color}; color: {contrast_ink(color)};'
            f' border: none; border-radius: 4px; padding: 4px 14px; }}')

    def _choose_theme(self):
        current = QColor(self._theme_pending or load_user_settings().get('theme_color', '#9B0D14'))
        color = QColorDialog.getColor(current, self, '选择主题色')
        if not color.isValid():
            return
        self._theme_pending = color.name().upper()
        self._paint_theme_btn(self._theme_pending)

    def _reset_theme(self):
        self._theme_pending = '#9B0D14'
        self._paint_theme_btn(self._theme_pending)

    def _choose_logo(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择学校图标', '', '图片 (*.png *.jpg *.jpeg *.bmp)')
        if not path:
            return
        self._logo_pending = path
        self._logo_reset = False
        pix = QPixmap(path)
        if not pix.isNull():
            self.logo_preview.setPixmap(pix.scaled(
                84, 84, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

    def _reset_logo(self):
        self._logo_pending = None
        self._logo_reset = True
        self.logo_preview.setPixmap(self._scaled_default_logo())

    def _scaled_default_logo(self):
        from config import RESOURCE_DIR
        pix = QPixmap(RESOURCE_DIR + 'logo.png')
        return pix.scaled(84, 84, Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)

    def _load(self):
        cfg = load_user_settings()
        self.auto_update_cb.setChecked(bool(cfg.get('auto_check_update', True)))
        mode = self.startup_display.findData(cfg.get('startup_display', 'fullscreen'))
        self.startup_display.setCurrentIndex(max(0, mode))
        self.desktop_bar_cb.setChecked(bool(cfg.get('desktop_bar', True)))

        self.load_identity(getattr(self, 'identity_cloud', None))

    def load_identity(self, cloud):
        self.identity_cloud = cloud
        cfg = cloud.settings if cloud else load_user_settings()
        self.full_le.setText(cfg['class_full_name'])
        self.school_le.setText(cfg['school_name'])
        self._theme_pending = None
        self._paint_theme_btn(cfg.get('theme_color', '#9B0D14'))

        from config import school_logo_path
        self._logo_pending = None
        self._logo_reset = False
        pix = cloud.logo if cloud else QPixmap(school_logo_path())
        if pix.isNull():
            pix = self._scaled_default_logo()
        else:
            pix = pix.scaled(84, 84, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        self.logo_preview.setPixmap(pix)

    def reset(self):
        self._load()

    def save(self):
        # read-modify-write，避免覆盖其它 Tab 的字段（countdowns / onduty_* 等）
        cfg = load_user_settings()
        if not self.identity_cloud:
            name = self.full_le.text().strip()
            if not name:
                QMessageBox.warning(self, '保存失败', '请填写班级名')
                return
            cfg['class_full_name'] = name
            cfg['school_name'] = self.school_le.text().strip()
        cfg['auto_check_update'] = self.auto_update_cb.isChecked()
        cfg['startup_display'] = self.startup_display.currentData()
        cfg['desktop_bar'] = self.desktop_bar_cb.isChecked()
        if self._theme_pending:
            cfg['theme_color'] = self._theme_pending
        save_user_settings(cfg)

        try:
            from config import reset_school_logo, save_school_logo
            if self._logo_pending:
                save_school_logo(self._logo_pending)
                self._logo_pending = None
            elif self._logo_reset:
                reset_school_logo()
                self._logo_reset = False
        except Exception as e:                  # noqa: BLE001
            QMessageBox.warning(self, '图标保存失败', f'{e}')

        self.changed.emit()
        notify_saved(self)

        node = self
        for _ in range(8):
            node = node.parent() if node is not None else None
            if node is None:
                break
            if hasattr(node, 'refresh_logo'):
                if hasattr(node, 'apply_theme'):
                    node.apply_theme()
                node.refresh_logo()
                break



# ============================================================
# Tab 7：倒计时编辑
# ============================================================
def notify_saved(widget, text: str = '已保存'):
    """沿父链找到设置窗口，在底部闪一条「已保存」。"""
    node = widget
    for _ in range(8):
        if node is None:
            break
        if hasattr(node, 'show_saved'):
            node.show_saved(text)
            return
        node = node.parent()


class AppLinkWidget(SettingsWidgetBase):
    """应用链接：直接在这里增删改，保存后主界面图标刷新。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('主界面右下角显示的应用图标；名称可用中文，'
                                '路径支持 .exe / .lnk / 文件夹。'))

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(['名称', '路径'])
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.add_btn = QPushButton('添加应用…')
        self.add_btn.clicked.connect(self._on_add)
        self.del_btn = QPushButton('删除选中')
        self.del_btn.setProperty('danger', True)
        self.del_btn.clicked.connect(self._on_delete)
        self.up_btn = QPushButton('上移')
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn = QPushButton('下移')
        self.down_btn.clicked.connect(lambda: self._move(1))
        for b in (self.add_btn, self.del_btn, self.up_btn, self.down_btn):
            b.setMinimumHeight(36)
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        self.save_btn.setMinimumHeight(36)
        self.save_btn.clicked.connect(self.save)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)

        self._load()

    # ---------- 数据 ----------
    def _load(self):
        try:
            df = shared_store().load_apps()
        except Exception as e:                  # noqa: BLE001
            print(f'[apps] 读取失败: {e!r}')
            return
        self.table.setRowCount(0)
        for _, row in df.iterrows():
            self._append_row(str(row.iloc[0]), str(row.iloc[1]))

    def _append_row(self, name: str, path: str):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(name))
        self.table.setItem(r, 1, QTableWidgetItem(path))

    def _on_add(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, '选择应用', '', '程序 (*.exe *.lnk *.bat);;所有文件 (*)')
        if not paths:
            return
        for path in paths:
            name = os.path.splitext(os.path.basename(path))[0]
            self._append_row(name, path)

    def _on_delete(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()},
                      reverse=True)
        for r in rows:
            self.table.removeRow(r)

    def _move(self, delta: int):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if len(rows) != 1:
            return
        r = rows[0]
        target = r + delta
        if not (0 <= target < self.table.rowCount()):
            return
        values = [self.table.item(r, c).text() if self.table.item(r, c) else ''
                  for c in range(2)]
        self.table.removeRow(r)
        self.table.insertRow(target)
        for c, v in enumerate(values):
            self.table.setItem(target, c, QTableWidgetItem(v))
        self.table.selectRow(target)

    def reset(self):
        self._load()

    def save(self):
        rows = []
        for r in range(self.table.rowCount()):
            name = self.table.item(r, 0).text().strip() if self.table.item(r, 0) else ''
            path = self.table.item(r, 1).text().strip() if self.table.item(r, 1) else ''
            if name and path:
                rows.append((name, path))

        from pandas import DataFrame
        from data.store import APPS_COLUMNS

        shared_store().save_apps(DataFrame(rows, columns=APPS_COLUMNS))
        self.changed.emit()
        notify_saved(self)

        node = self
        for _ in range(8):
            node = node.parent() if node is not None else None
            if node is None:
                break
            if hasattr(node, 'refresh_apps'):
                node.refresh_apps()
                break


class ScheduleWidget(SettingsWidgetBase):
    """作息时间：五个工作日各自可调，与向导共用 ScheduleEditor。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        from ui.component.schedule_editor import ScheduleEditor

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('选择星期，点击时间后滑动选择小时和分钟。'))
        self.editor = ScheduleEditor()
        layout.addWidget(self.editor, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        self.save_btn.setMinimumHeight(36)
        self.save_btn.clicked.connect(self.save)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)
        self._load()

    def _load(self):
        try:
            store = getattr(self, 'cloud_store', None) or shared_store()
            self.editor.set_weekends(bool(getattr(self, 'cloud_store', None)))
            times = store.load_lesson_times()
            # 节数跟课程表对齐
            if getattr(self, 'cloud_store', None):
                times = {d: times.get(d) or [('00:00', '00:00')] for d in range(1, 8)}
                rows = 0
            else:
                rows = len(store.load_classlist())
            self.editor.set_times(times, replace=True)
            if rows > 0:
                self.editor.set_row_count(rows)
        except Exception as e:                  # noqa: BLE001
            print(f'[settings] 读取作息失败: {e!r}')
            return False
        return True

    def reset(self):
        return self._load()

    def save(self):
        if getattr(self, 'cloud_store', None):
            self.cloud_store.save_times(self.editor.collect())
            self.changed.emit()
            notify_saved(self)
            return
        shared_store().save_lesson_times(self.editor.collect())
        self.changed.emit()
        notify_saved(self)


class CountdownWidget(SettingsWidgetBase):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()
        self._load()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        self.enabled_cb = Switch('显示倒计时')
        layout.addWidget(self.enabled_cb)
        self.hint = QLabel()
        self.enabled_cb.toggled.connect(self._update_hint)
        layout.addWidget(self.hint)

        self.table = QTableWidget(0, 3)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemSelectionChanged.connect(self._highlight_dates)
        self.table.setHorizontalHeaderLabels(['名称', '日期（点击选择）', '启用'])
        self.table.setItemDelegateForColumn(2, SwitchDelegate(self.table))
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.verticalHeader().setMinimumSectionSize(44)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.add_btn = QPushButton('新增')
        self.del_btn = QPushButton('删除选中')
        self.del_btn.setProperty('danger', True)
        self.up_btn = QPushButton('上移')
        self.down_btn = QPushButton('下移')
        for b in (self.add_btn, self.del_btn, self.up_btn, self.down_btn):
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)

        bottom = QHBoxLayout()
        self.reset_btn = QPushButton('重置')
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        bottom.addStretch(1)
        bottom.addWidget(self.reset_btn)
        bottom.addWidget(self.save_btn)
        layout.addLayout(bottom)

        self.add_btn.clicked.connect(self._on_add)
        self.del_btn.clicked.connect(self._on_del)
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn.clicked.connect(lambda: self._move(1))
        self.reset_btn.clicked.connect(self._load)
        self.save_btn.clicked.connect(self.save)

    MAX_COUNTDOWNS = 3

    def _update_hint(self, enabled):
        self.hint.setText('按列表顺序显示已开启的倒计时。' if enabled else
                          '已关闭全部倒计时。重新打开后，将按下方开关恢复显示。')

    def _highlight_dates(self):
        # 日期按钮覆盖单元格，选中状态跟随所在行，不能只看键盘焦点。
        for row in range(self.table.rowCount()):
            button = self.table.cellWidget(row, 1)
            if button is not None:
                selected = self.table.selectionModel().isRowSelected(row)
                if button.property('rowSelected') != selected:
                    button.setProperty('rowSelected', selected)
                    button.style().unpolish(button)
                    button.style().polish(button)
                    button.update()

    def _set_date(self, row, text):
        item = QTableWidgetItem(text)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        self.table.setItem(row, 1, item)
        button = DateButton(QDate.fromString(text, Qt.ISODate))
        if not button.date().isValid():
            button.setText('选择日期')
        button.pressed.connect(lambda: self.table.selectRow(item.row()))
        button.dateChanged.connect(lambda date: item.setText(date.toString(Qt.ISODate)))
        self.table.setCellWidget(row, 1, button)

    def _set_enabled(self, row, enabled):
        flag = QTableWidgetItem()
        flag.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        flag.setCheckState(Qt.Checked if enabled else Qt.Unchecked)
        self.table.setItem(row, 2, flag)

    def _on_add(self):
        if self.table.rowCount() >= self.MAX_COUNTDOWNS:
            QMessageBox.information(
                self, '提示', f'最多只能有 {self.MAX_COUNTDOWNS} 个倒计时')
            return
        r = self.table.rowCount()
        self.table.insertRow(r)
        self._set_enabled(r, True)
        self.table.setItem(r, 0, QTableWidgetItem('新倒计时'))
        self._set_date(r, QDate.currentDate().toString(Qt.ISODate))

    def _on_del(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)

    def _move(self, delta: int):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if len(rows) != 1:
            return
        r = rows[0]
        target = r + delta
        if not (0 <= target < self.table.rowCount()):
            return
        cells = [self.table.takeItem(r, c) for c in range(self.table.columnCount())]
        self.table.removeRow(r)
        self.table.insertRow(target)
        for c, cell in enumerate(cells):
            if c == 1:
                self._set_date(target, cell.text())
            else:
                self.table.setItem(target, c, cell)
        self.table.selectRow(target)

    def _load(self):
        source = getattr(self, 'cloud_store', None)
        cfg = source.snapshot['settings'] if source else load_user_settings()
        self.enabled_cb.setChecked(cfg.get('countdowns_enabled', True))
        self._update_hint(self.enabled_cb.isChecked())
        data = cfg.get('countdowns') or []
        self.table.setRowCount(0)
        for cd in data:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self._set_enabled(r, cd.get('enabled', True))
            self.table.setItem(r, 0, QTableWidgetItem(cd.get('label', '')))
            self._set_date(r, cd.get('date', ''))

    def reset(self):
        self._load()

    def save(self):
        items = []
        for r in range(self.table.rowCount()):
            li = self.table.item(r, 0)
            di = self.table.item(r, 1)
            label = li.text().strip() if li else ''
            date = di.text().strip() if di else ''
            if not label or not date:
                continue
            try:
                datetime.strptime(date, '%Y-%m-%d')
            except ValueError:
                QMessageBox.warning(
                    self, '保存失败',
                    f'第 {r + 1} 行日期格式错误："{date}"，请重新选择日期')
                return
            enabled = self.table.item(r, 2).checkState() == Qt.Checked
            items.append({'label': label, 'date': date, 'enabled': enabled})

        if getattr(self, 'cloud_store', None):
            self.cloud_store.request('edit/countdowns', dict(rows=items, enabled=self.enabled_cb.isChecked()))
            self.changed.emit()
            notify_saved(self)
            return
        cfg = load_user_settings()
        cfg['countdowns_enabled'] = self.enabled_cb.isChecked()
        cfg['countdowns'] = items
        save_user_settings(cfg)
        self.changed.emit()
        notify_saved(self)



# ============================================================
# 设置对话框
# ============================================================
class SettingsDialog(QDialog):
    changed = Signal(set)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('设置')

        # 屏幕的 85%（4K/希沃一体机上够大；之前上限 1400x950 显得太小）
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.resize(int(geo.width() * 0.85), int(geo.height() * 0.85))
        else:
            self.resize(880, 720)

        self._dirty = set()

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.tabs.setObjectName('settingsPages')
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        content = QHBoxLayout()
        content.setSpacing(0)
        layout.addLayout(content, 1)
        sidebar = QWidget()
        sidebar.setObjectName('auxSidebar')
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 18, 12, 12)
        heading = QLabel('设置')
        heading.setObjectName('auxHeading')
        side.addWidget(heading)
        self.navigation = QListWidget()
        self.navigation.setObjectName('auxNavigation')
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        enable_touch_scroll(self.navigation)
        side.addWidget(self.navigation)
        content.addWidget(sidebar)
        pages = QVBoxLayout()
        pages.setContentsMargins(18, 18, 18, 0)
        self.page_title = QLabel()
        self.page_title.setObjectName('auxHeading')
        pages.addWidget(self.page_title)
        pages.addWidget(self.tabs, 1)
        content.addLayout(pages, 1)

        self.onduty_widget = OndutySpawnWidget(
            self, open_roster=self._open_roster_page)
        self.onduty_widget.changed.connect(lambda: self._dirty.add('onduty'))
        self.tabs.addTab(self._wrap_scroll(self.onduty_widget), '值日生生成')

        self.stu_widget = StudentListWidget(self)
        self.stu_widget.changed.connect(lambda: self._dirty.add('stu'))
        self.stu_widget.changed.connect(self.onduty_widget.refresh_preview)
        self.tabs.addTab(self._wrap_scroll(self.stu_widget), '名单')

        self.course_widget = CourseEditorWidget(self)
        self.course_widget.changed.connect(lambda: self._dirty.add('classlist'))
        self.tabs.addTab(self._wrap_scroll(self.course_widget), '课程')

        self.countdown_widget = CountdownWidget(self)
        self.countdown_widget.changed.connect(
            lambda: self._dirty.add('countdown'))
        self.schedule_widget = ScheduleWidget(self)
        self.schedule_widget.changed.connect(lambda: self._dirty.add('schedule'))
        self.tabs.addTab(self._wrap_scroll(self.schedule_widget), '作息')

        self.tabs.addTab(self._wrap_scroll(self.countdown_widget), '倒计时')

        self.reminder_widget = ReminderSettingsWidget(self)
        self.reminder_widget.changed.connect(
            lambda: self._dirty.add('reminders'))
        self.tabs.addTab(self._wrap_scroll(self.reminder_widget), '提醒')

        self.app_widget = AppLinkWidget(self)
        self.app_widget.changed.connect(lambda: self._dirty.add('apps'))
        self.tabs.addTab(self._wrap_scroll(self.app_widget), '应用链接')

        self.message_tab = ExternalToolTab(
            '消息管理', '通过独立对话框管理（保存后主页消息会自动刷新）',
            '打开消息编辑...', parent=self)
        self.message_tab.clicked.connect(self._open_message)
        self.tabs.addTab(self._wrap_scroll(self.message_tab), '消息')

        self.cloud = getattr(parent, 'cloud', None)
        if self.cloud is not None:
            from ui.window.cloud_settings import CloudPage
            self.cloud_page = CloudPage(self.cloud, self)
            self.tabs.addTab(self._wrap_scroll(self.cloud_page), '班级同步')
        self.general_widget = GeneralWidget(self)
        self.general_widget.changed.connect(lambda: self._dirty.add('general'))
        self.tabs.addTab(self._wrap_scroll(self.general_widget), '通用')

        # 保留原页面编号，外部跳转和未保存检查仍使用 tabs。
        order = [self.tabs.count() - 1, *range(self.tabs.count() - 1)]

        self.navigation.addItems([self.tabs.tabText(i) for i in order])
        self.navigation.ensurePolished()
        size = max(22, self.navigation.fontMetrics().height())
        self.navigation.setIconSize(QSize(size, size))
        for row in range(self.navigation.count()):
            item = self.navigation.item(row)
            item.setIcon(navigation_icon(item.text(), size))
        self.navigation.setFixedWidth(self.navigation.sizeHintForColumn(0) + 62)

        def sync_page(index):
            self.page_title.setText(self.tabs.tabText(index))
            self.navigation.setCurrentRow(order.index(index))

        self.tabs.currentChanged.connect(sync_page)
        self.navigation.currentRowChanged.connect(
            lambda row: self.tabs.setCurrentIndex(order[row]) if row >= 0 else None)
        self._prompting = False
        self._install_unsaved_tracking()

        footer = QFrame()
        footer.setObjectName('settingsFooter')
        bottom = QHBoxLayout(footer)
        self.status_l = QLabel()
        bottom.addWidget(self.status_l)
        self.saved_l = QLabel('')
        bottom.setContentsMargins(18, 12, 18, 12)
        self.saved_l.setObjectName('savedHint')
        bottom.addWidget(self.saved_l)
        # 提示 2 秒后消失；定时器挂在对话框上，窗口关闭被销毁时一起销毁，
        # 避免 QTimer.singleShot 的 lambda 在窗口删除后访问已销毁的 QLabel。
        self._saved_timer = QTimer(self)
        self._saved_timer.setSingleShot(True)
        self._saved_timer.timeout.connect(self._clear_saved_hint)
        bottom.addStretch(1)
        self.close_btn = QPushButton('关闭')
        self.close_btn.clicked.connect(self.accept)
        self.reset_btn = QPushButton('重置')
        self.reset_btn.clicked.connect(self._reset_current)
        self.save_btn = QPushButton('保存')
        self.save_btn.setProperty('primary', True)
        self.save_btn.clicked.connect(self._save_current)
        for button in (self.reset_btn, self.close_btn, self.save_btn):
            button.setAutoDefault(False)
            bottom.addWidget(button)
        layout.addWidget(footer)
        # 独立使用的页面（如向导里的课程编辑器）仍有自己的操作按钮。
        for page in self._tab_widgets().values():
            for attr in ('save_btn', 'reset_btn'):
                button = getattr(page, attr, None)
                if button is not None:
                    button.hide()
                    button.setAutoDefault(False)

        self._nav_rows = {self.tabs.tabText(i): row for row, i in enumerate(order)}
        if self.cloud is not None:
            self.cloud.changed.connect(self._sync_mode)
            self.cloud.status_changed.connect(self._on_cloud_status)
            self._sync_mode()
        self._current_name = ''
        self.tabs.currentChanged.connect(self._switch_footer)
        self.navigation.setCurrentRow(0)
        # 只比较当前页，兼容动态重建的表格、作息按钮以及导入操作。
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._update_status)
        self._status_timer.start(400)

    _cloud_tabs = {
        '名单': ('edit_students',),
        '课程': ('edit_courses', 'edit_weekly_classlist'),
        '作息': ('edit_weekly_lesson_times',),
        '倒计时': ('edit_countdowns',),
        '消息': ('edit_messages',),
    }

    @property
    def _nav_items(self):
        return {name: self.navigation.item(row) for name, row in self._nav_rows.items()}

    def _on_cloud_status(self):
        if self.cloud.online:
            self._sync_mode()

    def _sync_mode(self):
        cloud = self.cloud
        active = cloud.active
        self._nav_items['值日生生成'].setHidden(active)
        cfg = cloud.settings or {}
        identity = (active, cloud.generation, cfg.get('class_full_name'),
                    cfg.get('school_name'), cfg.get('theme_color'), cloud.logo.cacheKey())
        if identity != getattr(self, '_identity', None):
            self._identity = identity
            clean = self._signature(self.general_widget) == self._snapshots.get('通用')
            self.general_widget.load_identity(cloud if active else None)
            if clean:
                self._refresh_snapshot('通用')
        self.general_widget.identity_section.setEnabled(not active)
        self.general_widget.wipe_btn.setEnabled(not active)
        for name, keys in self._cloud_tabs.items():
            page = self._tab_widgets()[name]
            allowed = tuple(cloud.can(k) for k in keys) if active else ()
            previous = getattr(page, '_scope', None)
            scope = (cloud.generation, allowed, (cloud.snapshot or {}).get('date'))
            if previous == scope:
                continue
            page._scope = scope
            hidden = active and not any(allowed)
            self._nav_items[name].setHidden(hidden)
            page.setEnabled(not hidden)
            page.cloud_store = None
            if name == '课程':
                for control in (page.course_list, page.add_course_btn, page.del_course_btn):
                    control.setEnabled(not active or allowed[0])
                for control in (page.table_view, page.add_row_btn, page.del_row_btn, page.import_btn):
                    control.setEnabled(not active or allowed[1])
            if name != '消息' and previous is not None:
                if not active:
                    page.reset()
                self._refresh_snapshot(name)
            if getattr(self, '_current_name', '') == name:
                if hidden:
                    self.navigation.setCurrentItem(self._nav_items['班级同步'])
                elif active:
                    self._load_cloud_page(name)

    def _load_cloud_page(self, name, force=False):
        if name not in self._cloud_tabs or name == '消息' or not self.cloud or not self.cloud.active:
            return False
        from services.cloud_store import CloudStore
        page = self._tab_widgets()[name]
        current = getattr(page, 'cloud_store', None)
        if current and not force:
            latest = (self.cloud.snapshot or {}).get('revision', 0)
            if current.revision >= latest or self._signature(page) != self._snapshots[name]:
                return True
        if not self.cloud.snapshot or self._nav_items[name].isHidden():
            self.navigation.setCurrentItem(self._nav_items['班级同步'])
            return True
        try:
            store = CloudStore(self.cloud)
            if name == '名单':
                store.read('students')
            elif name == '课程':
                store.names('courses')
                if self.cloud.can('edit_weekly_classlist'):
                    store.read('weekly_classlist')
            elif name == '作息':
                store.read('weekly_lesson_times')
            if self._nav_items[name].isHidden() or store.generation != self.cloud.generation:
                return True
            page.cloud_store = store
            if page.reset() is False:
                raise ValueError('读取设置失败，请同步后重试。')
            self._refresh_snapshot(name)
        except ValueError as error:
            if not current:
                self.navigation.setCurrentItem(self._nav_items['班级同步'])
            QMessageBox.warning(self, '读取失败', str(error))
        return True

    def _save_page(self, name, page):
        if self.cloud and self.cloud.active and name in self._cloud_tabs:
            if not getattr(page, 'cloud_store', None) or self._nav_items[name].isHidden():
                return False
            store = page.cloud_store
            before = store.revision
            try:
                page.save()
            except ValueError as error:
                QMessageBox.warning(self, '保存失败', str(error))
                return False
            # 各设置页写入互不重叠的字段。仅衔接本窗口自己成功写入的版本，
            # 不采用轮询得到的新版本覆盖尚未保存的草稿。
            if store.revision != before:
                for other in self._tab_widgets().values():
                    peer = getattr(other, 'cloud_store', None)
                    if (peer and peer.generation == store.generation and peer.day == store.day
                            and peer.revision == before):
                        peer.revision = store.revision
        else:
            page.save()
        return True

    def _open_roster_page(self):
        self.navigation.setCurrentItem(self._nav_items['名单'])

    def _switch_footer(self, index):
        if self._current_name:
            self._update_status()
        self._current_name = self.tabs.tabText(index)
        self._load_cloud_page(self._current_name)
        manual = self._current_name not in ('提醒', '消息', '班级同步')
        self.save_btn.setVisible(manual)
        self.reset_btn.setVisible(manual)
        self.save_btn.setText('保存配置' if self._current_name == '值日生生成' else '保存')
        self._clear_saved_hint()
        self._update_status()

    def _update_status(self):
        if not self.isVisible():
            return
        name = self._current_name
        if name == '班级同步':
            self.status_l.clear()
            return
        page = self._tab_widgets()[name]
        pending = self._signature(page) != self._snapshots[name]
        item = self._nav_items[name]
        if bool(item.data(Qt.UserRole)) != pending:
            item.setData(Qt.UserRole, pending)
            item.setIcon(navigation_icon(name, self.navigation.iconSize().width(), pending))
        if pending:
            self._clear_saved_hint()
        status = '有未保存的修改' if pending else ''
        if name == '提醒':
            status = '自动保存'
        elif name == '消息':
            status = '请在消息管理窗口中保存'
        elif name == '值日生生成':
            status = ' · '.join(filter(None, [status, '仅保存职务枚举和模板']))
        self.status_l.setText(status)

    def _save_current(self):
        self._save_page(self._current_name, self._tab_widgets()[self._current_name])
        self._update_status()

    def _reset_current(self):
        name = self._current_name
        if self._load_cloud_page(name, force=True):
            return
        if self._tab_widgets()[name].reset() is False:
            QMessageBox.warning(self, '重置失败', '无法读取已保存的设置，请稍后重试。')
            return
        self._refresh_snapshot(name)
        self._update_status()
        self.show_saved('已重置')

    def show_saved(self, text: str = '已保存'):
        """底部闪一条提示，2 秒后自动消失。"""
        self.saved_l.setText(f'✓ {text}')
        self._saved_timer.start(2000)

    def _clear_saved_hint(self):
        """定时器回调：窗口仍存在时才清空提示。"""
        if self.saved_l is not None:
            self.saved_l.setText('')

    def _wrap_scroll(self, widget, min_width=0):
        """把任意 QWidget 包成带滚动条的 Tab 内容。"""
        sa = QScrollArea()
        sa.setWidgetResizable(True)          # ← 关键：内容宽度跟随窗口
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        sa.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        sa.setWidget(widget)
        enable_touch_scroll(sa)
        if min_width:
            sa.setMinimumWidth(min_width)
        return sa

    def _open_addapp(self):
        p = self.parent()
        if p is not None and hasattr(p, 'openWn_AddApp'):
            p.openWn_AddApp()

    def _open_message(self):
        p = self.parent()
        if p is not None and hasattr(p, 'openWn_Message'):
            p.openWn_Message()

    def done(self, result):
        """关闭设置（按钮 / X / Esc）时：有未保存改动先问一句，再通知主窗口。

        `_dirty` 记录的是「本次会话里保存过的页签」，用来让主窗口刷新；
        「有没有未保存的改动」是另一回事，用页签的界面快照比对得出。
        """
        if not self._prompting:
            pending = self.dirty_tabs()
            if pending:
                choice = QMessageBox.question(
                    self, '还有改动没保存',
                    '这些页签的改动还没保存：\n\n　' + '、'.join(pending) + '\n\n'
                    '要保存后关闭吗？',
                    QMessageBox.StandardButton.Save
                    | QMessageBox.StandardButton.Discard
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Save)
                if choice == QMessageBox.StandardButton.Cancel:
                    return
                if choice == QMessageBox.StandardButton.Save:
                    self._prompting = True
                    try:
                        if not self._save_pending(pending):
                            return          # 某个页签保存失败，停在那一页
                    finally:
                        self._prompting = False
        self._finish_close(result)

    # ---------- 未保存改动 ----------
    def _tab_widgets(self):
        return {
            '值日生生成': self.onduty_widget,
            '名单': self.stu_widget,
            '课程': self.course_widget,
            '作息': self.schedule_widget,
            '倒计时': self.countdown_widget,
            '提醒': self.reminder_widget,
            '应用链接': self.app_widget,
            '消息': self.message_tab,
            '通用': self.general_widget,
        }

    @staticmethod
    def _view_cells(view):
        """把一个视图里的可见内容读成字符串列表；读不到返回 None。

        QListWidget / QTableWidget 的底层 model 在 PySide6 里没有公开
        columnCount()（会报"private method"），所以走控件自己的接口。
        """
        cells = []
        if isinstance(view, QTableWidget):
            for row in range(view.rowCount()):
                for col in range(view.columnCount()):
                    item = view.item(row, col)
                    if item is None:
                        cells.append('')
                    else:
                        cells.append(
                            f'{item.text()}|{int(item.checkState().value)}')
            return cells
        if isinstance(view, QListWidget):
            for index in range(view.count()):
                item = view.item(index)
                cells.append(item.text() if item is not None else '')
            return cells

        model = view.model()
        if model is None:
            return None
        rows = model.rowCount()
        cols = model.columnCount()
        for row in range(rows):
            for col in range(cols):
                value = model.data(model.index(row, col),
                                   Qt.ItemDataRole.DisplayRole)
                cells.append('' if value is None else str(value))
        return cells

    @staticmethod
    def _schedule_signature(widget) -> tuple:
        """作息页的数据指纹：只看五个工作日的时间数据。

        通用控件快照会把 ScheduleEditor 切星期时重建的时间控件、
        下拉弹层的 view 以及被替换下来的旧控件全部算进去，所以"只看不
        改"也会判脏。这里改用 ScheduleEditor.collect() 的规范化数据：
        固定周一~周五的顺序，每行转成 (开始, 结束) 字符串，不包含当前
        星期，也不包含任何 Qt 控件层级，切换星期因此完全稳定。
        """
        editor = getattr(widget, 'editor', None)
        collect = getattr(editor, 'collect', None)
        if collect is None:
            return ()
        data = collect() or {}
        # 还没点开过的星期在编辑器里是空列表，点开后才补默认节次；
        # 默认节次的条数由编辑器创建时的行数决定。
        default_count = getattr(editor, '_default_rows', len(data.get(1) or ()))
        days = []
        for weekday in range(1, editor.day_cb.count()+1):
            rows = data.get(weekday)
            if rows is None:
                rows = data.get(str(weekday), ())
            slots = tuple((str(start), str(end)) for start, end in rows)
            if not slots:
                days.append((weekday, ('default', default_count)))
            elif all(slot == _SCHEDULE_DEFAULT_SLOT for slot in slots):
                days.append((weekday, ('default', len(slots))))
            else:
                days.append((weekday, ('times', slots)))
        return tuple(days)

    def _signature(self, widget) -> tuple:
        """界面当前状态的指纹：文本、数值、勾选、下拉、表格内容。"""
        if widget is None:
            return ()
        if widget is self.countdown_widget:
            return widget.enabled_cb.isChecked(), tuple(self._view_cells(widget.table))
        if widget is self.onduty_widget:
            return (widget.jobs_enum_le.text(), widget.jobs_le.text())
        if widget is getattr(self, 'schedule_widget', None):
            # 作息页是动态重建的表格，通用控件快照不可用，见上面的说明
            return self._schedule_signature(widget)
        parts = []
        for child in widget.findChildren(QLineEdit):
            parts.append(('line', child.text()))
        for cls in (NumberInput, QDoubleSpinBox, DateButton):
            for child in widget.findChildren(cls):
                parts.append((cls.__name__, child.text()))
        for child in widget.findChildren(QComboBox):
            parts.append(('combo', child.currentIndex()))
        for child in widget.findChildren(QCheckBox):
            parts.append(('check', child.isChecked()))
        for view in widget.findChildren(QAbstractItemView):
            try:
                cells = self._view_cells(view)
                if cells is not None:
                    parts.append(('view', tuple(cells)))
            except Exception as e:              # noqa: BLE001
                # 某个视图读不出来也不能影响设置窗口打开
                print(f'[settings] 快照读取失败: {e!r}')
        # 通用页的主题色 / 学校图标是"待保存"状态，不在控件里，单独计入
        for attr in ('_theme_pending', '_logo_pending', '_logo_reset'):
            parts.append((attr, repr(getattr(widget, attr, None))))
        return tuple(parts)

    def _install_unsaved_tracking(self):
        self._snapshots = {}
        for name, widget in self._tab_widgets().items():
            self._snapshots[name] = self._signature(widget)
            if widget is None:
                continue
            signal = getattr(widget, 'changed', None)   # 「消息」页没有这个信号
            if widget is self.onduty_widget:
                # 生成或编辑排班也会发 changed，只有保存配置才能清除职务修改。
                signal = widget.config_saved
            if signal is not None:
                signal.connect(partial(self._refresh_snapshot, name))
            # 「重置」会把界面拉回库里状态，不算未保存
            for button in widget.findChildren(QPushButton):
                if button.text().strip().startswith('重置'):
                    button.clicked.connect(
                        partial(self._refresh_snapshot, name))

    def _refresh_snapshot(self, name):
        widget = self._tab_widgets().get(name)
        if widget is not None:
            self._snapshots[name] = self._signature(widget)

    def dirty_tabs(self) -> list:
        """哪些页签的界面和上次加载/保存时不一样。"""
        pending = []
        for name, widget in self._tab_widgets().items():
            if widget is None:
                continue
            try:
                if self._signature(widget) != self._snapshots.get(name):
                    pending.append(name)
            except Exception as e:                  # noqa: BLE001
                print(f'[settings] 检查未保存改动失败({name}): {e!r}')
        return pending

    def _tab_index(self, widget) -> int:
        for index in range(self.tabs.count()):
            area = self.tabs.widget(index)
            if area is not None and area.widget() is widget:
                return index
        return -1

    def _save_pending(self, pending) -> bool:
        """按页签顺序保存；有一个没保存成功就切到那一页并中止关闭。

        保存成功时页签会 emit changed，快照随之刷新；被校验拦下的页签
        快照不变，这里据此判断"没保存成功"。
        """
        order = sorted(pending, key=lambda name: self._tab_index(
            self._tab_widgets().get(name)))
        for name in order:
            widget = self._tab_widgets().get(name)
            if widget is None:
                continue
            if not self._save_page(name, widget):
                return False
            if self._signature(widget) != self._snapshots.get(name):
                index = self._tab_index(widget)
                if index >= 0:
                    self.tabs.setCurrentIndex(index)
                return False
        return True

    def _finish_close(self, result):
        if self._dirty:
            self.changed.emit(set(self._dirty))
            self._dirty.clear()
        super().done(result)
