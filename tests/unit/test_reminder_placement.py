"""提醒卡片的位置选择：右下锚点 + 逐个障碍避让（纯 QRect，无需显示）。"""

from PySide6.QtCore import QPoint, QRect, QSize

from ui.window.reminder_card import choose_card_position


AVAILABLE = QRect(0, 0, 2560, 1516)
CARD = QSize(656, 400)
CHIP = QRect(2560 - 112 - 28, 1516 - 112 - 28, 112, 112)
BAR = QRect((2560 - 1120) // 2, 12, 1120, 96)


def _rect(point):
    return QRect(point, CARD)


def _bottom_right():
    return QPoint(AVAILABLE.right() - CARD.width() - 28,
                  AVAILABLE.bottom() - CARD.height() - 28)


class TestChooseCardPosition:
    def test_no_obstacle_uses_bottom_right(self):
        assert choose_card_position(AVAILABLE, CARD, []) == _bottom_right()

    def test_avoids_bottom_right_chip(self):
        position = choose_card_position(AVAILABLE, CARD, [CHIP])
        assert not _rect(position).intersects(CHIP)
        # 仍在右下区域：水平靠右，垂直在方块上方
        assert position.y() < CHIP.top()

    def test_top_bar_does_not_push_card_to_screen_top(self):
        position = choose_card_position(AVAILABLE, CARD, [BAR, CHIP])
        mine = _rect(position)
        assert not mine.intersects(BAR)
        assert not mine.intersects(CHIP)
        assert position.y() > BAR.bottom()

    def test_uses_left_side_when_no_room_above(self):
        # 屏幕很矮，卡片上方放不下，只能移到方块左侧
        available = QRect(0, 0, 1600, 480)
        chip = QRect(1600 - 112 - 28, 480 - 112 - 28, 112, 112)
        card = QSize(620, 360)
        position = choose_card_position(available, card, [chip])
        mine = QRect(position, card)
        assert not mine.intersects(chip)
        assert available.adjusted(8, 8, -8, -8).contains(mine)

    def test_returns_somewhere_inside_for_normal_screen(self):
        position = choose_card_position(AVAILABLE, CARD, [BAR, CHIP])
        assert AVAILABLE.adjusted(8, 8, -8, -8).contains(_rect(position))
