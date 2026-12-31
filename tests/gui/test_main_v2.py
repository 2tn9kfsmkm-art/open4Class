"""v2 主界面的回归测试。

覆盖四类真机问题：
1. 课表/值日卡片双击必须能打开编辑器（旧代码传空索引直接 return）；
2. 主题色、校徽保存后必须在当前进程立即生效；
3. 开始菜单必须贴着可见的 v2 侧栏，而不是隐藏的旧侧栏 (0,0)；
4. 小屏 / 1080p / 4K 都要能把内容放下，应用网格按宽度改列数。
"""

from types import SimpleNamespace

import pytest
from pandas import DataFrame
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QLabel, QScrollArea, QTableView, QToolButton, QWidget,
)

from tools.PandasQModel import PandasQItemModel
from ui.window.main_v2 import MainV2


class FakeMain(QWidget):
    def __init__(self):
        super().__init__()
        self.data = {
            'model_classlist_today': PandasQItemModel(
                data=DataFrame({'周日': ['语文', '数学', '']})),
            'model_onduty_today': PandasQItemModel(
                data=DataFrame({'2026-12-06': ['袁紫凝 扫', '张宜芃 排']})),
            'applications': PandasQItemModel(
                data=DataFrame({'软件链接': ['U盘', 'WPS', '希沃白板', '浏览器'],
                                '路径': ['', '', '', '']})),
            'message_html': '<p>通知一</p><p>通知二</p>',
        }
        self.classlist_tv = QTableView(self)
        self.classlist_tv.setModel(self.data['model_classlist_today'])
        self.onduty_tv = QTableView(self)
        self.onduty_tv.setModel(self.data['model_onduty_today'])
        self.opened = []

    def _today_lesson_times(self):
        return [('08:00', '08:40'), ('08:50', '09:30')]

    def _today_courses(self):
        return ['语文', '数学', '']

    def openWn_classlist(self, index=None):
        self.opened.append(('classlist', index.data() if index is not None else None))

    def openWn_Onduty(self, index=None):
        self.opened.append(('onduty', index.data() if index is not None else None))

    def open_settings(self):
        self.opened.append(('settings', None))

    def openWn_random(self):
        self.opened.append(('random', None))

    def openWn_Message(self):
        self.opened.append(('message', None))

    def open_start_menu(self):
        self.opened.append(('start_menu', None))


@pytest.fixture
def v2(qtbot):
    main = FakeMain()
    main.resize(1600, 900)
    qtbot.addWidget(main)
    widget = MainV2(main)
    widget.setParent(main)
    widget.setGeometry(0, 0, 1600, 900)
    widget.show()
    main.show()
    qtbot.waitExposed(widget)
    widget.refresh()
    yield widget
    widget.close()


def _schedule_cards(v2):
    return [w for w in (v2._schedule_box.itemAt(i).widget()
                        for i in range(v2._schedule_box.count()))
            if w is not None and w.objectName() == 'v2Period']


class TestEditors:
    def test_empty_panels_allow_first_entry(self, v2, qtbot):
        for key in ('model_classlist_today', 'model_onduty_today'):
            v2.main.data[key] = PandasQItemModel(data=DataFrame({'今天': []}))
        v2.refresh()
        assert not _schedule_cards(v2)
        assert not v2._duty_box.count()
        qtbot.mouseDClick(v2._schedule_scroll.widget(), Qt.LeftButton)
        qtbot.mouseDClick(v2._duty_scroll.widget(), Qt.LeftButton)
        assert v2.main.opened[-2:] == [('classlist', None), ('onduty', None)]

    def test_schedule_double_click_opens_with_index(self, v2):
        card = _schedule_cards(v2)[0]
        assert card is not None
        card.mouseDoubleClickEvent(None)          # 第一张 = 语文
        assert v2.main.opened[-1] == ('classlist', '语文')

    def test_duty_double_click_opens_with_index(self, v2):
        row = v2._duty_box.itemAt(0).widget()
        assert row is not None
        row.mouseDoubleClickEvent(None)
        assert v2.main.opened[-1] == ('onduty', '袁紫凝 扫')

    @pytest.mark.parametrize("current", [False, True])
    def test_schedule_card_has_contrast(self, v2, current, monkeypatch):
        """回归：容器内联样式曾把卡片/文字打回默认色，白字白底看不见。"""
        from ui.tokens import COLORS
        monkeypatch.setattr(v2, '_lesson_window', lambda: (1,) if current else None)
        v2._refresh_schedule()
        card = _schedule_cards(v2)[0]
        assert 'background' in card.styleSheet()
        labels = card.findChildren(QLabel)
        assert labels
        # 紧凑单行卡片必须容得下最高文字和上下留白，不能叠字
        need = max(lbl.fontMetrics().height() for lbl in labels) + 8
        assert card.height() >= need
        colors = ' '.join(lbl.styleSheet() for lbl in labels)
        if current:
            assert 'background: #FFFFFF' in card.styleSheet()
            assert COLORS['primary-deep'].upper() in colors.upper()
            assert '#FFFFFF' not in colors.upper()
        else:
            assert 'background: rgba(' in card.styleSheet()
            assert '#FFFFFF' in colors.upper()
        # 侧栏底色必须是「只命中容器」的规则，不能是不带选择器的内联样式
        assert 'QWidget#v2Schedule' in v2.schedule_wrap.styleSheet()
        assert v2.sidebar.objectName() == 'v2Schedule'

    def test_schedule_click_after_model_replacement_uses_new_model(self, v2):
        # 模拟编辑器保存后 chain.play 换了一个新 model
        new_model = PandasQItemModel(data=DataFrame({'周日': ['物理', '化学']}))
        v2.main.data['model_classlist_today'] = new_model
        v2.main.classlist_tv.setModel(new_model)
        v2._signature = None
        v2.refresh()
        card = _schedule_cards(v2)[0]
        card.mouseDoubleClickEvent(None)
        assert v2.main.opened[-1] == ('classlist', '物理')


