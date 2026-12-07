"""右下角提醒卡片：多条合成一个清单、勾掉带动画移出、清空淡出关闭。"""

import pytest
from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtWidgets import QApplication

from core import reminder as R
from ui import tokens
from ui.window.reminder_card import ReminderCard, choose_card_position


def entry(key, title, *, note='', mode=R.MODE_AUTO, seconds=8,
          unconfirmed=R.UNCONFIRMED_KEEP, retry=2):
    return {
        'key': key,
        'reminder': {
            'id': key, 'title': title, 'note': note,
            'trigger': {'kind': R.KIND_AFTER, 'offset_minutes': 0, 'periods': 'all'},
            'dismiss': {'mode': mode, 'seconds': seconds,
                        'unconfirmed': unconfirmed, 'retry_minutes': retry},
        },
    }


@pytest.fixture
def card(qtbot):
    widget = ReminderCard()
    qtbot.addWidget(widget)
    yield widget
    widget.close()


class TestAddAndCheck:
    def test_add_two_rows(self, card):
        card.add_items([entry('a', '擦黑板'), entry('b', '交作业')])
        assert card.row_count() == 2
        assert card.isVisible()
        assert card.count_l.text() == '2 项'

    def test_single_row_hides_count_badge(self, card):
        card.add_items([entry('a', '擦黑板')])
        assert card.count_l.isHidden()

    def test_duplicate_key_is_ignored(self, card):
        card.add_items([entry('a', '擦黑板')])
        card.add_items([entry('a', '擦黑板')])
        assert card.row_count() == 1

    def test_check_removes_row_after_animation(self, card, qtbot):
        card.add_items([entry('a', '擦黑板'), entry('b', '交作业')])
        card._rows['a'].check.setChecked(True)
        # 动画进行中：行还在（不"啪"地消失）
        assert card.row_count() == 2
        qtbot.waitUntil(lambda: card.row_count() == 1, timeout=2000)
        assert card.keys() == ['b']

    def test_last_check_keeps_window_then_hides(self, card, qtbot):
        card.add_items([entry('a', '擦黑板')])
        card._rows['a'].check.setChecked(True)
        # 关窗也是渐隐：勾掉瞬间窗口仍然可见
        assert card.row_count() == 1
        assert card.isVisible()
        with qtbot.waitSignal(card.cleared, timeout=2000):
            qtbot.waitUntil(lambda: card.row_count() == 0, timeout=2000)
        assert not card.isVisible()

    def test_dismiss_all(self, card, qtbot):
        card.add_items([entry('a', '擦黑板'), entry('b', '交作业')])
        card.dismiss_all()
        qtbot.waitUntil(lambda: card.row_count() == 0, timeout=2000)

    def test_finished_item_carries_reminder_payload(self, card, qtbot):
        """主窗口靠这个信号判断"是不是一次性提醒，要不要从列表删掉"。"""
        card.add_items([entry('a', '擦黑板')])
        captured = []
        card.item_finished.connect(captured.append)
        card._rows['a'].check.setChecked(True)
        qtbot.waitUntil(lambda: bool(captured), timeout=2000)
        assert captured[0]['reminder']['id'] == 'a'
        assert captured[0]['reminder']['trigger']['kind'] == R.KIND_AFTER


class TestAutoMode:
    def test_auto_mode_counts_down_and_disappears(self, card, qtbot):
        card.add_items([entry('a', '擦黑板', mode=R.MODE_AUTO, seconds=3)])
        row = card._rows['a']
        assert '3' in row.state_l.text()
        for _ in range(3):
            row._on_tick()
        qtbot.waitUntil(lambda: card.row_count() == 0, timeout=2000)

    def test_confirm_keep_does_not_count_down(self, card):
        card.add_items([entry('a', '擦黑板', mode=R.MODE_CONFIRM,
                              unconfirmed=R.UNCONFIRMED_KEEP, seconds=3)])
        row = card._rows['a']
        for _ in range(5):
            row._on_tick()
        assert card.row_count() == 1
        assert row.state_l.text() == '待完成'

    def test_confirm_drop_disappears(self, card, qtbot):
        card.add_items([entry('a', '擦黑板', mode=R.MODE_CONFIRM,
                              unconfirmed=R.UNCONFIRMED_DROP, seconds=2)])
        row = card._rows['a']
        for _ in range(2):
            row._on_tick()
        qtbot.waitUntil(lambda: card.row_count() == 0, timeout=2000)


class TestRepeatMode:
    def test_confirm_repeat_hides_then_comes_back(self, card, qtbot):
        card.add_items([entry('a', '擦黑板', mode=R.MODE_CONFIRM,
                              unconfirmed=R.UNCONFIRMED_REPEAT,
                              seconds=2, retry=1)])
        row = card._rows['a']
        for _ in range(2):
            row._on_tick()
        assert card.row_count() == 1          # 行还在，只是暂时藏起来
        assert not row.isVisible()
        with qtbot.waitSignal(card.nagged, timeout=1000):
            row._resurface()
        assert row.isVisible()


