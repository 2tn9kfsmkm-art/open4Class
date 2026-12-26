"""「临时作息（仅今天）」：面板、TableEditor 左侧插槽、保存流程、提醒引擎。

覆盖：
- TempScheduleEditor 行数随课表增删同步、保留已编辑值、新增行顺延；
- collect() 校验 end > start；reset() 恢复原作息；set_times 回填；
- TableEditor 可选 side_widget 放在左侧、按钮位于底部，且不影响原有布局；
- main_window.save_today_classlist_and_times：面板等于原作息时删覆盖，
  改了才写覆盖；时间填错时课表和作息都不落库；
- main_window.lesson_times_for_today：今天用覆盖、明天回退周模板；
- ReminderEngine 当天有覆盖时按覆盖时间算提醒。

全部 headless + tmp_dir 临时库，不碰真实 DB/APPDATA。
"""

from datetime import date, datetime

import pytest
from pandas import DataFrame
from PySide6.QtCore import QTime
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QStyle, QStyleOptionSpinBox, QTableView, QWidget,
)

from core import reminder as R
from data.sqlite_store import SqliteStore
from services.reminder_engine import ReminderEngine
from tools.PandasQModel import PandasQItemModel
from ui.component.nonmodal import SingleDialogMixin
from ui.component.temp_schedule_editor import TempScheduleEditor
from ui.window.table_editor import TableEditor

import ui.window.main_window as main_window

WEEKLY = [('07:40', '08:20'), ('08:30', '09:10'), ('09:20', '10:00')]
DAY = date(2026, 11, 2)                  # 周一


# ------------------------------------------------------------------ 面板

@pytest.fixture
def editor(qtbot):
    widget = TempScheduleEditor(rows=3)
    qtbot.addWidget(widget)
    return widget


@pytest.fixture
def store(tmp_dir):
    s = SqliteStore(str(tmp_dir / 'classmanager.db'))
    yield s
    s.close()


@pytest.fixture
def patched_store(store, monkeypatch):
    """让 main_window 里的 shared_store() 指向 tmp 库。"""
    monkeypatch.setattr(main_window, 'shared_store', lambda: store)
    return store


class TestTempScheduleEditor:
    def test_title_and_reset_button(self, editor):
        assert editor.title_l.text() == '临时作息（仅今天）'
        assert editor.reset_btn.text() == '恢复原作息'

    def test_initial_rows_use_default_schedule(self, editor):
        assert editor.row_count() == 3
        assert editor.collect() == WEEKLY

    def test_set_times_roundtrip(self, editor):
        slots = [('08:00', '08:40'), ('08:50', '09:30'), ('09:40', '10:20')]
        editor.set_times(slots)
        assert editor.collect() == slots

    def test_set_times_short_list_fills_remaining(self, editor):
        editor.set_times([('08:00', '08:40')])
        values = editor.collect()
        assert values[0] == ('08:00', '08:40')
        assert values[1] == ('08:40', '09:20')     # 按上一节顺延
        assert values[2] == ('09:20', '10:00')

    def test_grow_keeps_edited_values_and_continues(self, editor):
        slots = [('08:00', '08:40'), ('08:50', '09:30'), ('09:40', '10:20')]
        editor.set_times(slots)

        editor.set_row_count(5)
        values = editor.collect()
        assert editor.row_count() == 5
        assert values[:3] == slots
        assert values[3] == ('10:20', '11:00')     # 上一节结束 + 40 分钟
        assert values[4] == ('11:00', '11:40')

        editor.set_row_count(2)
        assert editor.row_count() == 2
        assert editor.collect() == values[:2]

    def test_grow_keeps_previous_lesson_span(self, editor):
        editor.set_times([('08:00', '09:00')])
        editor.set_row_count(2)
        assert editor.collect()[1] == ('09:00', '10:00')

    def test_collect_rejects_end_before_start(self, editor):
        start_edit, end_edit = editor.time_edits(1)
        start_edit.setTime(QTime(10, 0))
        end_edit.setTime(QTime(9, 0))
        with pytest.raises(ValueError, match='第 2 节'):
            editor.collect()

    def test_collect_rejects_equal_times(self, editor):
        start_edit, end_edit = editor.time_edits(0)
        start_edit.setTime(QTime(8, 0))
        end_edit.setTime(QTime(8, 0))
        with pytest.raises(ValueError):
            editor.collect()

    def test_reset_restores_original(self, editor):
        editor.set_original(WEEKLY)
        editor.set_times([('10:00', '10:40'), ('10:50', '11:30'),
                          ('11:40', '12:20')])
        assert editor.matches_original() is False

        editor.reset()
        assert editor.collect() == WEEKLY
        assert editor.matches_original() is True

    def test_matches_original_ignores_weekly_tail_beyond_rows(self, editor):
        editor.set_original(WEEKLY + [('10:10', '10:50')])
        editor.set_times(WEEKLY)
        assert editor.matches_original() is True

    def test_edit_marks_not_original(self, editor):
        editor.set_original(WEEKLY)
        editor.set_times(WEEKLY)
        assert editor.matches_original() is True

        start_edit, _ = editor.time_edits(0)
        start_edit.setTime(QTime(7, 50))
        assert editor.matches_original() is False

    def test_zero_rows_is_safe(self, editor):
        editor.set_row_count(0)
        assert editor.row_count() == 0
        assert editor.collect() == []


