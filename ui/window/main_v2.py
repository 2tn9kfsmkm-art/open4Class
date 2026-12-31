"""v2 主界面：四栏布局。

设计要点（与 docs/prototype-ui-v2.html 对应）：

    ┌───────┬──────────────┬──────────────┬──────────┐
    │       │ 进度条        │              │ 学校/班级 │
    │ 课表  ├──────────────┼──────────────┤ 时间/日期 │
    │ 左栏  │ 值日/应用/点名 │ 消息卡片      │ 倒计时    │
    │       │              │              │ 校徽      │
    └───────┴──────────────┴──────────────┴──────────┘

旧界面（generated `wn_Main`）的控件仍保留，只是被移进隐藏容器：
表格的模型绑定、双击编辑、托盘、悬浮层等逻辑都不动，这样 v2 只负责"另一套外壳"，
随时可以退回。

数据来源全部复用 `Main.data`：
    model_classlist_today → 今日课表（单列）
    model_onduty_today    → 今日值日（单列，"姓名 职务"）
    applications          → 应用列表（"软件链接" 列）
    messages              → 多条消息（标题 / 内容 / 发布者 / 时间）
"""

from __future__ import annotations

import os
import re
from html import escape
from datetime import datetime

from PySide6.QtCore import QFileInfo, QModelIndex, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFontMetricsF, QIcon, QLinearGradient, QPainter, QPixmap,
)
from PySide6.QtWidgets import (
    QFileIconProvider, QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout,
    QPushButton, QScrollArea, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

from config import load_user_settings, save_user_settings, school_logo_path, visible_countdowns

MAX_COUNTDOWNS_SHOWN = 3
MESSAGE_SIZES = (14, 17, 20, 24)


# ---------------------------------------------------------------- 小工具
def _strip_html(html: str) -> str:
    """把 QTextDocument 存下来的 HTML 转成纯文本。

    注意要整块丢掉 <head>（里面有 <title> 和 <style>，标题往往是编辑器
    自动生成的代码片段）、<script>、注释，否则卡片上会显示 CSS/JS 源码。
    """
    text = html or ''
    text = re.sub(r'<head[\s\S]*?</head>', '', text, flags=re.I)
    text = re.sub(r'<(script|style)[\s\S]*?</\1>', '', text, flags=re.I)
    text = re.sub(r'<!--[\s\S]*?-->', '', text)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'</(p|div|h[1-6]|li|tr)>', '\n\n', text, flags=re.I)
    text = re.sub(r'<[^>]+>', '', text)
    text = (text.replace('&nbsp;', ' ').replace('&lt;', '<')
                .replace('&gt;', '>').replace('&quot;', '"')
                .replace('&#160;', ' ').replace('&amp;', '&'))
    # 去掉残留的 CSS 规则行（形如 "p, li { white-space: pre-wrap; }"）
    lines = [ln for ln in text.splitlines()
             if not re.match(r'^\s*[\w\s,.#:\[\]="-]+\{[^}]*\}\s*$', ln)]
    text = '\n'.join(lines)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _letters(name: str) -> str:
    return (name or '?').strip()[:1].upper()


class _IconTile(QToolButton):
    """应用图标：优先取 exe 图标，取不到用首字母色块。"""

    _PALETTE = ('#2E7D32', '#C62828', '#1565C0', '#455A64',
                '#6A3D9A', '#A0522D', '#1F3A93', '#6B7A22')

    def __init__(self, name: str, path: str, index: int, parent=None,
                 icon_px: int = 56):
        super().__init__(parent)
        self.app_name = name
        self.setObjectName('v2App')
        # 不设 tooltip：悬浮时的黑色弹框会盖住图标和名字
        self.setToolTip('')
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 桌面风格：图标在上、名字在下，窄屏也不会被横向挤没。
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setAutoRaise(True)
        self.setMinimumWidth(64)

        target = path or ''
        if target:
            # 数据里可能是别的电脑的路径（C:\\Users\\seewo\\...），
            # 目标不存在时不要向资源管理器要图标，否则会拿到空白图标而不回退。
            target = os.path.normpath(target)
            if not target.lower().endswith(('.exe', '.lnk', '.bat', '.cmd')):
                target = ''
            elif not os.path.isfile(target):
                target = ''
        icon = QIcon()
        if target:
            try:
                icon = QFileIconProvider().icon(QFileInfo(target))
            except Exception:                # noqa: BLE001
                icon = QIcon()

        if icon.isNull():
            # 用像素绘制高分辨率备用图，字符与底图共用坐标，不受系统 DPI 影响。
            from PySide6.QtGui import QPainterPath
            edge = max(256, icon_px)
            pix = QPixmap(edge, edge)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(QColor(self._PALETTE[index % len(self._PALETTE)]))
            p.setPen(Qt.PenStyle.NoPen)
            radius = edge * .22
            p.drawRoundedRect(pix.rect(), radius, radius)
            font = self.font()
            font.setPixelSize(edge)
            font.setBold(True)
            glyph = QPainterPath()
            glyph.addText(0, 0, font, _letters(name) or '?')
            bounds = glyph.boundingRect()
            if not bounds.isEmpty():
                scale = min(edge * .77 / bounds.width(), edge * .67 / bounds.height())
                p.translate(edge / 2, edge / 2)
                p.scale(scale, scale)
                p.translate(-bounds.center())
                p.fillPath(glyph, QColor('#FFFFFF'))
            p.end()
            icon = QIcon(pix)
        else:
            # 系统图标可能只有 32/48 像素，QIcon 默认不会主动放大。
            pix = icon.pixmap(icon_px, icon_px)
            if not pix.isNull() and max(pix.width(), pix.height()) < icon_px:
                icon = QIcon(pix.scaled(icon_px, icon_px, Qt.KeepAspectRatio,
                                         Qt.SmoothTransformation))
        self.setIcon(icon)
        self.setIconSize(QSize(icon_px, icon_px))
        self.setText(name)


