"""设置导航的内嵌 SVG，随字体大小绘制。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from ui.tokens import accent_text

_PATHS = {
    '班级同步': 'M6 18a4 4 0 0 1 0-8 6 6 0 0 1 12-1 4.5 4.5 0 0 1 0 9M12 10v11m-4-7 4-4 4 4',
    '通用': 'M3 6h4m5 0h9M3 18h9m5 0h4M7 6a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M12 18a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0',
    '值日生生成': 'M8 5H5v16h14V5h-3M8 3h8v4H8zM8 14l3 3 5-6',
    '名单': 'M5 8a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0M2 20v-1q0-5 6.5-5t6.5 5v1M16 5a3 3 0 0 1 0 6m2 4q4 1 4 5',
    '课程': 'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
    '作息': 'M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0M12 7v5l4 2',
    '倒计时': 'M5 3h14M5 21h14M7 3v4l10 10v4M17 3v4L7 17v4',
    '提醒': 'M4 17h16l-2-4v-3a6 6 0 0 0 -12 0v3zM10 20q2 2 4 0M12 2v2',
    '应用链接': 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    '消息': 'M3 4h18v13H9l-6 4zM7 9h10M7 13h6',
}


def navigation_icon(name, size, pending=False):
    icon = QIcon()
    badge = ('<circle cx="21" cy="4" r="4" fill="#D97706" stroke="white" stroke-width="1.5"/>'
             if pending else '')
    for mode, color in ((QIcon.Normal, '#526278'), (QIcon.Selected, accent_text())):
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-2 -2 28 28">'
               f'<path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.9" '
               f'stroke-linecap="round" stroke-linejoin="round"/>{badge}</svg>')
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        QSvgRenderer(svg.encode()).render(painter)
        painter.end()
        icon.addPixmap(pix, mode)
    return icon