# ---------------------------------------------------------- TableEditor 插槽

class FakeSide(QWidget):
    """最小的“左侧面板”替身：只记录被同步的行数。"""

    def __init__(self):
        super().__init__()
        self.row_counts = []

    def set_row_count(self, count):
        self.row_counts.append(count)


class TestTableEditorSideWidget:
    def _make(self, qtbot, side=None, rows=2):
        df = DataFrame({'周一': ['语文', '数学', '英语'][:rows]})
        dialog = TableEditor(
            PandasQItemModel(data=df), title='调整课表', savepath='',
            row_ops=True, side_widget=side)
        qtbot.addWidget(dialog)
        return dialog

    @staticmethod
    def _grid_pos(dialog, widget):
        grid = dialog.gridLayout
        return grid.getItemPosition(grid.indexOf(widget))

    def test_without_side_widget_actions_below_table(self, qtbot):
        dialog = self._make(qtbot)
        assert self._grid_pos(dialog, dialog.Onduty_tableView)[:2] == (0, 0)
        actions = dialog.gridLayout.itemAtPosition(1, 0).layout()
        assert actions.itemAt(actions.count() - 1).widget() is dialog.save_pb

    def test_side_widget_on_left_buttons_below(self, qtbot):
        side = FakeSide()
        dialog = self._make(qtbot, side=side)

        assert self._grid_pos(dialog, side)[:2] == (0, 0)
        assert self._grid_pos(dialog, dialog.Onduty_tableView)[:2] == (0, 1)
        actions = dialog.gridLayout.itemAtPosition(1, 0).layout()
        assert actions.indexOf(dialog.save_pb) > actions.indexOf(dialog.cancel_pb) >= 0
        assert side.row_counts == [2]      # 构造时对齐一次

    def test_add_and_delete_row_syncs_side_widget(self, qtbot):
        side = FakeSide()
        dialog = self._make(qtbot, side=side)

        dialog._add_row()
        assert dialog.model_Table._df.shape[0] == 3
        assert side.row_counts[-1] == 3

        dialog._delete_last_row()
        assert dialog.model_Table._df.shape[0] == 2
        assert side.row_counts[-1] == 2

        dialog._delete_last_row()
        assert dialog.model_Table._df.shape[0] == 1
        assert side.row_counts[-1] == 1

        dialog._delete_last_row()          # 至少保留一行，不再同步
        assert dialog.model_Table._df.shape[0] == 1
        assert side.row_counts[-1] == 1

    def test_real_temp_editor_follows_row_count(self, qtbot):
        side = TempScheduleEditor(rows=2)
        dialog = self._make(qtbot, side=side)

        assert side.row_count() == 2
        dialog._add_row()
        assert side.row_count() == 3
        dialog._delete_last_row()
        assert side.row_count() == 2


# ------------------------------------------------ 拉大窗口时的几何（task-10/11 回归）

SIX_PERIODS = [
    ('07:40', '08:20'), ('08:30', '09:10'), ('09:20', '10:00'),
    ('10:10', '10:50'), ('11:00', '11:40'), ('13:00', '13:40'),
]

BIG_FONTS = [
    pytest.param(QFont('Microsoft YaHei', 16), id='yahei-16'),
    pytest.param(QFont('Microsoft YaHei', 20), id='yahei-20'),
]


def _spin_button_width(edit):
    """QTimeEdit 右侧 spin 按钮宽度（跟随控件样式/DPI，测试侧独立测量）。"""
    try:
        option = QStyleOptionSpinBox()
        edit.initStyleOption(option)
        rect = edit.style().subControlRect(
            QStyle.ComplexControl.CC_SpinBox, option,
            QStyle.SubControl.SC_SpinBoxUp, edit)
        if rect.width() > 0:
            return rect.width()
    except Exception:                           # noqa: BLE001 - 特殊样式
        pass
    return max(0, edit.sizeHint().width()
               - edit.fontMetrics().horizontalAdvance('00:00'))