class _ProgressBar(QWidget):
    """自绘进度条：和悬浮窗一样按浮点比例画，避免整数百分比一跳一跳。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._minimum = 0.0
        self._maximum = 100.0
        self._value = 0.0
        self.setFixedHeight(10)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)

    def setRange(self, minimum, maximum):
        self._minimum = float(minimum)
        self._maximum = float(maximum)
        self.update()

    def minimum(self) -> int:
        return int(self._minimum)

    def maximum(self) -> int:
        return int(self._maximum)

    def value(self) -> int:
        return int(round(self._value))

    def setValue(self, value):
        value = max(self._minimum, min(self._maximum, float(value)))
        if abs(value - self._value) > 1e-6:
            self._value = value
            self.update()

    def sizeHint(self):
        return QSize(120, self.height())

    def paintEvent(self, event):
        from ui.tokens import COLORS

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        from PySide6.QtCore import QRectF
        rect = QRectF(self.rect())
        painter.setBrush(QColor(COLORS['v2-track']))
        painter.drawRect(rect)

        span = self._maximum - self._minimum
        fraction = 0.0 if span <= 0 else (self._value - self._minimum) / span
        fraction = max(0.0, min(1.0, fraction))
        fill_w = rect.width() * fraction
        if fill_w > 0:
            gradient = QLinearGradient(0, 0, rect.width(), 0)
            gradient.setColorAt(0.0, QColor(COLORS['primary']))
            gradient.setColorAt(1.0, QColor(COLORS['primary']).lighter(115))
            painter.setBrush(gradient)
            painter.drawRect(QRectF(0, 0, fill_w, rect.height()))


def _clear_bg(widget):
    """把容器背景设为透明（不要用 stylesheet，否则会盖掉父级 QSS）。"""
    widget.setAutoFillBackground(False)


def _transparent_scroll(scroll: QScrollArea):
    """滚动区背景透明。

    QScrollArea 的 viewport 是独立子控件，默认会刷成 palette 的白底，
    把左栏的主题色整块盖住（表现为白色卡片 + 白字看不见）。
    这里的 QSS 只匹配滚动区自身和 viewport，不会影响卡片内的文字颜色。
    """
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.viewport().setAutoFillBackground(False)
    scroll.setStyleSheet(
        'QScrollArea { background: transparent; border: none; }'
        'QScrollArea > QWidget > QWidget { background: transparent; }')


def _paint_primary_bg(widget):
    """给侧栏容器上主题色底。

    注意用**带 objectName 的规则**写在容器自己的 stylesheet 里：
    不带选择器的内联样式会作用到所有子控件，把 QSS 里的白字/卡片样式盖掉；
    带选择器则只命中容器本身，子控件继续继承外层的 v2 样式。
    """
    from ui.tokens import COLORS

    name = widget.objectName()
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    widget.setStyleSheet(
        f'QWidget#{name} {{ background: {COLORS["primary"]}; }}')


def _fit_scroll_content(box: QVBoxLayout):
    """让滚动内容的 widget 至少和布局需求一样高，QScrollArea 才不会压缩子项。"""
    body = box.parentWidget()
    if body is not None:
        body.setMinimumHeight(box.sizeHint().height())


def _panel(title: str, sub: str, *, grid=False):
    """固定标题，仅在内容超出面板时独立滚动。"""
    frame = QFrame()
    frame.setObjectName('v2Panel')
    box = QVBoxLayout(frame)
    box.setContentsMargins(16, 12, 16, 12)
    box.setSpacing(10)

    head = QHBoxLayout()
    lbl = QLabel(title)
    lbl.setObjectName('v2PanelTitle')
    head.addWidget(lbl)
    head.addStretch(1)
    if sub:
        s = QLabel(sub)
        s.setObjectName('v2PanelSub')
        head.addWidget(s)
    box.addLayout(head)

    body = QWidget()
    body.setObjectName('v2PanelBody')
    body_box = QGridLayout(body) if grid else QVBoxLayout(body)
    body_box.setContentsMargins(0, 0, 0, 0)
    body_box.setSpacing(0)
    body_box.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
    if not grid:
        body_box.addStretch(1)
    area = QScrollArea()
    area.setObjectName('v2PanelScroll')
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(body)
    _transparent_scroll(area)
    _clear_bg(body)
    box.addWidget(area, 1)
    from ui.component.touch import enable_touch_scroll
    enable_touch_scroll(area)
    return frame, body_box, area


# ---------------------------------------------------------------- 主体
class TopStripMixin:
    """主页和桌面共用的顶栏布局及刷新逻辑。"""

    # ------------------------------------------------ 布局：顶部通栏（一行）
    def _build_top(self, grid: QGridLayout):
        """进度条上方只有一行：班级 / 日期 / 时间 / 课程状态 / 倒计时。"""
        bar = QFrame()
        bar.mouseDoubleClickEvent = self._top_double_click
        bar.setObjectName('v2TopBar')
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._top_bar = bar
        self._top_box = box = QVBoxLayout(bar)
        bar.setFixedHeight(self._px(96))
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        content = QWidget()
        content.setObjectName('v2TopContent')
        cbox = QVBoxLayout(content)
        cbox.setContentsMargins(24, 4, 24, 6)
        cbox.setSpacing(0)
        self._top_content_box = cbox

        # 两侧等宽，时钟独占中心列
        info = QGridLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setHorizontalSpacing(0)
        info.setVerticalSpacing(0)
        info.setColumnStretch(0, 1)
        info.setColumnStretch(1, 0)
        info.setColumnStretch(2, 1)

        # 左：班级、日期和星期
        left = QHBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(14)
        # 学校名保留变量（设置刷新兼容），但顶部不再显示
        self.school_lbl = QLabel('', content)
        self.school_lbl.setObjectName('v2School')
        self.school_lbl.hide()
        self.class_lbl = QLabel('')
        self.class_lbl.setObjectName('v2Class')
        left.addWidget(self.class_lbl)

        self.clock_date = QLabel('')
        self.clock_date.setObjectName('v2ClockDate')
        self.clock_date.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.clock_time = QLabel('')
        self.clock_time.setObjectName('v2ClockTime')
        self.clock_time.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.clock_week = QLabel('')
        self.clock_week.setObjectName('v2ClockWeek')
        self.clock_week.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        left.addWidget(self.clock_date)
        left.addWidget(self.clock_week)
        left.addStretch()
        self._top_left = left
        left_widget = QWidget()
        left_widget.setObjectName('v2TopLeft')
        left_widget.setLayout(left)
        left_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info.addWidget(left_widget, 0, 0)

        center = QHBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)
        self.clock_seconds = QLabel('')
        self.clock_seconds.setObjectName('v2ClockSeconds')
        for label in (self.clock_time, self.clock_seconds):
            label.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
            center.addWidget(label)
        self.progress_title = QLabel('课表')
        self.progress_title.setObjectName('v2ProgressTitle')
        # 旧的时间段/下一节标签保留为隐藏属性（刷新逻辑仍写文字），不再显示
        self.progress_time = QLabel('')
        self.progress_time.setObjectName('v2ProgressTime')
        self.progress_time.hide()
        self.next_pill = QLabel('')
        self.next_pill.setObjectName('v2NextPill')
        self.next_pill.hide()
        center_widget = QWidget()
        center_widget.setObjectName('v2TopCenter')
        center_widget.setLayout(center)
        self._top_info_grid = info
        self._top_center_widget = center_widget
        info.addWidget(center_widget, 0, 1, Qt.AlignmentFlag.AlignCenter)

        # 右：当前课程和考试倒计时
        self._cd_box = QHBoxLayout()
        self._cd_box.setContentsMargins(0, 0, 0, 0)
        self._cd_box.setSpacing(20)
        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        self._top_right = right
        right.setSpacing(0)
        right.addWidget(self.progress_title)
        right.addStretch(1)
        right.addLayout(self._cd_box)
        right_widget = QWidget()
        right_widget.setObjectName('v2TopRight')
        right_widget.setLayout(right)
        right_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info.addWidget(right_widget, 0, 2)
        cbox.addLayout(info)

        # 进度条在最上面（满宽贯穿），文字排在它下面
        self.progress = _ProgressBar()
        self.progress.setObjectName('v2Progress')
        self.progress.setRange(0, 100)      # _refresh_progress 传入的是 0-100 百分比
        box.addWidget(self.progress)
        box.addWidget(content)

        # 贯穿整个窗口：跨过左栏、中栏、消息栏
        grid.addWidget(bar, 0, 0, 1, 3)

    def _top_double_click(self, event):
        target = self._top_bar.childAt(event.position().toPoint())
        if (event.button() == Qt.MouseButton.LeftButton
                and not isinstance(target, QLabel) and target is not self.progress):
            self.main.toggle_fullscreen()
            event.accept()
        else:
            event.ignore()

    def _px(self, n: int) -> int:
        """布局密度：同时考虑全局字号和窗口尺寸，不把 4K 当成放大画布。"""
        from ui.tokens import current_font_scale
        width = self.width() or self.screen().availableGeometry().width()
        size_scale = min(1.15, max(0.82, width / 1920.0))
        return max(1, round(n * current_font_scale() * size_scale))

    def _fit_top_bar(self):
        """按两侧各自的可用宽度排版，避免课程或倒计时挤偏时钟。"""
        from ui.tokens import current_font_scale
        width = self.width()
        scale = current_font_scale()
        if (width, scale) != getattr(self, '_top_font_key', None):
            self._top_font_key = (width, scale)
            # pt 字号已由字体 DPI 换算，宽屏不再叠加额外放大。
            factor = max(0.72, min(1.0, width / 1920)) * scale
            sizes = {'Class': 21, 'ClockDate': 16, 'ClockWeek': 16,
                     'ClockTime': 28, 'ClockSeconds': 19, 'ProgressTitle': 17,
                     'CdLabel': 14, 'CdValue': 21, 'CdUnit': 14}
            self._top_bar.setStyleSheet(''.join(
                f'QLabel#v2{key} {{ font-size: {size * factor:.1f}pt; }}'
                for key, size in sizes.items()))
            # 进度条按窗口宽度缩放，避免 4K 大字号补偿反而把它压细。
            self.progress.setFixedHeight(max(8, min(20, round(width / 192))))
            for label, sample in ((self.clock_time, '88:88'), (self.clock_seconds, ':88')):
                label.ensurePolished()
                label.setFixedWidth(label.fontMetrics().horizontalAdvance(sample) + 2)
            # 不同字号的字体下沿留白不同，补齐留白让两组数字底边对齐。
            extra = (QFontMetricsF(self.clock_time.font()).descent()
                     - QFontMetricsF(self.clock_seconds.font()).descent())
            self.clock_seconds.setContentsMargins(0, 0, 0, max(0, round(extra)))
        pad = self._px(18)
        gap = self._px(14)
        self._top_content_box.setContentsMargins(pad, 4, pad, 5)
        self._top_info_grid.setHorizontalSpacing(pad)
        self._top_left.setSpacing(gap)
        self._cd_box.setSpacing(gap)
        clock = self._top_center_widget.sizeHint()
        side = (width - clock.width()) // 2 - 2 * pad - 2

        # 日期与星期始终相邻，过长的班名在左栏内省略。
        date_width = self.clock_date.sizeHint().width() + self.clock_week.sizeHint().width()
        class_width = max(0, side - date_width - 2 * gap)
        self.class_lbl.setText(self.class_lbl.fontMetrics().elidedText(
            getattr(self, '_class_name', ''), Qt.TextElideMode.ElideRight, class_width))
        full, short = getattr(self, '_course_text', ('课表', '课表'))
        metrics = self.progress_title.fontMetrics()
        items = [self._cd_box.itemAt(i).widget() for i in range(self._cd_box.count())]
        space = side
        visible = True
        for i, item in enumerate(items):
            item.ensurePolished()
            needed = item.sizeHint().width() + gap
            # 先放下第一项，后续倒计时只用完整课程文字以外的空间。
            reserve = metrics.horizontalAdvance(full if i else short) + 4
            if i == 0:
                reserve = min(reserve, self._px(90))
            visible = visible and space >= needed + reserve
            item.setVisible(visible)
            if visible:
                space -= needed
        text = full if metrics.horizontalAdvance(full) + 4 <= space else short
        offset = min(width // 16, max(0, space - metrics.horizontalAdvance(text) - 4) // 3)
        self._top_right.setContentsMargins(offset, 0, 0, 0)
        self.progress_title.setText(metrics.elidedText(text, Qt.TextElideMode.ElideMiddle,
                                                       max(0, space - 4)))
        row = max(clock.height(), self._top_left.sizeHint().height(),
                  self._top_right.sizeHint().height())
        self._top_bar.setFixedHeight(max(self._px(60), row + 10 + self.progress.height()))

    def _refresh_progress(self):
        """顶部进度条与悬浮窗使用同一套状态机（上课 / 课间 / 早读前 / 放学）。"""
        from core.schedule import describe, lesson_state

        try:
            times = self.main._today_lesson_times() or []
            courses = list(self.main._today_courses() or [])
        except Exception:                        # noqa: BLE001
            times, courses = [], []

        now = datetime.now()
        state = lesson_state(now, times)
        title, sub = describe(state, courses)
        status = state.get('status')
        start, end = state.get('starts_at'), state.get('ends_at')
        full = short = title
        if status in ('lesson', 'break') and end:
            seconds = max(0, (end.hour - now.hour) * 3600
                          + (end.minute - now.minute) * 60 + end.second - now.second)
            remaining = f'{(seconds + 59) // 60}分钟' if seconds >= 60 else '不到1分钟'
            if status == 'lesson':
                full = f'{sub}·剩{remaining}'
                short = f'{sub}·{remaining}'
            else:
                subject = sub.removeprefix('下一节 ')
                prefix = f'下一节·{subject}' if subject != '—' else '课间'
                full = f'{prefix}·还有{remaining}'
                short = f'{prefix}·{remaining}'
        self._course_text = (full, short)
        self.progress_title.setText(full)
        pct = self._segment_progress(now, state)
        # 传浮点值：自绘进度条按真实比例画，不能提前四舍五入成整数百分比
        self.progress.setValue(pct * 100)

        if status == 'lesson':
            if start and end:
                self.progress_time.setText(f'{start.strftime("%H:%M")} – {end.strftime("%H:%M")}')
            else:
                self.progress_time.setText('')
            nxt = state.get('next')
            nxt_course = courses[nxt] if nxt is not None and nxt < len(courses) else ''
            if nxt_course and nxt is not None and nxt < len(times):
                self.next_pill.setText(
                    f'下一节 {nxt_course} {times[nxt][0]}')
            else:
                self.next_pill.setText('今天的课已结束')
        elif status == 'break':
            # 课间：显示「上一节结束 ~ 下一节开始」，进度条按课间时长走
            if start and end:
                self.progress_time.setText(
                    f'课间 {start.strftime("%H:%M")} – {end.strftime("%H:%M")}')
            else:
                self.progress_time.setText('课间')
            self.next_pill.setText(
                f'{end.strftime("%H:%M")} 上课' if end else '')
        elif status == 'before':
            self.progress_time.setText('还没开始')
            # before 状态下 ends_at 才是第一节课开始时间
            self.next_pill.setText(
                f'{end.strftime("%H:%M")} 第一节课' if end else '')
        else:                                    # after
            self.progress_time.setText('今天的课已结束')
            self.next_pill.setText('明天见')

    @staticmethod
    def _segment_progress(now, state) -> float:
        """当前时段（一节课或一个课间）已经过去的比例，和悬浮窗一致。"""
        start, end = state.get('starts_at'), state.get('ends_at')
        if start is None or end is None or start >= end:
            return 0.0

        def secs(value):
            return value.hour * 3600 + value.minute * 60 + value.second

        total = secs(end) - secs(start)
        if total <= 0:
            return 0.0
        return max(0.0, min(1.0, (secs(now.time()) - secs(start)) / total))

    # ---- 时钟
    def _refresh_clock(self):
        now = datetime.now()
        week = '一二三四五六日'[now.weekday()]
        # 顶部与时间、周几同一行
        self.clock_date.setText(f'{now.month}月{now.day}日')
        self.clock_time.setText(now.strftime('%H:%M'))
        self.clock_seconds.setText(now.strftime(':%S'))
        self.clock_week.setText(f'星期{week}')

    def _refresh_sidebar_text(self):
        cfg = getattr(self.main, 'display_settings', None) or load_user_settings()
        school = cfg.get('school_name', '')
        klass = cfg.get('class_full_name', '')
        # 顶部通栏空间足够，直接显示完整学校/班级名
        self.school_lbl.setText(school)
        self._class_name = klass

    # ---- 倒计时
    def _refresh_countdowns(self):
        cfg = getattr(self.main, 'display_settings', None) or load_user_settings()
        items = visible_countdowns(cfg)[:MAX_COUNTDOWNS_SHOWN]
        now = datetime.now()
        sig = (now.date(), tuple((c.get('label', ''), c.get('date', '')) for c in items))
        if sig == getattr(self, '_cd_sig', None):
            return
        self._cd_sig = sig

        while self._cd_box.count():
            item = self._cd_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

        for cd in items:
            label = cd.get('label', '目标')
            try:
                target = datetime.strptime(cd.get('date', ''), '%Y-%m-%d')
                days = (target.date() - now.date()).days
            except Exception:                    # noqa: BLE001
                days = '—'
            box = QWidget()
            box.setObjectName('v2CdItem')
            box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            v = QHBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(4)
            l1 = QLabel(f'距{label}')
            l1.setObjectName('v2CdLabel')
            l1.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            num = QLabel(str(days))
            num.setObjectName('v2CdValue')
            num.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            unit = QLabel('天')
            unit.setObjectName('v2CdUnit')
            unit.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            v.addWidget(l1)
            v.addWidget(num)
            v.addWidget(unit)
            self._cd_box.addWidget(box)



class MainV2(TopStripMixin, QWidget):
    """把 Main 的旧控件重新编排成四栏。"""

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setObjectName('v2Root')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._built = False
        self._signature = None
        self._logo_key = None
        self._responsive_key = None

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        grid.setColumnStretch(0, 18)
        grid.setColumnStretch(1, 27)
        grid.setColumnStretch(2, 55)
        grid.setColumnStretch(3, 0)
        grid.setRowStretch(1, 1)
        self._grid = grid

        self._build_top(grid)
        self._build_schedule(grid)       # 左侧红色导航栏：课表 + 应用 + 校徽
        self._build_middle(grid)
        self._build_messages(grid)

        self._timer = QTimer(self)
        self._timer.setInterval(500)      # 和悬浮窗一致，进度条才不会一跳一跳
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        QTimer.singleShot(0, self._apply_responsive_metrics)
        QTimer.singleShot(0, self.refresh)

    def _apply_responsive_metrics(self):
        """按实际窗口尺寸调整列宽、顶栏、应用列数和侧栏节奏。"""
        self.ensurePolished()
        width = max(1, self.width())
        height = max(1, self.height())
        key = (width, height, self.devicePixelRatioF(), self.logicalDpiX(), self.logicalDpiY())
        if key == self._responsive_key:
            return
        self._responsive_key = key

        # 左侧红色导航栏：课表 + 应用 + 校徽。
        left_min = max(190, min(330, round(width * 0.18)))
        self.schedule_wrap.setMinimumWidth(left_min)

        self._fit_schedule_fonts()
        self._fit_top_bar()
        # 高 DPI 小窗口用像素限制中栏控件，避免标题和点名按钮挤宽整列。
        compact = width < 1600 or height < 900
        self._mid.setStyleSheet("""
            QLabel#v2PanelTitle, QPushButton#v2Random { font-size: 21px; }
            QLabel#v2PanelSub, QToolButton#v2App { font-size: 13px; }
            QPushButton#v2Random { padding: 0 12px; min-height: 32px; }
            QToolButton#v2App { padding: 0; }
        """ if compact else "")
        for label in self._app_frame.findChildren(QLabel, 'v2PanelSub'):
            label.setVisible(width >= 1200)
        for label in self.findChildren(QLabel, 'v2PeriodTime'):
            label.setVisible(width >= 1280)

        self._app_sig = None                 # 宽度变了，应用网格列数也要重算
        self._logo_key = None
        self._refresh_apps()
        self._refresh_logo()

    def _schedule_font_factor(self) -> float:
        """课表字号随左侧栏宽度缩放：栏越窄字越小，宽屏保持原字号。"""
        from ui.tokens import current_font_scale
        side_w = max(190, round((self.width() or 1920) * 0.18))
        factor = max(0.65, min(1.0, side_w / 420.0))
        return factor * current_font_scale()

    def _fit_schedule_fonts(self):
        """左栏标题和课程名的字号/标题高度跟随承载它的栏宽。"""
        factor = self._schedule_font_factor()
        self._schedule_font_scale = factor
        header_pt = 24 * factor
        self._schedule_head.setStyleSheet(
            'color: white; background: transparent; font-weight: bold;'
            f' font-size: {header_pt:.1f}pt; letter-spacing: 2px;')
        # 用真实字体像素高度定标题框高度；pt×系数会低估，导致「课表」上下被裁
        self._schedule_head.ensurePolished()
        fm = self._schedule_head.fontMetrics()
        self._schedule_head.setFixedHeight(
            max(self._px(32), fm.height() + self._px(14)))

    def _build_schedule(self, grid: QGridLayout):
        """左侧导航栏：课表（11-12 节可显示）+ 应用 + 校徽，全部在红底上。"""
        wrap = QWidget()
        wrap.setObjectName('v2Schedule')
        wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.schedule_wrap = wrap
        self.sidebar = wrap                # 开始菜单/菜单锚点沿用这个入口
        _paint_primary_bg(wrap)
        box = QVBoxLayout(wrap)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        head = QLabel('课  表')
        head.setObjectName('v2ScheduleHead')
        self._schedule_head = head
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.setFixedHeight(self._px(40))
        head.setAutoFillBackground(False)
        box.addWidget(head)

        scroll = QScrollArea()
        scroll.setObjectName('v2ScheduleScroll')
        self._schedule_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding,
                             QSizePolicy.Policy.Expanding)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName('v2ScheduleInner')
        self._schedule_box = QVBoxLayout(inner)
        self._schedule_box.setContentsMargins(12, 10, 12, 10)
        self._schedule_box.setSpacing(5)
        self._schedule_box.setSizeConstraint(
            QLayout.SizeConstraint.SetMinAndMaxSize)
        self._schedule_box.addStretch(1)
        self._schedule_box.insertStretch(0, 1)   # 上下弹簧：课表整体竖直居中
        # 没有卡片时也要能添加当天的第一节课。
        inner.mouseDoubleClickEvent = lambda event: self._edit_classlist(-1)
        head.mouseDoubleClickEvent = inner.mouseDoubleClickEvent
        scroll.setWidget(inner)
        box.addWidget(scroll, 1)
        _transparent_scroll(scroll)
        _clear_bg(inner)

        from ui.component.touch import enable_touch_scroll
        enable_touch_scroll(scroll)

        # 校徽：点击打开开始菜单
        self._logo_box = QWidget()
        self._logo_box.setObjectName('v2LogoBox')
        lb = QHBoxLayout(self._logo_box)
        lb.setContentsMargins(12, 2, 12, 10)
        lb.setSpacing(0)
        lb.addStretch(1)
        self.logo_lbl = QLabel()
        self.logo_lbl.setObjectName('v2Logo')
        self.logo_lbl.setAutoFillBackground(False)
        self.logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.logo_lbl.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.logo_lbl.mousePressEvent = self._on_logo_clicked
        lb.addWidget(self.logo_lbl)
        lb.addStretch(1)
        box.addWidget(self._logo_box, 0)
        if hasattr(self.main, 'school_logo'):
            self.campus_name = QLabel()
            self.campus_name.hide()
            self.campus_name.setCursor(Qt.CursorShape.PointingHandCursor)
            self.campus_name.mousePressEvent = self._on_logo_clicked
            self.campus_name.setTextFormat(Qt.TextFormat.PlainText)
            self.campus_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.campus_name.setStyleSheet('color:white; background:transparent; padding-bottom:8px')
            self.campus_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            box.addWidget(self.campus_name, 0)

        grid.addWidget(wrap, 1, 0, 1, 1)

    # ------------------------------------------------ 布局：中左
    def _build_middle(self, grid: QGridLayout):
        mid = QWidget()
        mid.setObjectName('v2MidInner')
        self._mid = mid
        box = QVBoxLayout(mid)
        self._mid_box = box
        box.setContentsMargins(14, 14, 0, 14)
        box.setSpacing(12)
        self._duty_frame, self._duty_box, self._duty_scroll = _panel(
            '值日生', '今日安排', grid=True)
        self._duty_scroll.widget().mouseDoubleClickEvent = lambda event: self._edit_onduty(-1)
        self._duty_frame.mouseDoubleClickEvent = self._duty_scroll.widget().mouseDoubleClickEvent
        self._app_frame, self._app_box, self._app_scroll = _panel(
            '应用', '单击图标即可启动')
        self._app_frame.setObjectName('v2AppPanel')
        # 扣除底部点名区后按固定比例分配，名单变化不移动应用入口。
        box.addWidget(self._duty_frame, 55)
        box.addWidget(self._app_frame, 45)

        # 随机点名：压成一行，标题 + 按钮
        rand_frame = QFrame()
        rand_frame.setObjectName('v2RandomRow')
        rand_frame.setFrameShape(QFrame.Shape.NoFrame)
        rand_frame.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Fixed)
        self._rand_frame = rand_frame
        row = QHBoxLayout(rand_frame)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(12)
        rand_title = QLabel('随机点名')
        rand_title.setObjectName('v2PanelTitle')
        self.random_btn = QPushButton('开 始')
        self.random_btn.setObjectName('v2Random')
        self.random_btn.clicked.connect(self.main.openWn_random)
        row.addWidget(rand_title)
        row.addStretch(1)
        row.addWidget(self.random_btn)
        box.addWidget(rand_frame, 0)

        _clear_bg(mid)
        grid.addWidget(mid, 1, 1)

    # ------------------------------------------------ 布局：中右消息
    def _build_messages(self, grid: QGridLayout):
        wrap = QWidget()
        wrap.setObjectName('v2Messages')
        wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        box = QVBoxLayout(wrap)
        box.setContentsMargins(24, 18, 24, 18)
        box.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel('消息')
        title.setObjectName('v2PanelTitle')
        self.sync_status = QLabel()
        self.sync_status.setObjectName('v2PanelSub')
        self.sync_status.hide()
        self.msg_sub = QLabel('')
        self.msg_sub.setObjectName('v2PanelSub')
        self.msg_add_btn = QPushButton('＋ 新建')
        self.msg_add_btn.setObjectName('v2MsgAdd')
        self.msg_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.msg_add_btn.clicked.connect(lambda: self.main.openWn_Message())
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.sync_status)
        head.addWidget(self.msg_sub)
        size = load_user_settings().get('message_font_pt', 17)
        self._message_pt = size if size in MESSAGE_SIZES else 17
        self.msg_smaller = QPushButton('A−')
        self.msg_larger = QPushButton('A+')
        for button, step, name in ((self.msg_smaller, -1, '缩小消息正文'),
                                   (self.msg_larger, 1, '放大消息正文')):
            button.setObjectName('v2MsgSize')
            button.setAccessibleName(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, delta=step: self._change_message_size(delta))
            head.addWidget(button)
        self._sync_message_buttons()
        head.addWidget(self.msg_add_btn)
        box.addLayout(head)

        scroll = QScrollArea()
        self._msg_scroll = scroll
        scroll.setObjectName('v2MsgScroll')
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName('v2MsgInner')
        self._msg_box = QVBoxLayout(inner)
        self._msg_box.setContentsMargins(0, 0, 0, 0)
        self._msg_box.setSpacing(10)
        self._msg_box.setSizeConstraint(
            QLayout.SizeConstraint.SetMinAndMaxSize)
        self._msg_box.addStretch(1)
        scroll.setWidget(inner)
        box.addWidget(scroll, 1)
        _transparent_scroll(scroll)
        _clear_bg(inner)

        from ui.component.touch import enable_touch_scroll
        enable_touch_scroll(scroll)

        grid.addWidget(wrap, 1, 2)

    # ------------------------------------------------ 刷新 / 设置即时生效
    def apply_theme(self):
        """设置里保存主题色后，立即重渲染 v2，不必重启进程。"""
        from config import QSS_DIR
        from tools.qss2qt import setQss

        setQss(QSS_DIR + 'v2_main.qss', self)
        _paint_primary_bg(self.schedule_wrap)
        self._refresh_sidebar_text()
        self._fit_top_bar()
        self.update()

    def refresh_logo(self):
        """强制丢弃校徽缓存；设置页选择/恢复图标后立即调用。"""
        self._logo_key = None
        self._refresh_logo()

    def _on_logo_clicked(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.main.open_start_menu()

    def refresh(self):
        try:
            self._apply_responsive_metrics()
            self._refresh_progress()
            self._refresh_clock()
            self._refresh_sidebar_text()
            self._refresh_schedule()
            self._refresh_duty()
            self._refresh_apps()
            self._refresh_countdowns()
            self._fit_top_bar()
            self._refresh_messages()
            self._refresh_logo()
        except Exception as e:                   # noqa: BLE001
            import traceback
            print(f'[v2] refresh failed: {e!r}')
            traceback.print_exc()

    # ---- 顶部
    def _lesson_window(self):
        """返回 (当前节次序号, 开始时间, 结束时间, 课程名, 下一节文案, 进度%)。"""
        main = self.main
        try:
            times = main._today_lesson_times() or []
            courses = list(main._today_courses() or [])
        except Exception:                        # noqa: BLE001
            times, courses = [], []

        now = datetime.now()
        now_min = now.hour * 60 + now.minute
        for idx, (start, end) in enumerate(times):
            s = self._parse_time(start)
            e = self._parse_time(end)
            if not (s and e):
                continue
            s_min = s[0] * 60 + s[1]
            e_min = e[0] * 60 + e[1]
            if s_min <= now_min < e_min:
                total = (e_min - s_min) or 1
                past = now_min - s_min
                pct = max(0, min(100, int(past * 100 / total)))
                nxt = courses[idx + 1] if idx + 1 < len(courses) else ''
                nxt_at = times[idx + 1][0] if idx + 1 < len(times) else ''
                return idx + 1, start, end, (courses[idx] if idx < len(courses) else ''), nxt, nxt_at, pct
        return None

    @staticmethod
    def _parse_time(text):
        try:
            parts = str(text).strip().replace('：', ':').split(':')
            return int(parts[0]), int(parts[1])
        except Exception:                        # noqa: BLE001
            return None

    # ---- 课表
    def _class_data(self):
        cloud = getattr(self.main, 'cloud', None)
        return cloud.data if cloud and cloud.active else self.main.data

    def _refresh_schedule(self):
        main = self.main
        try:
            df = self._class_data()['model_classlist_today']._df
            courses = [str(v).strip() for v in df.iloc[:, 0].tolist()]
        except Exception:                        # noqa: BLE001
            return
        try:
            times = main._today_lesson_times() or []
        except Exception:                        # noqa: BLE001
            times = []

        from ui.tokens import COLORS
        current = self._lesson_window()
        current_slot = current[0] if current else None
        current_text = COLORS['primary-deep']

        available = self._schedule_scroll.viewport().height()
        factor = self._schedule_font_factor()
        sig = (tuple(courses), tuple(map(str, times)), current_slot,
               factor, available, current_text)
        if sig == self._signature:
            return
        self._signature = sig

        while self._schedule_box.count():
            item = self._schedule_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._schedule_box.addStretch(1)
        self._schedule_box.insertStretch(0, 1)

        cards = []
        idx_pt = 11 * factor
        name_pt = 20 * factor
        for i, course in enumerate(courses):
            if not course:
                continue
            frame = QFrame()
            frame.setObjectName('v2Period')
            frame.setFrameShape(QFrame.Shape.NoFrame)
            frame.setSizePolicy(QSizePolicy.Policy.Expanding,
                                QSizePolicy.Policy.Fixed)
            is_current = current_slot == i + 1
            frame.setProperty('current', 'true' if is_current else 'false')
            frame.setCursor(Qt.CursorShape.PointingHandCursor)
            # 卡片样式写在卡片自身上，确保在任何主题/父级 QSS 下都能画出底色。
            if is_current:
                frame.setStyleSheet(
                    'QFrame#v2Period { background: #FFFFFF; border: 1px solid #FFFFFF;'
                    ' border-radius: 10px; }')
            else:
                frame.setStyleSheet(
                    'QFrame#v2Period { background: rgba(255, 255, 255, 20);'
                    ' border: 1px solid rgba(255, 255, 255, 48);'
                    ' border-radius: 10px; }')
            # 回到最初的两行课程标签：上一行「第 N 节」，下一行课程名，不显示时间
            v = QVBoxLayout(frame)
            v.setContentsMargins(12, 4, 12, 4)
            v.setSpacing(1)

            idx = QLabel(f'第 {i + 1} 节')
            idx.setObjectName('v2PeriodIdx')
            name = QLabel(course)
            name.setObjectName('v2PeriodName')
            name.setSizePolicy(QSizePolicy.Policy.Expanding,
                               QSizePolicy.Policy.Preferred)
            text_color = current_text if is_current else '#FFFFFF'
            sub_color = current_text if is_current else 'rgba(255, 255, 255, 184)'
            for lbl, color, size_pt in ((idx, sub_color, idx_pt),
                                        (name, text_color, name_pt)):
                # 让双击落在卡片本身，而不是被 QLabel 吃掉
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                lbl.setStyleSheet(
                    f'color: {color}; background: transparent;'
                    f' font-size: {size_pt:.1f}pt;')
            v.addWidget(idx, 0)
            v.addWidget(name, 0)
            # 点击时才从当前 model 取索引；模型在保存后会被替换，不能缓存旧索引。
            frame.mouseDoubleClickEvent = (
                lambda event, slot=i: self._edit_classlist(slot))
            self._schedule_box.insertWidget(self._schedule_box.count() - 1, frame)
            frame.show()
            for lbl in (idx, name):
                lbl.ensurePolished()
            cards.append((frame, idx, name))
        self._fit_period_cards(cards, available)
        _fit_scroll_content(self._schedule_box)
        self._schedule_box.activate()

    def _fit_period_cards(self, cards, available):
        """先收紧两行卡片，放不下再统一改为单行。字号只跟随栏宽。"""
        count = len(cards)
        if not count:
            return
        heights = [(idx.sizeHint().height(), name.sizeHint().height())
                   for _, idx, name in cards]
        stacked = max(a + b for a, b in heights) + 1
        # 每张卡至少保留上下各 2px 和两侧边框，避免字形贴边。
        margin, gap = 4, 2
        budget = available - 2 * margin - (count - 1) * gap
        compact = budget < count * (stacked + 6)
        content = max(max(pair) for pair in heights) if compact else stacked
        minimum = content + 6
        spare = max(0, budget - count * minimum)
        # 先恢复正常边距与间距，再有限度地放宽，剩余空间由上下弹簧平分。
        margin += min(6, spare // 2)
        spare -= 2 * (margin - 4)
        gap += min(6, spare // max(1, count - 1))
        room = (available - 2 * margin - (count - 1) * gap) // count
        height = max(minimum, min(room, round((content + 10) * 1.3)))
        self._schedule_box.setContentsMargins(12, margin, 12, margin)
        self._schedule_box.setSpacing(gap)
        if compact:
            index_width = max(idx.sizeHint().width() for _, idx, _ in cards)
        for frame, idx, name in cards:
            layout = frame.layout()
            if compact:
                idx.setFixedWidth(index_width)
                layout.setDirection(QVBoxLayout.Direction.LeftToRight)
                layout.setSpacing(6)
                layout.setStretch(1, 1)
            padding = (height - content - 2) // 2
            layout.setContentsMargins(8 if compact else 12, padding,
                                      8 if compact else 12, padding)
            frame.setFixedHeight(height)

    def _edit_classlist(self, slot: int):
        view = self.main.classlist_tv
        model = self._class_data().get("model_classlist_today") if getattr(getattr(self.main, "cloud", None), "active", False) else view.model()
        index = (model.index(slot, 0)
                 if model is not None and 0 <= slot < model.rowCount()
                 else QModelIndex())
        self.main.openWn_classlist(index)

    # ---- 值日
    def _refresh_duty(self):
        main = self.main
        try:
            df = self._class_data()['model_onduty_today']._df
            rows = [str(v).strip() for v in df.iloc[:, 0].tolist()]
        except Exception:                        # noqa: BLE001
            return
        rows = [(i, r) for i, r in enumerate(rows) if r and r != '暂无值日信息']
        viewport = self._duty_scroll.viewport()
        height = viewport.height()
        width = self._duty_scroll.width()
        sig = (tuple(rows), width, height, self._px(54), self.width(), self.height())
        if sig == getattr(self, '_duty_sig', None):
            return
        self._duty_sig = sig

        while self._duty_box.count():
            row = self._duty_box.takeAt(0).widget()
            row.hide()
            row.deleteLater()

        cells = []
        for source_index, text in rows:
            parts = text.split()
            job, names = (parts[-1], ' '.join(parts[:-1])) if len(parts) > 1 else ('', text)
            row = QFrame()
            row.setObjectName('v2DutyRow')
            row.setFrameShape(QFrame.Shape.NoFrame)
            row.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Fixed)
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 5, 0, 5)
            h.setSpacing(10)
            jl = QLabel(job or '·')
            jl.setObjectName('v2Job')
            jl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            nl = QLabel(names)
            nl.setObjectName('v2DutyNames')
            for lbl in (jl, nl):
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.mouseDoubleClickEvent = (
                lambda event, row_index=source_index: self._edit_onduty(row_index))
            h.addWidget(jl, 0)
            h.addWidget(nl, 1)
            row.setParent(self._duty_box.parentWidget())
            row.ensurePolished()
            cells.append(row)

        if not cells:
            return
        natural = max(row.sizeHint().height() for row in cells) + 1
        columns = 2 if natural * len(cells) > height else 1
        lines = (len(cells) + columns - 1) // columns
        gap = self._px(14)
        self._duty_box.setHorizontalSpacing(gap)
        # 给小屏双列保留姓名宽度，过长的职务和姓名允许折行。
        cell_w = (viewport.width() - gap * (columns - 1)) // columns
        compact = natural * lines > height or any(row.sizeHint().width() > cell_w for row in cells)
        for i, row in enumerate(cells):
            job, name = row.findChildren(QLabel)
            if compact:
                size = max(13, min(32, (cell_w - 30) // 4, (height // lines - 8) * 2 // 3))
                row.layout().setContentsMargins(0, 2, 0, 2)
                row.layout().setSpacing(4)
                for label in (job, name):
                    label.setStyleSheet(f'font-size: {size}px; min-width: 0; padding: 2px;')
                job.setMaximumWidth(max(32, cell_w // 2))
                job.setWordWrap(job.sizeHint().width() > job.maximumWidth())
                name_width = cell_w - min(job.sizeHint().width(), job.maximumWidth()) - 8
                name.setWordWrap(name.fontMetrics().horizontalAdvance(name.text()) > name_width)
            job.setFixedHeight(max(job.sizeHint().height(), job.heightForWidth(job.maximumWidth()) if job.wordWrap() else 0))
            row.setProperty('divider', i // columns < lines - 1)
            row.style().unpolish(row)
            row.style().polish(row)
            self._duty_box.addWidget(row, i // columns, i % columns, 1, 2 // columns)
            row.show()
        row_h = max(row.sizeHint().height() for row in cells)
        target = max(row_h, min(height // lines, round(row_h * 1.35)))
        for row in cells:
            row.setMinimumHeight(target)
        self._duty_box.setAlignment(Qt.AlignmentFlag.AlignVCenter)

    def _edit_onduty(self, row: int):
        view = self.main.onduty_tv
        model = (self._class_data().get('model_onduty_today')
                 if getattr(getattr(self.main, 'cloud', None), 'active', False) else view.model())
        index = (model.index(row, 0)
                 if model is not None and 0 <= row < model.rowCount()
                 else QModelIndex())
        self.main.openWn_Onduty(index)

    # ---- 应用
    def _app_available_width(self) -> int:
        """按中左栏的布局占比估算可用宽度。

        列数按窗口宽度决定，单元格宽度再扣除实际滚动条占用。
        """
        base = round(self.width() * 0.27)     # 中左栏占比
        return max(160, base - 48)           # 扣掉面板左右边距

    def _app_columns(self, names=()) -> int:
        """固定桌面式网格：一行 3 个（极窄窗口才退化为 2 个）。"""
        available = self._app_available_width()
        return 3 if available >= 3 * 64 else 2

    def _refresh_apps(self):
        main = self.main
        try:
            df = main.data['applications']._df
        except Exception:                        # noqa: BLE001
            return
        names = [str(v) for v in df.iloc[:, 0].tolist()] if len(df) else []
        paths = [str(v) for v in df.iloc[:, 1].tolist()] if df.shape[1] > 1 else [''] * len(names)
        columns = self._app_columns(names)
        viewport = self._app_scroll.viewport()
        sig = (tuple(names), tuple(paths), columns, viewport.width(), viewport.height())
        if sig == getattr(self, '_app_sig', None):
            return
        self._app_sig = sig

        while self._app_box.count() > 1:
            item = self._app_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

        grid_holder = QWidget()
        grid_holder.setObjectName('v2AppGrid')
        gh = QGridLayout(grid_holder)
        gh.setContentsMargins(0, 0, 0, 0)
        gh.setSpacing(6)
        slot = (viewport.height() - 2 * gh.verticalSpacing()) // 3
        available = max(1, viewport.width())
        cell_w = max(
            56, (available - (columns - 1) * gh.horizontalSpacing()) // columns)
        # 图标按实际窗口高度缩放，保留三行和应用名称所需空间。
        icon_px = max(18, min(round(self.height() * .06), cell_w - 12, slot))
        for col in range(columns):
            gh.setColumnStretch(col, 1)
            gh.setColumnMinimumWidth(col, cell_w)
        tiles = []
        for i, (name, path) in enumerate(zip(names, paths)):
            tile = _IconTile(name, path, i, icon_px=icon_px)
            tile.setFixedWidth(cell_w)       # 每格等宽，图标/文字才严格对齐
            tile.clicked.connect(lambda _=False, n=name: self._launch_app(n))
            gh.addWidget(tile, i // columns, i % columns, Qt.AlignmentFlag.AlignTop)
            tiles.append(tile)
        self._app_box.insertWidget(self._app_box.count() - 1, grid_holder)
        # 前三行始终保留位置，超过三行时仅应用列表滚动。
        for tile in tiles:
            tile.ensurePolished()
            overhead = tile.sizeHint().height() - icon_px
            size = max(18, min(icon_px, slot - overhead))
            tile.setIconSize(QSize(size, size))
        row_h = max((tile.sizeHint().height() for tile in tiles), default=icon_px)
        for i in range(3):
            gh.setRowMinimumHeight(i, max(row_h, min(slot, round(row_h * 1.35))))
        _fit_scroll_content(self._app_box)

    def _launch_app(self, name: str):
        tv = getattr(self.main, 'applink_tv', None)
        if tv is None or tv.model() is None:
            return
        model = tv.model()
        for r in range(model.rowCount()):
            for c in range(model.columnCount()):
                if str(model.index(r, c).data()) == name:
                    self.main.open_app(model.index(r, c))
                    return

    # ---- 消息
    def _sync_message_buttons(self):
        self.msg_smaller.setEnabled(self._message_pt > MESSAGE_SIZES[0])
        self.msg_larger.setEnabled(self._message_pt < MESSAGE_SIZES[-1])

    def _change_message_size(self, delta):
        index = MESSAGE_SIZES.index(self._message_pt) + delta
        if not 0 <= index < len(MESSAGE_SIZES):
            return
        cfg = load_user_settings()
        cfg['message_font_pt'] = MESSAGE_SIZES[index]
        try:
            save_user_settings(cfg)
        except OSError as error:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, '保存失败', f'无法保存消息字号：{error}')
            return
        self._message_pt = MESSAGE_SIZES[index]
        self._sync_message_buttons()
        self._refresh_messages()

    def _refresh_messages(self):
        main = self.main
        messages = []
        try:
            messages = list(self._class_data()['messages'] or [])
        except Exception:                        # noqa: BLE001
            messages = []

        items = []
        if messages:
            for m in messages:
                when = m.created_at.strftime('%Y-%m-%d %H:%M')
                items.append((m.title, m.body, m.author, when, m.id))
        else:
            # 兼容旧数据/测试：只有 message_html 时按段落拆
            html = ''
            try:
                html = self._class_data()['message_html'] or ''
            except Exception:                    # noqa: BLE001
                pass
            text = _strip_html(html)
            for block in [b.strip() for b in re.split(r'\n{2,}', text) if b.strip()]:
                lines = block.splitlines()
                items.append((lines[0][:60] if lines else '',
                              '\n'.join(lines[1:]), '', '', None))

        sig = (tuple(items), self.width(), self.height(), self._message_pt,
               self._msg_scroll.viewport().width())
        if sig == getattr(self, '_msg_sig', None):
            return
        self._msg_sig = sig

        while self._msg_box.count() > 1:
            item = self._msg_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

        self.msg_sub.setText(f'{len(items)} 条' if items else '暂无')
        for title, body, author, when, message_id in items[:12]:
            card = QFrame()
            card.setObjectName('v2MsgCard')
            v = QVBoxLayout(card)
            v.setContentsMargins(18, 14, 18, 14)
            v.setSpacing(12)
            t = QLabel(title or '（无标题）')
            t.setTextFormat(Qt.TextFormat.PlainText)
            t.setObjectName('v2MsgTitle')
            t.setWordWrap(True)
            t.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            v.addWidget(t)
            if body:
                b = QLabel()
                b.setTextFormat(Qt.TextFormat.RichText)
                text = escape(body).replace('\n', '<br>')
                b.setText(f'<div style="line-height:115%; white-space:pre-wrap">{text}</div>')
                b.setStyleSheet(f'font-size: {self._message_pt}pt;')
                b.setObjectName('v2MsgBody')
                b.setWordWrap(True)
                b.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                v.addWidget(b)
            meta = ' · '.join(part for part in (author, when) if part)
            if meta:
                mlabel = QLabel(meta)
                mlabel.setTextFormat(Qt.TextFormat.PlainText)
                mlabel.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                mlabel.setWordWrap(True)
                mlabel.setObjectName('v2MsgMeta')
                mlabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                v.addWidget(mlabel)
            card.mouseDoubleClickEvent = (
                lambda event, mid=message_id: self.main.openWn_Message(mid))
            self._msg_box.insertWidget(self._msg_box.count() - 1, card)

        if not items:
            empty = QLabel('暂无班级通知' if getattr(main, 'display_settings', None)
                           else '暂无消息，点右上角「＋ 新建」添加')
            empty.setObjectName('v2MsgEmpty')
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setWordWrap(True)
            self._msg_box.insertWidget(0, empty)
        # 按实际栏宽计算换行后的高度，避免长通知与下一张卡片重叠。
        width = self._msg_scroll.viewport().width()
        self._msg_box.parentWidget().setMinimumHeight(self._msg_box.heightForWidth(width))

    # ---- 校徽
    def _refresh_logo(self, force: bool = False):
        remote = getattr(self.main, 'school_logo', None)
        path = school_logo_path() if remote is None else remote.cacheKey()
        # 校徽放在左侧红栏底部，宽度跟随导航栏，高度受窗口高度限制
        width = max(96, self.sidebar.width() - 32)
        max_h = max(40, int(self.height() * .06))
        key = (path, width, max_h)
        if not force and key == self._logo_key:
            return
        pix = QPixmap(path) if remote is None else remote
        if remote is None and hasattr(self, 'campus_name'):
            self.campus_name.hide()
            self._logo_box.show()
        if remote is not None:
            self.campus_name.setText('班级菜单')
            self.campus_name.setVisible(pix.isNull())
            self._logo_box.setVisible(not pix.isNull())
            if pix.isNull():
                self.logo_lbl.clear()
                self._logo_key = key
        if pix.isNull():
            return
        scaled = pix.scaled(width, max_h,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        self.logo_lbl.setPixmap(scaled)
        # 只定高度，宽度交给侧栏；透明背景，避免红栏上出现白条
        self.logo_lbl.setFixedHeight(scaled.height())
        self._logo_key = key

    # ---- 窗口尺寸变化时重算布局与校徽
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_responsive_metrics()
        self._refresh_logo()


def install_v2_layout(main):
    """在旧界面之上盖一层 v2 四栏布局。

    旧控件不销毁也不重排（模型绑定、双击编辑、托盘、悬浮层逻辑都依赖它们），
    只是统一隐藏；v2 作为子控件铺满中央区域，尺寸跟随窗口变化。
    这样任何一步出问题，删掉这一行调用就回到 v1 界面。
    """
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtWidgets import QWidget

    central = main.centralWidget()

    class _Follower(QObject):
        def __init__(self, parent):
            super().__init__(parent)
            self.settle = QTimer(self)
            self.settle.setSingleShot(True)
            self.settle.timeout.connect(self.reflow)

        def reflow(self):
            if main.isMinimized() or not central.isVisible():
                return
            # Windows 恢复全屏时，DPI 和客户区的事件可能分开到达。
            # Qt 已经换算为逻辑像素，同尺寸恢复也要重算依赖视口的布局。
            main.layout().activate()
            v2.setGeometry(central.rect())
            v2._responsive_key = v2._top_font_key = None
            v2._signature = v2._duty_sig = v2._msg_sig = v2._cd_sig = None
            v2._apply_responsive_metrics()
            v2.layout().activate()
            v2.refresh()

        def eventFilter(self, obj, event):
            kind = event.type()
            if obj is central and kind == QEvent.Type.Resize:
                v2.setGeometry(central.rect())
            elif kind == QEvent.Type.WindowStateChange and obj is main:
                if main.isMinimized():
                    self.settle.stop()
                elif event.oldState() & Qt.WindowState.WindowMinimized:
                    self.settle.start(80)
            elif kind == QEvent.Type.DevicePixelRatioChange:
                self.settle.start(80)
            return False

    # 旧界面的所有子控件递归隐藏（表格常被包在中间容器里，只隐藏直接子控件会漏）
    for child in central.findChildren(QWidget):
        child.hide()

    v2 = MainV2(main)
    try:
        from config import QSS_DIR
        from tools.qss2qt import setQss
        setQss(QSS_DIR + 'v2_main.qss', v2)
    except Exception as e:                       # noqa: BLE001
        print(f'[v2] 样式应用失败: {e!r}')
    v2.setParent(central)
    v2.setGeometry(central.rect())
    v2.show()
    v2.raise_()

    follower = _Follower(central)
    central.installEventFilter(follower)
    main.installEventFilter(follower)
    main._v2_follower = follower
    main._v2 = v2
    main._fullscreen_key = QShortcut(QKeySequence('F11'), main)
    main._fullscreen_key.setAutoRepeat(False)
    main._fullscreen_key.activated.connect(main.toggle_fullscreen)
    return v2