class TestLiveSettings:
    def test_theme_applies_in_process(self, v2):
        from ui.tokens import set_primary, COLORS

        set_primary('#1F6FEB')
        try:
            v2.apply_theme()
            # 主色用于课表导航，顶部信息区保持浅色背景。
            assert v2.schedule_wrap.palette().window().color().name().upper() == '#1F6FEB'
            assert '#1F6FEB' in v2.styleSheet().upper()
        finally:
            set_primary(COLORS['primary'])

    def test_logo_reloads_in_process(self, v2, monkeypatch):
        from pathlib import Path

        logo = Path('.tmp-test-school-logo.png')
        pix = QPixmap(80, 40)
        pix.fill('#123456')
        assert pix.save(str(logo), 'PNG')
        try:
            import ui.window.main_v2 as mod
            monkeypatch.setattr(mod, 'school_logo_path', lambda: str(logo))
            v2.refresh_logo()
            assert v2._logo_key is not None
            assert v2._logo_key[0] == str(logo)
            assert not v2.logo_lbl.pixmap().isNull()
        finally:
            logo.unlink(missing_ok=True)

    def test_school_and_class_text_refresh(self, v2, monkeypatch):
        import ui.window.main_v2 as mod
        monkeypatch.setattr(
            mod, 'load_user_settings',
            lambda: {'school_name': '测试中学', 'class_full_name': '高一（1）班'})
        v2.apply_theme()
        assert v2.school_lbl.text() == '测试中学'
        assert v2.class_lbl.text() == '高一（1）班'


class TestAppGrid:
    def test_single_click_launches_once(self, v2, qtbot, monkeypatch):
        launched = []
        monkeypatch.setattr(v2, '_launch_app', launched.append)
        tiles = lambda: [t for t in v2.findChildren(QToolButton, 'v2App') if t.isVisible()]
        qtbot.waitUntil(lambda: bool(tiles()))
        tile = tiles()[0]
        qtbot.mouseClick(tile, Qt.LeftButton)
        assert launched == [tile.app_name]
        assert any(label.text() == '单击图标即可启动'
                   for label in v2._app_frame.findChildren(QLabel, 'v2PanelSub'))

    def test_4k_icons_and_logo_scale_with_window(self, v2, qtbot):
        v2.parentWidget().resize(3840, 2160)
        v2.resize(3840, 2160)
        qtbot.wait(20)
        v2.refresh()
        qtbot.wait(20)
        tiles = [tile for tile in v2.findChildren(QToolButton, 'v2App') if tile.isVisible()]
        assert tiles
        for tile in tiles:
            size = tile.iconSize()
            assert size.width() > 100
            assert tile.icon().pixmap(size).width() == size.width()
        assert v2.logo_lbl.pixmap().height() > 100

    @pytest.mark.parametrize('name', ['WPS', '希沃白板'])
    def test_fallback_glyph_has_clear_margins(self, qtbot, name):
        from ui.window.main_v2 import _IconTile

        tile = _IconTile(name, '', 0, icon_px=130)
        qtbot.addWidget(tile)
        image = tile.icon().pixmap(tile.iconSize()).toImage()
        pixels = [(x, y) for x in range(image.width()) for y in range(image.height())
                  if image.pixelColor(x, y).red() > 230]
        assert pixels
        assert all(8 <= x < image.width() - 8 and 8 <= y < image.height() - 8
                   for x, y in pixels)

    def test_missing_exe_falls_back_to_letter_icon(self, qapp):
        from ui.window.main_v2 import _IconTile

        tile = _IconTile('WPS', r'C:\Users\seewo\AppData\Local\Kingsoft\WPS Office\ksolaunch.exe', 1)
        assert not tile.icon().isNull()
        assert tile.text() == 'WPS'

    def test_three_columns_are_fixed(self, v2):
        v2.setGeometry(0, 0, 1920, 1080)
        v2._responsive_key = None
        v2._apply_responsive_metrics()
        assert v2._app_columns(['U盘', 'WPS']) == 3
        assert v2._app_columns(['Calculator Suite', 'DeepSeek Harness',
                                'Visual Studio Code']) == 3

    def test_app_tiles_are_equal_width(self, v2):
        v2.setGeometry(0, 0, 1920, 1080)
        v2._responsive_key = None
        v2._app_sig = None
        v2._apply_responsive_metrics()
        v2.refresh()
        grid = v2.findChild(QWidget, 'v2AppGrid')
        tiles = grid.findChildren(QToolButton)
        assert len(tiles) == 4
        widths = {tile.width() for tile in tiles}
        assert len(widths) == 1                 # 等宽
        # 第 4 个图标回到第一列，和第一个 x 相同
        assert tiles[3].x() == tiles[0].x()