def _assert_time_edit_shows_hhmm(edit, where=''):
    """QTimeEdit 必须容纳 "00:00" 文本 + 两个 spin 按钮，且不小于 sizeHint。"""
    text = edit.fontMetrics().horizontalAdvance('00:00')
    buttons = 2 * _spin_button_width(edit)
    assert edit.minimumWidth() >= text + buttons, (
        f'{where} 时间控件最小宽度不够：{edit.minimumWidth()} < '
        f'文本 {text} + 按钮 {buttons}')
    assert edit.minimumWidth() >= edit.sizeHint().width(), (
        f'{where} 时间控件最小宽度小于 sizeHint')
    assert edit.width() >= edit.minimumWidth(), (
        f'{where} 时间控件被布局压窄：{edit.width()} < {edit.minimumWidth()}')


def _build_schedule_dialog(qtbot, font=None, rows=6):
    """6 行课表 + 临时作息面板的编辑窗口（离屏），侧栏可按需用大字体。"""
    df = DataFrame({'周一': [f'课程{i}' for i in range(rows)]})
    side = TempScheduleEditor(rows=rows)
    if font is not None:
        side.setFont(font)
    side.set_original(SIX_PERIODS)
    side.set_times(SIX_PERIODS)
    dialog = TableEditor(
        PandasQItemModel(data=df), title='调整课表', savepath='',
        side_widget=side, row_ops=True, show_size=f'{rows + 1}x2',
        default_simple=True)
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    # 离屏插件不实现 propagateSizeHints，手动模拟窗口管理器的
    # "首帧按 sizeHint 给初始尺寸"，否则窗口会小于布局最小尺寸。
    dialog.adjustSize()
    QApplication.processEvents()
    return dialog, side


def _resize(dialog, width, height):
    dialog.resize(width, height)
    QApplication.processEvents()


def _assert_geometry_sane(dialog, side, where=''):
    QApplication.processEvents()
    table = dialog.Onduty_tableView
    window_width = dialog.width()

    # 1) 侧栏宽度由字体动态算出：落在 [min, max] 内，且没被布局额外拉宽
    assert side.minimumWidth() <= side.width() <= side.maximumWidth(), where
    assert side.width() <= side.minimumWidth() + 20, (
        f'{where} 侧栏被拉宽到 {side.width()}（最小 {side.minimumWidth()}）')
    assert side.maximumWidth() - side.minimumWidth() <= 200, (
        f'{where} 侧栏 max-min 余量过大')

    # 2) 每个 QTimeEdit 都完整显示 HH:mm
    for index in range(side.row_count()):
        start, end = side.time_edits(index)
        _assert_time_edit_shows_hhmm(start, f'{where} 第{index + 1}节开始')
        _assert_time_edit_shows_hhmm(end, f'{where} 第{index + 1}节结束')

    # 3) 侧栏与表格并排，按钮在下方，不重叠且都在窗口内
    assert side.geometry().right() < table.geometry().x(), where
    assert table.geometry().bottom() < dialog.save_pb.geometry().top(), where
    assert table.geometry().right() <= window_width, where
    for button in (dialog.save_pb, dialog.cancel_pb,
                   dialog.more_pb, dialog.delete_pb):
        assert button.isVisible(), where
        assert button.geometry().left() >= 0, where
        assert button.geometry().right() <= window_width, where


