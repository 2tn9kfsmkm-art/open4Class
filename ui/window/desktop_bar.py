"""Windows 顶部工作区预留及桌面班务栏。"""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QGridLayout, QWidget

from config import QSS_DIR
from services.diag import log
from tools.qss2qt import setQss
from ui.window.main_v2 import TopStripMixin


class AppBarData(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD), ('hWnd', wintypes.HWND),
        ('uCallbackMessage', wintypes.UINT), ('uEdge', wintypes.UINT),
        ('rc', wintypes.RECT), ('lParam', ctypes.c_ssize_t),
    ]


ABM_NEW, ABM_REMOVE, ABM_QUERYPOS, ABM_SETPOS = range(4)
ABE_TOP = 1
ABN_POSCHANGED = 1


class ShellBar:
    def __init__(self):
        self.send = ctypes.windll.shell32.SHAppBarMessage
        self.send.argtypes = (wintypes.DWORD, ctypes.POINTER(AppBarData))
        self.send.restype = ctypes.c_size_t
        register = ctypes.windll.user32.RegisterWindowMessageW
        self.callback = register('ClassManager.DesktopBar')
        self.taskbar_created = register('TaskbarCreated')
        self.registered = False
        self.rect = None

    def reserve(self, hwnd, width, height):
        data = AppBarData(ctypes.sizeof(AppBarData), hwnd, self.callback, ABE_TOP)
        if not self.registered:
            if not self.send(ABM_NEW, ctypes.byref(data)):
                raise OSError('Windows 未接受顶栏注册')
            self.registered = True
        data.rc = wintypes.RECT(0, 0, width, height)
        self.send(ABM_QUERYPOS, ctypes.byref(data))
        rc = data.rc
        rc.bottom = rc.top + height
        # SETPOS 也会触发位置通知，位置不变时避免重复提交。
        if (rc.left, rc.top, rc.right, rc.bottom) != self.rect:
            self.send(ABM_SETPOS, ctypes.byref(data))
            self.rect = (rc.left, rc.top, rc.right, rc.bottom)
        return self.rect

    def remove(self, hwnd):
        if self.registered:
            self.registered = False
            self.rect = None
            data = AppBarData(ctypes.sizeof(AppBarData), hwnd)
            self.send(ABM_REMOVE, ctypes.byref(data))


class DesktopBar(TopStripMixin, QWidget):
    def __init__(self, main, shell=None):
        flags = Qt.WindowType
        super().__init__(None, flags.Tool | flags.FramelessWindowHint
                         | flags.WindowStaysOnTopHint | flags.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.main = main
        self.shell = shell or ShellBar()
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.timeout.connect(self._place)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        self._build_top(grid)
        self.apply_theme()
        app = QApplication.instance()
        app.aboutToQuit.connect(self.dismiss)
        app.primaryScreen().geometryChanged.connect(self._reposition)
        app.primaryScreen().logicalDotsPerInchChanged.connect(self._reposition)

    def apply_theme(self):
        setQss(QSS_DIR + 'v2_main.qss', self)
        self._top_font_key = None
        self._reposition()

    def _top_double_click(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.main._restore_from_mini()

    def refresh(self):
        self._refresh_progress()
        self._refresh_clock()
        self._refresh_sidebar_text()
        self._refresh_countdowns()
        self._fit_top_bar()
        if self.height() != self._top_bar.height():
            self._reposition()

    def _reposition(self):
        if self.isVisible():
            self._pending.start(50)

    def _place(self):
        screen = QApplication.primaryScreen()
        width = screen.geometry().width()
        ratio = screen.devicePixelRatio()
        self.resize(width, self.height())
        self.refresh()
        height = self._top_bar.height()
        try:
            left, top, right, bottom = self.shell.reserve(
                int(self.winId()), round(width * ratio), round(height * ratio))
        except OSError as exc:
            log('appbar', str(exc))
            self.dismiss()
            return False
        self.setGeometry(round(left / ratio), round(top / ratio),
                         round((right - left) / ratio), round((bottom - top) / ratio))
        return True

    def present(self):
        if self.isVisible():
            return True
        if not self._place():
            return False
        self.show()
        return True

    def dismiss(self):
        self._pending.stop()
        if self.shell.registered:
            self.shell.remove(int(self.winId()))
        self.hide()

    def closeEvent(self, event):
        self.dismiss()
        super().closeEvent(event)

    def nativeEvent(self, event_type, message):
        shell = getattr(self, 'shell', None)
        if shell and self.isVisible():
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == shell.taskbar_created:
                shell.registered = False
                shell.rect = None
                self._reposition()
            elif msg.message == shell.callback and msg.wParam == ABN_POSCHANGED:
                self._reposition()
        return super().nativeEvent(event_type, message)
