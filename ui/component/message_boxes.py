"""统一 Qt 标准弹窗的图标、按钮和键盘默认操作。"""

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import QDialogButtonBox, QMessageBox

from ui import tokens


_ACTIONS = {
    '删除消息': ('删除', '取消'),
    '删除提醒': ('删除', '取消'),
    '确认删除': ('删除', '取消'),
    '删除全部数据': ('继续确认', '取消'),
    '最后确认': ('删除全部数据', '取消'),
    '覆盖值日表': ('覆盖', '取消'),
    '覆盖名单': ('覆盖', '取消'),
    '覆盖临时课表': ('覆盖', '保留原课表'),
    '确认导入': ('导入并覆盖', '取消'),
    '发现新课程': ('加入课程单', '跳过'),
    '确认退出': ('退出向导', '继续设置'),
    '确认安装': ('继续安装', '取消'),
    '开始安装': ('退出并安装', '取消'),
    '这个时间已经过了': ('修改时间', '仍然保存'),
    '使用临时课表': ('使用', '重新设置'),
    '保存消息': ('保存', '不保存'),
}

_DESTRUCTIVE = {'删除', '继续确认', '删除全部数据', '覆盖', '导入并覆盖'}


def _badge(icon, size):
    color, symbol = {
        QMessageBox.Question: (tokens.COLORS['primary'], '?'),
        QMessageBox.Warning: ('#A65208', '!'),
        QMessageBox.Critical: ('#B42332', '×'),
        QMessageBox.Information: (tokens.COLORS['primary'], 'i'),
    }[icon]
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(pix.rect().adjusted(1, 1, -1, -1))
    font = QFont('Inter')
    font.setBold(True)
    font.setPixelSize(round(size * .66))
    painter.setFont(font)
    painter.setPen(QColor(tokens.contrast_ink(color)))
    painter.drawText(pix.rect(), Qt.AlignCenter, symbol)
    painter.end()
    return pix


def _button(button, text, role=None):
    if button is None:
        return
    button.setText(text)
    button.setMinimumHeight(46)
    if role:
        button.setProperty(role, True)
        button.style().unpolish(button)
        button.style().polish(button)


def _prepare(box):
    yes, no = _ACTIONS.get(box.windowTitle(), ('是', '否'))
    danger = yes in _DESTRUCTIVE
    _button(box.button(QMessageBox.Yes), yes, 'danger' if danger else 'primary')
    _button(box.button(QMessageBox.No), no)
    _button(box.button(QMessageBox.Ok), '确定', 'primary')
    _button(box.button(QMessageBox.Cancel), '取消')
    _button(box.button(QMessageBox.Save), '保存并关闭', 'primary')
    _button(box.button(QMessageBox.Discard), '放弃修改', 'danger')
    if danger:
        box.setDefaultButton(QMessageBox.No)
    if box.icon() != QMessageBox.NoIcon:
        size = max(42, round(box.fontMetrics().height() * 1.55))
        box.setIconPixmap(_badge(box.icon(), size))
    box.layout().setContentsMargins(24, 22, 24, 18)
    box.layout().setHorizontalSpacing(14)
    box.layout().setVerticalSpacing(18)
    box.adjustSize()


class MessageBoxStyle(QObject):
    """复用标准按钮返回值、Esc 处理和 Qt 的长文本自动换行。"""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Polish and isinstance(obj, QMessageBox):
            obj.setOption(QMessageBox.Option.DontUseNativeDialog, True)
        elif event.type() == QEvent.Show:
            if isinstance(obj, QMessageBox):
                _prepare(obj)
            elif isinstance(obj, QDialogButtonBox) and not isinstance(obj.window(), QMessageBox):
                _button(obj.button(QDialogButtonBox.Ok), '确定', 'primary')
                _button(obj.button(QDialogButtonBox.Cancel), '取消')
        return False