class TestSideWidgetGeometry:
    """拉大整窗时：侧栏不膨胀、QTimeEdit 完整显示 HH:mm、表格/按钮不重叠。

    用户场景：1141 宽时侧栏曾膨胀到 898、表格固定 129，QTimeEdit 只剩
    "08"。这里在初始 / 1141x768 / 1600x900 三档做几何断言。
    """

    def test_initial_geometry(self, qtbot):
        dialog, side = _build_schedule_dialog(qtbot)
        _assert_geometry_sane(dialog, side, '初始')
        assert dialog.Onduty_tableView.width() > 0
        assert side.width() >= side.minimumWidth()

    def test_time_rows_and_courses_scroll_together(self, qtbot):
        dialog, side = _build_schedule_dialog(qtbot, rows=11)
        table = dialog.Onduty_tableView
        for change in (dialog._add_row, dialog._delete_last_row):
            change()
            _resize(dialog, 1000, 260)
            for i, row in enumerate(side._row_widgets, 1):
                assert row.height() == table.rowHeight(i)
            bar = table.verticalScrollBar()
            assert bar.maximum() > 0
            bar.setValue(80)
            assert side._scroll.verticalScrollBar().value() == bar.value()
            side._scroll.verticalScrollBar().setValue(0)
            assert bar.value() == 0

    def test_1141_width_side_does_not_expand(self, qtbot):
        dialog, side = _build_schedule_dialog(qtbot)
        initial_table = dialog.Onduty_tableView.width()
        side_at_initial = side.width()

        _resize(dialog, 1141, 768)

        _assert_geometry_sane(dialog, side, '1141')
        # 用户截图场景：侧栏不能再膨胀（曾是 898），保持字体算出的宽度
        assert side.width() == side_at_initial
        # 多出来的宽度给表格，而不是给侧栏
        assert dialog.Onduty_tableView.width() > initial_table

    def test_1600_width_side_still_capped(self, qtbot):
        dialog, side = _build_schedule_dialog(qtbot)
        _resize(dialog, 1141, 768)
        table_at_1141 = dialog.Onduty_tableView.width()
        side_at_1141 = side.width()

        _resize(dialog, 1600, 900)

        _assert_geometry_sane(dialog, side, '1600')
        assert side.width() == side_at_1141     # 拉大窗口侧栏不再变宽
        assert dialog.Onduty_tableView.width() > table_at_1141

    def test_row_ops_keep_layout(self, qtbot):
        """加/删行后重新算表格尺寸，也不能让侧栏反弹膨胀。"""
        dialog, side = _build_schedule_dialog(qtbot)
        _resize(dialog, 1141, 768)
        side_before = side.width()

        dialog._add_row()
        QApplication.processEvents()
        assert side.row_count() == 7
        _assert_geometry_sane(dialog, side, '加行后')
        assert side.width() <= side_before + 20

        dialog._delete_last_row()
        QApplication.processEvents()
        assert side.row_count() == 6
        _assert_geometry_sane(dialog, side, '删行后')

    def test_without_side_widget_table_stays_fixed(self, qtbot):
        """值日等原有使用方：表格仍是固定尺寸，布局不受影响。"""
        dialog = TableEditor(
            PandasQItemModel(data=DataFrame({'周一': ['语文', '数学']})),
            title='测试', savepath='', row_ops=True)
        qtbot.addWidget(dialog)
        dialog.show()
        QApplication.processEvents()
        table = dialog.Onduty_tableView
        assert table.minimumSize() == table.maximumSize()


class TestDynamicFontWidth:
    """task-11：高 DPI / 大字体下，侧栏与 QTimeEdit 必须按字体动态加宽。"""

    @pytest.mark.parametrize('font', BIG_FONTS)
    def test_panel_widths_follow_font(self, qtbot, font):
        panel = TempScheduleEditor(rows=4)
        qtbot.addWidget(panel)
        panel.show()
        QApplication.processEvents()

        default_edit_min = panel.time_edits(0)[0].minimumWidth()
        default_side_min = panel.minimumWidth()

        panel.setFont(font)
        QApplication.processEvents()

        start, end = panel.time_edits(0)
        assert start.minimumWidth() > default_edit_min   # 不是写死的像素值
        assert end.minimumWidth() == start.minimumWidth()
        _assert_time_edit_shows_hhmm(start, '大字体')
        _assert_time_edit_shows_hhmm(end, '大字体')

        row_need = max(w.minimumSizeHint().width()
                       for w in panel._row_widgets)         # noqa: SLF001
        assert panel.minimumWidth() >= row_need
        assert panel.minimumWidth() > default_side_min
        assert panel.minimumWidth() <= panel.maximumWidth()
        assert panel.maximumWidth() - panel.minimumWidth() <= 200

    @pytest.mark.parametrize('font', BIG_FONTS)
    def test_dialog_geometry_with_big_font(self, qtbot, font):
        dialog, side = _build_schedule_dialog(qtbot, font=font)
        _assert_geometry_sane(dialog, side, '大字体初始')
        initial_table = dialog.Onduty_tableView.width()

        _resize(dialog, 1141, 768)
        _assert_geometry_sane(dialog, side, '大字体 1141')
        side_at_1141 = side.width()
        table_at_1141 = dialog.Onduty_tableView.width()

        _resize(dialog, 1600, 900)
        _assert_geometry_sane(dialog, side, '大字体 1600')
        assert side.width() == side_at_1141         # 窗口拉大侧栏不膨胀
        assert dialog.Onduty_tableView.width() > table_at_1141
        assert table_at_1141 > initial_table

    def test_font_change_after_open_recomputes(self, qtbot):
        """窗口已打开后字体变大（高 DPI/系统字号变化）：宽度要跟着重算。"""
        dialog, side = _build_schedule_dialog(qtbot)
        before_min = side.minimumWidth()
        before_edit = side.time_edits(0)[0].minimumWidth()

        dialog.setFont(QFont('Microsoft YaHei', 20))
        QApplication.processEvents()

        assert side.minimumWidth() > before_min
        assert side.time_edits(0)[0].minimumWidth() > before_edit
        _assert_time_edit_shows_hhmm(side.time_edits(0)[0], '字体变化后')
        _resize(dialog, 1141, 768)
        _assert_geometry_sane(dialog, side, '字体变化后 1141')

    def test_zero_rows_panel_measures_font_without_stray_widget(self, qtbot):
        """0 行时也要按字体给出侧栏宽度，量尺寸用的临时控件不能显示出来。"""
        panel = TempScheduleEditor(rows=0)
        qtbot.addWidget(panel)
        panel.show()
        QApplication.processEvents()

        assert panel.row_count() == 0
        assert panel.minimumWidth() > 0
        assert panel.maximumWidth() > panel.minimumWidth()
        scratch = panel._scratch_edit                       # noqa: SLF001
        assert scratch is not None
        assert not scratch.isVisible()