class TestPlacement:
    def test_avoid_rect_moves_card_upwards(self, card, qtbot):
        card.add_items([entry('a', '擦黑板')])
        card.adjustSize()
        card.show()
        bottom_right = QRect(card.x(), card.y(), card.width(), card.height())
        card.set_avoid_rect(bottom_right)
        assert card.y() < bottom_right.y()

    def test_chip_and_bar_do_not_push_card_to_top(self, card, qtbot):
        card.add_items([entry('a', '擦黑板')])
        card._settle_geometry()
        screen = card.screen() or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        chip = QRect(geo.right() - 112 - 28, geo.bottom() - 112 - 28,
                     112, 112)
        bar = QRect(geo.left() + (geo.width() - min(1120, geo.width() - 80)) // 2,
                    geo.top() + 12,
                    min(1120, geo.width() - 80), 96)
        card.set_avoid_rects([bar, chip])
        mine = QRect(card.pos(), card.size())
        assert not mine.intersects(chip)
        assert not mine.intersects(bar)
        assert card.y() > bar.bottom()       # 不能被顶条拉到屏幕顶部

    def test_obstacles_disappear_returns_bottom_right(self, card, qtbot):
        card.add_items([entry('a', '擦黑板')])
        card._settle_geometry()
        screen = card.screen() or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        chip = QRect(geo.right() - 112 - 28, geo.bottom() - 112 - 28,
                     112, 112)
        card.set_avoid_rects([chip])
        card.set_avoid_rects([])
        expected = choose_card_position(geo, QSize(card.width(), card.height()))
        assert card.pos() == expected


class TestLayout:
    """按真实布局算尺寸：长文本不截、行不被压、溢出滚动而不是裁剪。"""

    @staticmethod
    def _settle(card):
        card._settle_geometry()
        QApplication.processEvents()
        card._settle_geometry()
        QApplication.processEvents()

    @pytest.mark.parametrize('scale', [1.0, 0.88, 0.72])
    def test_long_text_is_not_clipped(self, card, scale):
        original = tokens.current_font_scale()
        try:
            tokens.set_font_scale(scale)
            card.add_items([
                entry('a', '擦黑板并检查讲台电子白板以及投影幕布边缘是否整理完毕',
                      note='投影也要擦，擦完把板擦放回槽里，注意不要碰到正在'
                           '充电的线，再把讲台上的粉笔灰一起清理掉'),
            ])
            self._settle(card)
            row = card._rows['a']
            for label in (row.title_l, row.note_l):
                assert not label.isHidden()
                needed = label.heightForWidth(label.width())
                assert label.height() >= needed
            assert row.height() >= row.minimumHeight()
        finally:
            tokens.set_font_scale(original)

    def test_many_rows_scroll_instead_of_squashing(self, card):
        card.add_items([entry(str(i), f'提醒 {i}', note='说明文字')
                        for i in range(8)])
        self._settle(card)
        bar = card._scroll.verticalScrollBar()
        assert bar.maximum() > 0
        needed = sum(row.minimumHeight() for row in card._rows.values())
        assert card._scroll.widget().minimumHeight() >= needed

    def test_title_and_state_do_not_overlap(self, card):
        card.add_items([entry('a', '擦黑板', note='投影也要擦')])
        self._settle(card)
        row = card._rows['a']
        title = QRect(row.title_l.mapTo(row, QPoint(0, 0)),
                      row.title_l.size())
        state = QRect(row.state_l.mapTo(row, QPoint(0, 0)),
                      row.state_l.size())
        assert not title.intersects(state)

    def test_footer_button_inside_card(self, card):
        card.add_items([entry('a', '擦黑板'), entry('b', '交作业')])
        self._settle(card)
        button = QRect(card.done_all_btn.mapTo(card, QPoint(0, 0)),
                       card.done_all_btn.size())
        assert card.rect().contains(button)


class TestLooks:
    """尺寸与配色：教室大屏后排要看得清，且跟随主题色。"""

    def test_card_is_wide_enough(self, card, qtbot):
        card.add_items([entry('a', '擦黑板')])
        assert card.width() >= 460            # 太小会变成桌面小挂件

    def test_row_is_tall_enough_for_touch(self, card, qtbot):
        card.add_items([entry('a', '擦黑板')])
        assert card._rows['a'].minimumHeight() >= 64

    def test_item_title_follows_theme_color(self, qtbot):
        from ui import tokens
        original = tokens.COLORS['primary']
        card = None
        try:
            tokens.set_primary('#1F6FEB')
            card = ReminderCard()
            qtbot.addWidget(card)
            card.add_items([entry('a', '擦黑板')])
            sheet = card._rows['a'].title_l.styleSheet().lower()
            assert '#1f6feb' in sheet
        finally:
            tokens.set_primary(original)
            if card is not None:
                card.deleteLater()