class TestLayoutDetails:
    def test_top_bar_holds_class_clock_and_countdowns(self, v2):
        v2.refresh()
        # 顶部通栏贯穿整个窗口，班级/日期/时间/倒计时都在里面
        assert v2._top_bar.width() == v2.width()
        for label in (v2.school_lbl, v2.class_lbl, v2.clock_date,
                      v2.clock_time, v2._cd_box.itemAt(0).widget()):
            assert v2._top_bar.isAncestorOf(label)
        # 进度条上方只有一行（不再有单独的第二行课程状态）
        assert v2._top_content_box.count() == 1
        # 左侧只留班级名，学校名隐藏
        assert not v2.school_lbl.isVisible()
        assert v2.class_lbl.isVisible()
        # 应用回到中左栏：值日下面、随机点名上面
        assert v2._mid.isAncestorOf(v2._app_frame)
        assert v2._mid_box.indexOf(v2._app_frame) == 1
        assert not v2.sidebar.isAncestorOf(v2._app_frame)
        # 右栏已取消， sidebar 现在指左侧红色导航栏
        assert v2.sidebar is v2.schedule_wrap
        assert v2.sidebar.objectName() == 'v2Schedule'
        # 历史遗留的设置按钮删除
        assert not hasattr(v2, 'settings_btn')
        # 校徽在校徽容器里、位于左栏
        assert v2.sidebar.isAncestorOf(v2.logo_lbl)

    @pytest.mark.parametrize('width,height', [
        (1024, 640), (1280, 720), (1536, 864), (1920, 1080), (3840, 2160),
    ])
    def test_schedule_adapts_to_period_count(self, v2, qtbot, width, height):
        v2.resize(width, height)
        scroll = v2._schedule_scroll
        for count in (6, 11, 2):
            courses = ['语文'] * (count - 1) + ['晚自习']
            v2.main.data['model_classlist_today'] = PandasQItemModel(
                data=DataFrame({'x': courses}))
            v2.refresh()
            qtbot.wait(20)
            v2.refresh()
            cards = _schedule_cards(v2)
            assert len(cards) == count
            assert scroll.verticalScrollBar().maximum() == 0
            names = [card.findChild(QLabel, 'v2PeriodName') for card in cards]
            assert len({name.x() for name in names}) == 1
            assert all(name.height() >= name.sizeHint().height() for name in names)
            if count == 6:
                font = names[0].font().pointSizeF()
            else:
                assert names[0].font().pointSizeF() == font

    def test_twelve_schedule_periods_fit_at_1080p(self, v2):
        from PySide6.QtWidgets import QScrollArea

        courses = ['语文', '数学', '英语', '物理', '化学', '生物',
                   '政治', '历史', '地理', '体育', '晚自习', '班会']
        times = [(f'{8 + i:02d}:00', f'{8 + i:02d}:40') for i in range(12)]
        v2.setGeometry(0, 0, 1920, 1080)
        v2.main.data['model_classlist_today'] = PandasQItemModel(
            data=DataFrame({'x': courses}))
        v2.main.classlist_tv.setModel(v2.main.data['model_classlist_today'])
        v2.main._today_lesson_times = lambda: times
        v2.main._today_courses = lambda: courses
        for attr in ('_signature', '_responsive_key', '_app_sig', '_duty_sig',
                     '_msg_sig', '_cd_sig', '_logo_key'):
            setattr(v2, attr, None)
        v2._apply_responsive_metrics()
        v2.refresh()

        cards = [w for w in
                 (v2._schedule_box.itemAt(i).widget()
                  for i in range(v2._schedule_box.count()))
                 if w is not None and w.objectName() == 'v2Period']
        assert len(cards) == 12
        scroll = v2.findChild(QScrollArea, 'v2ScheduleScroll')
        assert v2._schedule_box.sizeHint().height() <= scroll.viewport().height()

    def test_schedule_block_is_vertically_centered(self, v2, qtbot):
        # 课表是“整块竖直居中”，不是逐个标签水平居中
        card = _schedule_cards(v2)[0]
        by_name = {lbl.objectName(): lbl for lbl in card.findChildren(QLabel)}
        assert not (by_name['v2PeriodName'].alignment()
                    & Qt.AlignmentFlag.AlignHCenter)
        # 首尾都是弹簧，中间才是卡片
        assert v2._schedule_box.itemAt(0).spacerItem() is not None
        assert v2._schedule_box.itemAt(
            v2._schedule_box.count() - 1).spacerItem() is not None
        qtbot.wait(20)
        scroll = v2.findChild(QScrollArea, 'v2ScheduleScroll')
        inner = scroll.widget()
        cards = [w for w in (v2._schedule_box.itemAt(i).widget()
                             for i in range(v2._schedule_box.count()))
                 if w is not None and w.objectName() == 'v2Period']
        top_gap = cards[0].mapTo(inner, QPoint(0, 0)).y()
        last = cards[-1]
        bottom_gap = inner.height() - (
            last.mapTo(inner, QPoint(0, 0)).y() + last.height())
        assert abs(top_gap - bottom_gap) <= 4

    def test_clock_is_centered_at_wide_width(self, v2, qtbot):
        v2.setGeometry(0, 0, 1920, 1080)
        v2._responsive_key = None
        v2._apply_responsive_metrics()
        v2.refresh()
        qtbot.wait(20)
        center = v2.findChild(QWidget, 'v2TopCenter')
        assert abs(center.mapTo(v2, center.rect().center()).x()
                   - v2.width() // 2) <= 2

    def test_schedule_fonts_shrink_with_sidebar(self, v2, qtbot):
        sizes = {}
        for width, height in ((1920, 1080), (1024, 640)):
            v2.setGeometry(0, 0, width, height)
            v2._responsive_key = None
            v2._signature = None
            v2._apply_responsive_metrics()
            v2.refresh()
            qtbot.wait(10)
            card = _schedule_cards(v2)[0]
            labels = {lbl.objectName(): lbl for lbl in card.findChildren(QLabel)}
            # 标题框必须容得下真实字高，否则「课 表」会被上下裁掉
            assert v2._schedule_head.height() >= (
                v2._schedule_head.fontMetrics().height() + 4)
            sizes[width] = (v2._schedule_head.font().pointSizeF(),
                            labels['v2PeriodName'].font().pointSizeF())
        assert sizes[1024][0] < sizes[1920][0]
        assert sizes[1024][1] < sizes[1920][1]

    def test_progress_bar_is_above_text_row(self, v2, qtbot):
        qtbot.wait(20)
        bar_y = v2.progress.mapTo(v2, QPoint(0, 0)).y()
        for label in (v2.class_lbl, v2.clock_date, v2.progress_title):
            assert bar_y < label.mapTo(v2, QPoint(0, 0)).y()

    @pytest.mark.parametrize('width', [1024, 1280, 1920, 3840])
    def test_clock_stays_centered_between_groups(self, v2, qtbot, monkeypatch, width):
        import ui.window.main_v2 as mod
        monkeypatch.setattr(v2, '_refresh_progress', lambda: None)
        v2._course_text = ('下一节·物理·还有5分钟', '下一节·物理·5分钟')
        cfg = {'class_full_name': '高三（8）班', 'countdowns': [
            {'label': label, 'date': '2028-06-07'} for label in ('高考', '春季学业水平考试')]}
        monkeypatch.setattr(mod, 'load_user_settings', lambda: cfg)
        v2.resize(width, 720)
        v2.refresh()
        qtbot.wait(20)
        center = v2._top_center_widget
        assert abs(center.mapTo(v2, center.rect().center()).x() - width // 2) <= 2
        labels = [v2.class_lbl, v2.clock_date, v2.clock_week, v2.clock_time,
                  v2.clock_seconds, v2.progress_title]
        labels.extend(v2._cd_box.itemAt(i).widget() for i in range(v2._cd_box.count()))
        end = 0
        for label in labels:
            if label.isVisible():
                x = label.mapTo(v2, QPoint()).x()
                assert x >= end
                end = x + label.width()
        assert end <= width
        assert v2._cd_box.itemAt(0).widget().isVisible()
        if width == 1024:
            assert not v2._cd_box.itemAt(1).widget().isVisible()

    def test_app_panel_reserves_three_rows(self, v2):
        tiles = v2.findChildren(QToolButton)
        row_h = max(tile.sizeHint().height() for tile in tiles)
        assert v2._app_frame.height() >= 3 * row_h

    def test_message_add_button_opens_editor(self, v2):
        v2.msg_add_btn.click()
        assert v2.main.opened[-1] == ('message', None)

    def test_message_card_shows_title_body_author_time(self, v2):
        from datetime import datetime

        from core.models import MessageEntry

        v2.main.data['messages'] = [MessageEntry(
            7, '考试通知', '明天带齐文具', '班主任',
            datetime(2026, 12, 9, 8, 30))]
        v2._msg_sig = None
        v2._refresh_messages()

        texts = [lbl.text() for lbl in v2.findChildren(QLabel, 'v2MsgMeta')]
        assert any('班主任' in text and '2026-12-09 08:30' in text
                   for text in texts)
        assert any(lbl.text() == '考试通知'
                   for lbl in v2.findChildren(QLabel, 'v2MsgTitle'))

    def test_message_size_persists_and_keeps_full_text(self, v2, monkeypatch, qtbot):
        from datetime import datetime
        from core.models import MessageEntry
        import ui.window.main_v2 as mod

        cfg = {'other': 'preserved'}
        monkeypatch.setattr(mod, 'load_user_settings', lambda: cfg.copy())
        monkeypatch.setattr(mod, 'save_user_settings', cfg.update)
        text = '明天带齐文具。' * 45 + '最后一行 <作业>'
        v2.main.data['messages'] = [MessageEntry(7, '通知', text, '老师', datetime.now())]
        v2.refresh()
        for button, size in [(v2.msg_smaller, 14), (v2.msg_larger, 17),
                             (v2.msg_larger, 20), (v2.msg_larger, 24)]:
            button.click()
            qtbot.wait(10)
            body = v2._msg_box.itemAt(0).widget().findChild(QLabel, 'v2MsgBody')
            assert body.font().pointSize() == size
            assert '最后一行 &lt;作业&gt;' in body.text()
            assert cfg == {'other': 'preserved', 'message_font_pt': size}
        assert not v2.msg_larger.isEnabled()
        reopened = MainV2(v2.main)
        qtbot.addWidget(reopened)
        assert not reopened.msg_larger.isEnabled()

    def test_random_row_is_compact_single_line(self, v2):
        assert v2._rand_frame.height() <= v2._px(96)
        v2.random_btn.click()
        assert v2.main.opened[-1] == ('random', None)

    @pytest.mark.parametrize('width,height', [(1024, 640), (1920, 1080), (2560, 1515)])
    def test_middle_positions_survive_duty_changes(self, v2, qtbot, width, height):
        from config import QSS_DIR
        from tools.qss2qt import setQss
        setQss(QSS_DIR + 'v2_main.qss', v2)
        v2.resize(width, height)
        positions = set()
        for count in (2, 5, 6, 7, 2):
            rows = [f'同学{i} 扫' for i in range(count)]
            model = PandasQItemModel(data=DataFrame({'x': rows}))
            v2.main.data['model_onduty_today'] = model
            v2.main.onduty_tv.setModel(model)
            v2.refresh()
            qtbot.wait(20)
            v2.refresh()
            qtbot.wait(20)
            positions.add((v2._app_frame.y(), v2._rand_frame.y()))
            assert v2._rand_frame.geometry().bottom() < v2._mid.height()
            assert v2._duty_scroll.verticalScrollBar().maximum() == 0
            assert v2._duty_box.count() == count
            last = v2._duty_box.itemAt(count - 1).widget()
            qtbot.mouseDClick(last, Qt.MouseButton.LeftButton)
            assert v2.main.opened[-1] == ('onduty', rows[-1])
            if width == 1024 and count == 7:
                assert v2._duty_box.itemAt(1).widget().x() > 0
        assert len(positions) == 1


@pytest.fixture
def display_window(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMainWindow
    from ui.window import main_window as mod
    from ui.window.main_v2 import install_v2_layout

    class DisplayWindow(mod.Main):
        def __init__(self):
            QMainWindow.__init__(self)
            self.setCentralWidget(QWidget())
            self._really_quit = True
            self.data = {}
            self.resize(1200, 800)
            install_v2_layout(self)

        resizeEvent = QMainWindow.resizeEvent
        _today_courses = FakeMain._today_courses
        _today_lesson_times = FakeMain._today_lesson_times

    settings = {}
    monkeypatch.setattr(mod, 'load_user_settings', lambda: settings.copy())
    monkeypatch.setattr(mod, 'save_user_settings', settings.update)
    monkeypatch.setattr(mod, 'force_foreground', lambda *a, **kw: None)
    win = DisplayWindow()
    qtbot.addWidget(win)
    return win, settings


def test_fullscreen_controls_and_restore(display_window, qtbot):
    win, _ = display_window
    win.show_startup_mode()
    qtbot.waitExposed(win)
    win.activateWindow()
    qtbot.waitUntil(win.isActiveWindow)
    assert win.isFullScreen()
    qtbot.keyClick(win, Qt.Key.Key_Escape)
    assert win.isFullScreen()
    qtbot.keyClick(win, Qt.Key.Key_F11)
    assert win.isMaximized()
    qtbot.waitUntil(win.updatesEnabled)
    bar = win._v2._top_bar
    qtbot.mouseDClick(win._v2.clock_time, Qt.MouseButton.LeftButton)
    assert not win.isFullScreen()
    qtbot.mouseDClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(3, bar.height() // 2))
    assert win.isFullScreen()
    win.showMinimized()
    win._restore_from_mini()
    assert win.isFullScreen() and not win.isMinimized()
    win.open_start_menu()
    button = next(b for b in win._start_menu.buttons if b.text() == '退出全屏')
    button.click()
    assert win.isMaximized()


def test_fullscreen_remeasures_after_return(display_window, qtbot):
    win, _ = display_window
    win.showFullScreen()
    qtbot.waitExposed(win)
    for _ in range(3):
        win.showMinimized()
        win._restore_from_mini()
        # 模拟系统恢复时留下旧的像素尺寸，中央区域没有再次触发 Resize。
        win._v2.resize(3840, 2160)
        qtbot.waitUntil(lambda: win._v2.geometry() == win.centralWidget().rect())
        assert win.isFullScreen() and not win.isMinimized()
        assert win._v2._responsive_key[:2] == (win.centralWidget().width(), win.centralWidget().height())


def test_display_preferences_and_normal_restore(display_window, qtbot):
    win, cfg = display_window
    cfg['startup_display'] = 'maximized'
    win.show_startup_mode()
    assert win.isMaximized()
    win.showNormal()
    qtbot.waitUntil(win.updatesEnabled)
    area = win.screen().availableGeometry()
    assert win.width() >= area.width() * .85
    assert win.height() >= area.height() * .85
    win.resize(710, 510)
    previous = win.size()
    win.toggle_fullscreen()
    win.toggle_fullscreen()
    qtbot.waitUntil(win.updatesEnabled)
    assert not win.isFullScreen() and not win.isMaximized()
    assert win.size() == previous
    cfg['startup_display'] = 'remember'
    win.remember_display_mode()
    assert cfg['last_fullscreen'] is False
    win.show_startup_mode()
    assert win.isMaximized()
    win.toggle_fullscreen()
    win.showMinimized()
    win.remember_display_mode()
    assert cfg['last_fullscreen'] is True


def test_desktop_bar_lifecycle(display_window, qtbot, monkeypatch):
    from ui.window.desktop_bar import DesktopBar
    from ui.window.mini_window import MiniController

    class FakeShell:
        registered = False
        callback = 0xC001
        taskbar_created = 0xC002

        def reserve(self, hwnd, width, height):
            self.registered = True
            return (0, 0, width, height)

        def remove(self, hwnd):
            self.registered = False

    win, _ = display_window
    win.show_startup_mode()
    qtbot.waitExposed(win)
    shell = FakeShell()
    mini = win.mini = MiniController(win._today_courses, lambda: [],
                                    win._today_lesson_times, win._restore_from_mini)
    mini.desktop = DesktopBar(win, shell)
    qtbot.addWidget(mini.desktop)
    mini.configure_desktop(win, True)
    monkeypatch.setattr('ui.component.winutil.foreground_is_fullscreen', lambda: False)
    win.showMinimized()
    win._poll_mini()
    assert shell.registered and mini.desktop.isVisible() and mini.chip.isVisible()
    assert not mini.legacy_bar.isVisible()
    assert mini.desktop.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    monkeypatch.setattr('ui.component.winutil.foreground_is_fullscreen', lambda: True)
    win._poll_mini()
    assert not shell.registered and not mini.desktop.isVisible()
    assert mini.chip.isVisible()
    monkeypatch.setattr('ui.component.winutil.foreground_is_fullscreen', lambda: False)
    win._poll_mini()
    assert shell.registered
    mini.chip.clicked.emit()
    assert not shell.registered and not mini.is_visible()
    assert win.isFullScreen() and not win.isMinimized()
    mini.configure_desktop(win, False)
    mini.show_all()
    assert mini.legacy_bar.isVisible() and not shell.registered
    mini.hide_all()


class TestStartMenuAnchor:
    def test_menu_uses_visible_v2_sidebar(self, monkeypatch):
        from ui.window.main_window import Main

        host = QWidget()
        host.resize(1200, 800)
        side = QWidget(host)
        side.setGeometry(860, 0, 340, 800)
        logo = QWidget(side)
        logo.setGeometry(0, 700, 340, 80)
        side.show()
        host.show()

        legacy = QWidget(host)                  # 旧侧栏：隐藏且几何为 0
        legacy.setGeometry(0, 0, 0, 0)
        legacy.hide()

        shown = {}

        class FakeMenu:
            def __init__(self, **kwargs):
                self.on_closed = None

            def show_over(self, top_left, width, height):
                shown['top_left'] = top_left
                shown['width'] = width
                shown['height'] = height

        monkeypatch.setattr('ui.component.start_menu.StartMenu', FakeMenu)

        fake = SimpleNamespace(
            _menu_closed_at=0.0,
            _start_menu=None,
            _v2=SimpleNamespace(sidebar=side, logo_lbl=logo),
            sidebar_wg=legacy,
            icon_l=logo,
            open_settings=lambda: None,
            showMinimized=lambda: None,
            quit_app=lambda: None,
        )
        Main.open_start_menu(fake)

        assert shown['top_left'] == side.mapToGlobal(QPoint(0, 0))
        assert shown['width'] == side.width()
        assert shown['height'] == side.height() - (logo.height() + 24)


class TestProgressBar:
    @pytest.mark.parametrize('width, expected', [(1920, 10), (3840, 20)])
    def test_progress_thickness(self, v2, width, expected):
        v2.resize(width, width * 9 // 16)
        v2._fit_top_bar()
        assert v2.progress.height() == expected


    def test_range_matches_percentage(self, v2):
        assert v2.progress.minimum() == 0
        assert v2.progress.maximum() == 100

    def test_refresh_interval_matches_floating_window(self, v2):
        assert v2._timer.interval() == 500

    def test_progress_keeps_fractional_value(self, v2):
        v2.progress.setValue(37.4)
        assert abs(v2.progress._value - 37.4) < 0.01
        assert v2.progress.value() == 37

    def test_value_moves_inside_current_lesson(self, v2):
        from datetime import datetime, timedelta

        now = datetime.now()
        start = (now - timedelta(minutes=10)).strftime('%H:%M')
        end = (now + timedelta(minutes=10)).strftime('%H:%M')
        v2.main._today_lesson_times = lambda: [(start, end)]
        v2.main._today_courses = lambda: ['语文']

        v2._refresh_progress()

        assert '语文' in v2.progress_title.text()
        assert 35 <= v2.progress.value() <= 65      # 大约走到一半

    def _freeze_time(self, monkeypatch, hh, mm=0):
        from datetime import datetime

        import ui.window.main_v2 as mod

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls):
                return cls(2026, 12, 8, hh, mm, 0)

        monkeypatch.setattr(mod, 'datetime', FrozenDateTime)
        v2_times = [('08:00', '08:40'), ('08:50', '09:30')]
        return v2_times

    def test_remaining_minutes(self, v2, monkeypatch):
        self._freeze_time(monkeypatch, 8, 28)
        v2._refresh_progress()
        assert v2.progress_title.text() == '语文·剩12分钟'

    def test_break_shows_next_subject(self, v2, monkeypatch):
        times = self._freeze_time(monkeypatch, 8, 45)
        v2.main._today_lesson_times = lambda: times
        v2.main._today_courses = lambda: ['语文', '数学']

        v2._refresh_progress()

        assert v2.progress_title.text() == '下一节·数学·还有5分钟'
        assert not v2.progress_time.isVisible()
        assert not v2.next_pill.isVisible()
        assert 45 <= v2.progress.value() <= 55       # 08:40–08:50 已过一半

    def test_after_school_shows_finished(self, v2, monkeypatch):
        times = self._freeze_time(monkeypatch, 10, 0)
        v2.main._today_lesson_times = lambda: times
        v2.main._today_courses = lambda: ['语文', '数学']

        v2._refresh_progress()

        assert v2.progress_title.text() == '放学'
        assert not v2.progress_time.isVisible()
        assert not v2.next_pill.isVisible()

    def test_before_school_shows_first_lesson(self, v2, monkeypatch):
        times = self._freeze_time(monkeypatch, 7, 30)
        v2.main._today_lesson_times = lambda: times
        v2.main._today_courses = lambda: ['语文', '数学']

        v2._refresh_progress()

        assert v2.progress_title.text() == '早读前'
        assert not v2.next_pill.isVisible()

    def test_date_time_week_share_one_line(self, v2, monkeypatch):
        self._freeze_time(monkeypatch, 12, 30)
        v2._refresh_clock()
        assert v2.clock_date.text() == '12月8日'
        assert '\n' not in v2.clock_date.text()
        assert v2.clock_week.text() == '星期二'
        assert v2.clock_time.text() == '12:30'
        assert v2.clock_seconds.text() == ':00'


class TestSettingsLiveRefresh:
    """设置页保存后必须直接调用到主窗口的换肤/换图标，不能等重启。"""

    def test_general_save_calls_host_theme_and_logo(self, qtbot, monkeypatch):
        from ui.window.settings_window import GeneralWidget

        from config import load_user_settings as real_load

        cfg = dict(real_load())        # 用真实配置副本，保证各 Tab 都能加载
        cfg['theme_color'] = '#9B0D14'
        monkeypatch.setattr('ui.window.settings_window.load_user_settings',
                            lambda: dict(cfg))
        monkeypatch.setattr('ui.window.settings_window.save_user_settings',
                            lambda value: cfg.update(value))

        class Host(QWidget):
            def __init__(self):
                super().__init__()
                self.calls = []

            def apply_theme(self):
                self.calls.append('theme')

            def refresh_logo(self):
                self.calls.append('logo')

        host = Host()
        qtbot.addWidget(host)
        widget = GeneralWidget(host)
        qtbot.addWidget(widget)
        widget.show()

        widget._theme_pending = '#1F6FEB'
        widget.save()

        assert host.calls == ['theme', 'logo']
        assert cfg['theme_color'] == '#1F6FEB'


class TestMainEditorFallback:
    """v2 只给节次时，即使拿不到索引也必须能打开编辑器。"""

    def test_open_classlist_without_index(self, qtbot, monkeypatch):
        from PySide6.QtWidgets import QDialog

        from ui.window.main_window import Main

        model = PandasQItemModel(data=DataFrame({'周日': ['语文', '数学']}))
        tv = QTableView()
        tv.setModel(model)
        created = {}

        class FakeEditor(QDialog):
            def __init__(self, *args, **kwargs):
                super().__init__()
                created['selected'] = kwargs.get('selected_index')
                created['title'] = kwargs.get('title')

        monkeypatch.setattr('ui.window.main_window.TableEditor', FakeEditor)

        host = SimpleNamespace(
            data={'model_classlist_today': model, 'classes': ['语文', '数学']},
            classlist_tv=tv,
            onduty_tv=QTableView(),
            reuse_dialog=lambda name: False,
            track_dialog=lambda name, dlg: setattr(host, name, dlg) or dlg,
            _after_classlist_edit=lambda *a: None,
        )
        Main.openWn_classlist(host, None)

        assert created['title'] == '调整课表'
        assert created['selected']                 # 第一节课被选中
        assert 'wn_classlist' in vars(host)


class TestResponsive:
    @pytest.mark.parametrize('size, minimum_cols', [
        ((1024, 640), 2),
        ((1366, 768), 2),
        ((1920, 1080), 3),
        ((3840, 2160), 3),
    ])
    def test_layout_stays_inside_window(self, v2, size, minimum_cols):
        width, height = size
        v2.setGeometry(0, 0, width, height)
        v2._apply_responsive_metrics()
        v2._responsive_key = None               # 强制重算同一尺寸
        v2._apply_responsive_metrics()

        assert v2.width() == width
        assert v2.height() == height
        assert v2._app_columns() >= minimum_cols
        # 顶栏必须容得下标题和三行内容
        assert v2._top_bar.height() >= v2.progress_title.sizeHint().height()
        # 左右栏不能为 0，也不能把中间挤没
        assert v2.schedule_wrap.width() > 0
        assert v2.sidebar.width() > 0
        assert v2._mid.width() > 0
        # 课表卡片不超出滚动区宽度
        card = _schedule_cards(v2)[0]
        assert card.width() <= v2._schedule_box.geometry().width() + 2

    def test_app_grid_columns_change_with_width(self, v2):
        v2.setGeometry(0, 0, 1024, 640)
        v2._apply_responsive_metrics()
        narrow = v2._app_columns()
        v2.setGeometry(0, 0, 1920, 1080)
        v2._apply_responsive_metrics()
        wide = v2._app_columns()
        assert narrow <= wide