# -------------------------------------------------------- 保存课表 + 当天作息

def _sidebar(weekly, current=None, rows=None):
    side = TempScheduleEditor(rows=rows if rows is not None else len(weekly))
    side.set_original(weekly)
    side.set_times(current if current is not None else weekly)
    return side


class TestSaveTodayClasslistAndTimes:
    def test_unchanged_panel_deletes_override(self, patched_store):
        patched_store.save_lesson_time_overrides(DAY, [('09:00', '09:40')])
        side = _sidebar(WEEKLY)
        df = DataFrame({'周一': ['语文', '数学', '英语']})

        main_window.save_today_classlist_and_times(df, side, DAY)

        assert patched_store.load_lesson_time_overrides(DAY) == []
        assert patched_store.load_classlist_for_date(DAY) == ['语文', '数学', '英语']

    def test_changed_panel_saves_override_but_not_weekly(self, patched_store):
        patched_store.save_lesson_times({1: WEEKLY})
        side = _sidebar(WEEKLY)
        side.time_edits(0)[0].setTime(QTime(7, 50))
        df = DataFrame({'周一': ['语文', '数学', '英语']})

        main_window.save_today_classlist_and_times(df, side, DAY)

        assert patched_store.load_lesson_time_overrides(DAY) == [
            ('07:50', '08:20'), ('08:30', '09:10'), ('09:20', '10:00')]
        # 周模板没被改：覆盖只写 lesson_time_overrides
        assert patched_store.load_lesson_times() == {1: WEEKLY}
        assert patched_store.load_classlist_for_date(DAY) == ['语文', '数学', '英语']

    def test_existing_override_kept_when_untouched(self, patched_store):
        override = [('08:00', '08:40'), ('08:50', '09:30'), ('09:40', '10:20')]
        patched_store.save_lesson_time_overrides(DAY, override)
        side = _sidebar(WEEKLY, current=override)
        df = DataFrame({'周一': ['语文', '数学', '英语']})

        main_window.save_today_classlist_and_times(df, side, DAY)

        assert patched_store.load_lesson_time_overrides(DAY) == override

    def test_added_row_with_edit_saves_longer_override(self, patched_store):
        side = _sidebar(WEEKLY, rows=4)
        start_edit, end_edit = side.time_edits(3)
        start_edit.setTime(QTime(11, 0))
        end_edit.setTime(QTime(11, 40))
        df = DataFrame({'周一': ['语文', '数学', '英语', '自习']})

        main_window.save_today_classlist_and_times(df, side, DAY)

        assert patched_store.load_lesson_time_overrides(DAY) == [
            *WEEKLY, ('11:00', '11:40')]

    def test_invalid_time_saves_nothing(self, patched_store):
        patched_store.save_classlist(
            DataFrame({'周一': ['语文', ''], '周二': ['', '']}))
        side = _sidebar(WEEKLY)
        start_edit, end_edit = side.time_edits(0)
        start_edit.setTime(QTime(9, 0))
        end_edit.setTime(QTime(8, 0))

        with pytest.raises(ValueError):
            main_window.save_today_classlist_and_times(
                DataFrame({'周一': ['体育']}), side, DAY)

        assert patched_store.has_classlist_override(DAY) is False
        assert patched_store.load_lesson_time_overrides(DAY) == []


# ------------------------------------------------------------ 今天生效的作息

class FakeMainStore:
    def __init__(self, weekly=None, overrides=None):
        self._weekly = weekly or {}
        self._overrides = dict(overrides or {})

    def load_lesson_times(self):
        return self._weekly

    def load_lesson_time_overrides(self, day):
        return list(self._overrides.get(day, []))


class TestLessonTimesForToday:
    MONDAY = date(2026, 11, 2)

    def _patch(self, monkeypatch, fake_store, settings=None, weekday=None):
        import config as config_mod

        monkeypatch.setattr(main_window, 'shared_store', lambda: fake_store)
        monkeypatch.setattr(main_window, 'load_user_settings',
                            lambda: settings if settings is not None else {})
        monkeypatch.setattr(config_mod, 'get_today_weekday', lambda: weekday)

    def test_override_wins(self, monkeypatch):
        fake = FakeMainStore({1: [('07:40', '08:20')]},
                             {self.MONDAY: [('09:00', '09:40')]})
        self._patch(monkeypatch, fake)
        assert main_window.lesson_times_for_today(self.MONDAY) == [
            ('09:00', '09:40')]

    def test_weekday_template_without_override(self, monkeypatch):
        fake = FakeMainStore({1: [('07:40', '08:20')]})
        self._patch(monkeypatch, fake)
        assert main_window.lesson_times_for_today(self.MONDAY) == [
            ('07:40', '08:20')]

    def test_settings_fallback_when_db_empty(self, monkeypatch):
        fake = FakeMainStore({})
        self._patch(monkeypatch, fake,
                    settings={'lesson_times': [('06:50', '07:30')]})
        assert main_window.lesson_times_for_today(self.MONDAY) == [
            ('06:50', '07:30')]

    def test_override_beats_settings_fallback(self, monkeypatch):
        fake = FakeMainStore({}, {self.MONDAY: [('10:00', '10:40')]})
        self._patch(monkeypatch, fake,
                    settings={'lesson_times': [('06:50', '07:30')]})
        assert main_window.lesson_times_for_today(self.MONDAY) == [
            ('10:00', '10:40')]

    def test_makeup_day_uses_selected_weekday(self, monkeypatch):
        saturday = date(2026, 11, 7)
        fake = FakeMainStore({1: [('11:00', '11:40')]})   # 周一模板
        self._patch(monkeypatch, fake, weekday=1)
        assert main_window.lesson_times_for_today(saturday) == [
            ('11:00', '11:40')]

    def test_tomorrow_falls_back_to_weekly(self, monkeypatch):
        monday, tuesday = date(2026, 11, 2), date(2026, 11, 3)
        fake = FakeMainStore(
            {1: [('07:40', '08:20')], 2: [('08:00', '08:40')]},
            {monday: [('09:00', '09:40')]})
        self._patch(monkeypatch, fake)

        assert main_window.lesson_times_for_today(monday) == [('09:00', '09:40')]
        assert main_window.lesson_times_for_today(tuesday) == [('08:00', '08:40')]

    def test_weekly_helper_ignores_override(self, monkeypatch):
        """“原作息”基准只读周模板，不能被当天的覆盖污染。"""
        fake = FakeMainStore(
            {1: [('07:40', '08:20')]},
            {self.MONDAY: [('09:00', '09:40')]})
        self._patch(monkeypatch, fake)

        assert main_window.weekly_times_for_today(self.MONDAY) == [
            ('07:40', '08:20')]
        # 悬浮窗/提醒要的是“今天生效值”，仍然用覆盖
        assert main_window.lesson_times_for_today(self.MONDAY) == [
            ('09:00', '09:40')]

    def test_weekly_helper_settings_fallback(self, monkeypatch):
        fake = FakeMainStore({})
        self._patch(monkeypatch, fake,
                    settings={'lesson_times': [('06:50', '07:30')]})
        assert main_window.weekly_times_for_today(self.MONDAY) == [
            ('06:50', '07:30')]


# ------------------------------------------------ 「调整课表」窗口集成（openWn_classlist）

class FakeToday:
    """替掉 config 模块里的 import-time datetime，让"今天"固定为 DAY。"""

    def date(self):
        return DAY


class FakeChain:
    def __init__(self):
        self.played = []

    def play(self, widget):
        self.played.append(widget)


class FakePool:
    def __init__(self, results, chain):
        self.results = dict(results)
        self.classlist_chain = chain

    def __getitem__(self, key):
        return self.results[key]

    def __setitem__(self, key, value):
        self.results[key] = value


class FakeReminderEngine:
    def __init__(self):
        self.reload_calls = 0

    def reload(self):
        self.reload_calls += 1


class FakeMain(SingleDialogMixin):
    openWn_classlist = main_window.Main.openWn_classlist
    _after_classlist_edit = main_window.Main._after_classlist_edit


@pytest.fixture
def fake_main(qtbot, store, monkeypatch):
    import config as config_mod

    monkeypatch.setattr(main_window, 'shared_store', lambda: store)
    monkeypatch.setattr(main_window, 'today', FakeToday())
    monkeypatch.setattr(config_mod, 'get_today_weekday', lambda: None)

    model = PandasQItemModel(data=DataFrame({'周一': ['语文', '数学']}))
    chain = FakeChain()
    host = FakeMain()
    host.data = FakePool(
        {'model_classlist_today': model, 'classes': []}, chain)
    host.onduty_tv = QTableView()
    host.classlist_tv = QTableView()
    host.reminder_engine = FakeReminderEngine()
    host.chain = chain
    qtbot.addWidget(host.onduty_tv)
    qtbot.addWidget(host.classlist_tv)
    yield host
    dialog = getattr(host, 'wn_classlist', None)
    if dialog is not None:
        dialog.close()


class TestOpenClasslistDialog:
    WEEKLY = [('07:40', '08:20'), ('08:30', '09:10')]

    def _open(self, fake_main, store):
        store.save_lesson_times({DAY.isoweekday(): self.WEEKLY})
        fake_main.openWn_classlist(
            fake_main.data['model_classlist_today'].index(0, 0))
        return fake_main.wn_classlist

    def test_dialog_has_temp_schedule_panel(self, fake_main, store):
        dialog = self._open(fake_main, store)
        side = dialog.side_widget
        assert isinstance(side, TempScheduleEditor)
        assert side.row_count() == 2
        assert side.collect() == self.WEEKLY
        assert dialog.windowTitle() == '调整课表'

    def test_initial_values_use_todays_override(self, fake_main, store):
        override = [('08:00', '08:40'), ('08:50', '09:30')]
        store.save_lesson_time_overrides(DAY, override)
        dialog = self._open(fake_main, store)
        assert dialog.side_widget.collect() == override

    def test_save_persists_classlist_and_time_override(self, fake_main, store):
        dialog = self._open(fake_main, store)
        side = dialog.side_widget
        start_edit, end_edit = side.time_edits(0)
        start_edit.setTime(QTime(7, 30))
        end_edit.setTime(QTime(8, 10))

        dialog.on_finish()

        assert store.load_classlist_for_date(DAY) == ['语文', '数学']
        assert store.load_lesson_time_overrides(DAY) == [
            ('07:30', '08:10'), ('08:30', '09:10')]
        # 周模板没有被改
        assert store.load_lesson_times() == {DAY.isoweekday(): self.WEEKLY}
        assert fake_main.reminder_engine.reload_calls == 1
        assert fake_main.chain.played

    def test_existing_override_shown_but_original_is_weekly(
            self, fake_main, store):
        """有覆盖时面板显示覆盖值，但"原作息"基准仍是周模板。"""
        override = [('08:00', '08:40'), ('08:50', '09:30')]
        store.save_lesson_time_overrides(DAY, override)
        dialog = self._open(fake_main, store)
        side = dialog.side_widget

        assert side.collect() == override
        assert side.collect() != self.WEEKLY
        assert side.matches_original() is False

    def test_existing_override_kept_when_saved_directly(self, fake_main, store):
        """回归：有覆盖时打开课表，直接点完成不能把覆盖删掉。"""
        override = [('08:00', '08:40'), ('08:50', '09:30')]
        store.save_lesson_time_overrides(DAY, override)
        dialog = self._open(fake_main, store)

        dialog.on_finish()

        assert store.load_lesson_time_overrides(DAY) == override
        assert store.load_classlist_for_date(DAY) == ['语文', '数学']

    def test_restore_original_then_save_deletes_override(self, fake_main, store):
        """「恢复原作息」回到周模板；保存后面板等于原作息 → 删除覆盖。"""
        override = [('08:00', '08:40'), ('08:50', '09:30')]
        store.save_lesson_time_overrides(DAY, override)
        dialog = self._open(fake_main, store)
        side = dialog.side_widget

        side.reset_btn.click()

        assert side.collect() == self.WEEKLY
        assert side.matches_original() is True

        dialog.on_finish()

        assert store.load_lesson_time_overrides(DAY) == []
        assert store.load_classlist_for_date(DAY) == ['语文', '数学']

    def test_no_override_save_keeps_behaviour(self, fake_main, store):
        """无覆盖时面板=周模板，保存不产生覆盖（原有行为不变）。"""
        dialog = self._open(fake_main, store)
        side = dialog.side_widget

        assert side.collect() == self.WEEKLY
        assert side.matches_original() is True

        dialog.on_finish()

        assert store.load_lesson_time_overrides(DAY) == []
        assert store.load_classlist_for_date(DAY) == ['语文', '数学']

    def test_save_without_time_change_deletes_override(self, fake_main, store):
        store.save_lesson_time_overrides(DAY, self.WEEKLY)
        dialog = self._open(fake_main, store)

        dialog.on_finish()

        assert store.load_lesson_time_overrides(DAY) == []
        assert store.load_classlist_for_date(DAY) == ['语文', '数学']

    def test_invalid_time_keeps_dialog_open_and_saves_nothing(
            self, fake_main, store, monkeypatch):
        warnings = []
        import ui.window.table_editor as table_editor
        monkeypatch.setattr(
            table_editor.QMessageBox, 'warning',
            lambda parent, title, text: warnings.append((title, text)))

        dialog = self._open(fake_main, store)
        start_edit, end_edit = dialog.side_widget.time_edits(0)
        start_edit.setTime(QTime(9, 0))
        end_edit.setTime(QTime(8, 0))

        dialog.on_finish()

        assert warnings and warnings[0][0] == '保存失败'
        assert dialog.isVisible() is True
        assert not store.has_classlist_override(DAY)
        assert store.load_lesson_time_overrides(DAY) == []

    def test_cancel_does_not_save_or_reload(self, fake_main, store):
        dialog = self._open(fake_main, store)
        dialog.side_widget.time_edits(0)[0].setTime(QTime(7, 30))

        dialog.on_cancel()

        assert store.load_lesson_time_overrides(DAY) == []
        assert not store.has_classlist_override(DAY)
        assert fake_main.reminder_engine.reload_calls == 0
        assert fake_main.chain.played      # 界面仍然刷新（原有行为）


# ---------------------------------------------------------- 提醒引擎用当天覆盖

class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


class OverrideStore:
    def __init__(self, override=None):
        self.override = list(override or [])

    def load_lesson_times(self):
        return {1: [('07:40', '08:20')]}

    def load_lesson_time_overrides(self, day):
        return list(self.override)

    def load_classlist_for_date(self, day):
        return ['语文']


class LegacyStore:
    """没有覆盖接口的旧 store：引擎不能因此报错/不提醒。"""

    def load_lesson_times(self):
        return {1: [('07:40', '08:20')]}

    def load_classlist_for_date(self, day):
        return ['语文']


def _after_reminder():
    return R.normalize_reminder({
        'id': 'r-a', 'title': '擦黑板', 'enabled': True,
        'trigger': {'kind': R.KIND_AFTER, 'offset_minutes': 0,
                    'periods': 'all'},
        'dismiss': {'mode': R.MODE_AUTO, 'seconds': 8},
    })


def _make_engine(store, clock):
    cfg = {'reminders': [_after_reminder()],
           'reminder_sound': False, 'reminders_paused': False}

    def getter():
        return dict(cfg)

    def saver(new_cfg):
        cfg.update(new_cfg)

    engine = ReminderEngine(settings_getter=getter, save_settings=saver,
                            store=store, now=clock)
    engine.reload()
    return engine


class TestReminderEngineUsesOverride:
    MONDAY = date(2026, 12, 7)

    def test_override_moves_reminder_time(self):
        clock = Clock(datetime(2026, 12, 7, 8, 0))
        engine = _make_engine(OverrideStore([('09:00', '09:40')]), clock)

        clock.moment = datetime(2026, 12, 7, 8, 21)   # 周模板的下课时间
        assert engine.tick() == []

        clock.moment = datetime(2026, 12, 7, 9, 41)   # 覆盖里的下课时间
        hits = engine.tick()
        assert len(hits) == 1
        assert hits[0]['at'].strftime('%H:%M') == '09:40'

    def test_no_override_uses_weekly(self):
        clock = Clock(datetime(2026, 12, 7, 8, 0))
        engine = _make_engine(OverrideStore([]), clock)

        clock.moment = datetime(2026, 12, 7, 8, 21)
        hits = engine.tick()
        assert [h['at'].strftime('%H:%M') for h in hits] == ['08:20']

    def test_store_without_override_api_still_works(self):
        clock = Clock(datetime(2026, 12, 7, 8, 0))
        engine = _make_engine(LegacyStore(), clock)

        clock.moment = datetime(2026, 12, 7, 8, 21)
        hits = engine.tick()
        assert [h['at'].strftime('%H:%M') for h in hits] == ['08:20']
