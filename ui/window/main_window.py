import os
import sys
import json
from datetime import datetime
from functools import partial

from PySide6.QtWidgets import (
    QSizePolicy,
    QApplication, QMainWindow, QWidget, QMessageBox, QDialog, QMenu, QLabel,
    QHeaderView, QPushButton,
)
from PySide6.QtCore import QEvent, QModelIndex, QPoint, QTimer, Qt
from PySide6.QtGui import QPixmap, QIcon
from numpy import where

from windows.wn_Main import Ui_MainWindow as wn_Main
from ui.component.dropable_table import ClickToClearFilter

from ui.window.add_app_dialog import AddApp, LoadApp
import bootstrap
from ui.component.dialogs import wn_random
from ui.component.nonmodal import SingleDialogMixin
from ui.window.message_editor import wn_Message
from ui.window.setup_wizard import SetupWizard
from ui.window.table_editor import TableEditor
from ui.component.temp_schedule_editor import TempScheduleEditor
from ui.window.today_onduty_editor import TodayOndutyEditor
from ui.component.tray import TrayIcon
from ui.tokens import COLORS
from services.diag import log
from ui.component.touch import enable_touch_scroll
from ui.component.winutil import (
    force_foreground, foreground_covers_screen, is_shell_foreground,
)
from ui.window.mini_window import MiniController
from ui.window.reminder_card import ReminderCard
from ui.window.settings_window import SettingsDialog
from services.loading import loadPool, wait_all
from services.reminder_engine import ReminderEngine
from core.reminder import KIND_CLOCK, REPEAT_ONCE

from tools.PandasQModel import PandasQItemModel, q_read_csv
from tools.qss2qt import setQss
from config import *
from config import load_user_settings, save_user_settings, school_logo_path, visible_countdowns
from data.store import shared_store


def ensure_data_json():
    path = FILE_DIR + 'data.json'
    if not os.path.exists(path):
        with open(path, 'w', encoding=ENCODING) as f:
            json.dump({'last_login': datetime.today().strftime('%Y%m%d')}, f)


def _save_today_classlist(df, day=None):
    """把"今日课表"的编辑结果写成当天的临时课表（覆盖周模板）。"""
    try:
        if df.shape[1] == 0:
            return
        courses = [str(v) for v in df.iloc[:, 0].tolist()]
        shared_store().save_classlist_override(day or today.date(), courses)
    except Exception as e:                      # noqa: BLE001
        print(f'[classlist] 保存临时课表失败: {e!r}')


def save_today_classlist_and_times(df, side, day=None):
    """保存今日课表 + 当天临时作息（面板值等于原作息时删掉当天覆盖）。

    先 ``side.collect()`` 校验时间：填错（结束不晚于开始）直接抛
    ``ValueError``，课表和作息都不落库，由 TableEditor 弹「保存失败」。
    抽成模块级函数是为了能用 tmp 库直接测，不用构造整个 Main 窗口。
    """
    day = day or today.date()
    slots = side.collect()
    _save_today_classlist(df, day)
    store = shared_store()
    if side.matches_original():
        store.delete_lesson_time_overrides(day)
    else:
        store.save_lesson_time_overrides(day, slots)


def weekly_times_for_today(day=None):
    """今天"按星期几"的原作息（周模板）：数据库周模板 > settings 旧配置。

    **不含**当天的临时作息覆盖：「恢复原作息」和保存时判断"面板值是否
    等于原作息"都以这份为基准。悬浮窗/提醒要的是"今天生效值"，用
    :func:`lesson_times_for_today`。
    """
    from core.schedule import times_for_weekday
    from config import get_today_weekday

    day = day or datetime.now().date()
    weekday = get_today_weekday() or day.isoweekday()
    try:
        raw = shared_store().load_lesson_times()
        if raw:
            return times_for_weekday(raw, weekday)
    except Exception as e:                      # noqa: BLE001
        print(f'[schedule] 读取周模板作息失败: {e!r}')
    return times_for_weekday(
        load_user_settings().get('lesson_times'), weekday)


def lesson_times_for_today(day=None):
    """今天生效的作息：当天临时作息 > 今天的周模板。

    只影响「今天」：临时作息按日期存在 ``lesson_time_overrides`` 里，
    明天（不同日期）自然回退到周模板。抽成模块级函数是为了能脱离 Main
    单独测试（不用构造整个窗口）。
    """
    day = day or datetime.now().date()
    try:
        override = shared_store().load_lesson_time_overrides(day)
        if override:
            return list(override)
    except Exception as e:                      # noqa: BLE001
        print(f'[schedule] 读取当天临时作息失败: {e!r}')
    return weekly_times_for_today(day)


def _save_today_onduty(df):
    """今日值日窗口保存：只替换当天记录，未来日期一格都不动。

    这里**不能**吞异常：``TableEditor.on_finish`` 靠 ``on_save`` 抛错来
    提示「保存失败」并保持窗口打开。早先的 try/except 只打印日志，窗口
    照样 accept，用户以为已保存，关窗后当天改动全部丢失。
    """
    shared_store().save_onduty_for_date(today.date(), df)


class Main(wn_Main, SingleDialogMixin, QMainWindow):
    def __init__(self):
        super().__init__()
        ensure_data_json()
        from services.class_cloud import Cloud
        self.cloud = Cloud(self)
        self.display_settings = self.cloud.settings
        self.school_logo = self.cloud.logo if self.cloud.active else None

        centralWidget = QWidget()
        self.setCentralWidget(centralWidget)
        self.setupUi(centralWidget)

        
        cfg = load_user_settings()
        self.setWindowTitle(f'{cfg["class_full_name"]}  班级管理系统')
        self.title_l.setText(f'{cfg["school_name"]} {cfg["class_full_name"]}')

        # 样式
        setQss(QSS_DIR + 'title.qss', self.title_l)
        setQss(QSS_DIR + 'tableview.qss', self.onduty_tv)
        self.onduty_tv.setToolTip('双击调整今日值日')
        # 课表行数多（10~12 行），单元格上下内边距比其他表格再收一点，
        # 免得出现纵向滚动条
        setQss(QSS_DIR + 'tableview.qss', self.classlist_tv,
               extra='QTableView::item { padding: 6px 5px; }')
        # 课表列宽按内容：字体放大时不再被省略号截断
        self.classlist_tv.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents)
        setQss(QSS_DIR + 'applink.qss', self.applink_tv)
        setQss(QSS_DIR + 'sidebar.qss', self.sidebar_wg)

        # Logo：记住原图，显示时按侧栏宽度等比拉伸
        self._logo_source = QPixmap(school_logo_path())
        self._fit_logo()

        # 侧栏最小宽度跟着字体走：300% 缩放下 24pt 的日期需要更宽的栏
        _fm = self.time_l.fontMetrics()
        self.sidebar_wg.setMinimumWidth(max(
            260,
            max(_fm.horizontalAdvance('2026年'),
                _fm.horizontalAdvance('周三')) + 60))

        # 倒计时
        self._countdown_labels = []
        self._render_countdowns()

        # 时钟
        self.timer = QTimer()
        self.timer.timeout.connect(self.updateClock)
        self.timer.start(1000)
        self.updateClock()

        # 信号连接（只连接一次，避免 play 重复连接）
        self.onduty_tv.activated.connect(self.openWn_Onduty)
        self.classlist_tv.activated.connect(self.openWn_classlist)
        self.applink_tv.clicked.connect(self.open_app)
        self.applink_tv.setContextMenuPolicy(Qt.CustomContextMenu)
        self.applink_tv.customContextMenuRequested.connect(self._on_app_context_menu)
        self.random_pb.clicked.connect(self.openWn_random)
        self.message_tb.mouseDoubleClickEvent = self._on_message_double_click
        self.icon_l.clicked.connect(self.open_start_menu)

        # 点表格空白处清除选中（Qt 默认不清，选中框会一直留着）
        self._clear_filter = ClickToClearFilter(self)
        for _tv in (self.onduty_tv, self.classlist_tv):
            _tv.viewport().installEventFilter(self._clear_filter)

        log('app', 'main window ready')

        # v2 主界面：四栏布局盖在旧界面之上（旧控件隐藏但仍工作）
        try:
            from ui.window.main_v2 import install_v2_layout
            setQss(QSS_DIR + 'v2_main.qss', self)
            install_v2_layout(self)
        except Exception as e:                  # noqa: BLE001
            print(f'[v2] 布局安装失败，保持 v1 界面: {e!r}')

        # 数据加载
        for _tv in (self.classlist_tv, self.onduty_tv, self.applink_tv):
            enable_touch_scroll(_tv)

        self.data = loadPool(parent=self, widget=self)

        # 系统托盘（希沃上可能不可用，可用才建）
        self.tray = None
        if TrayIcon.available():
            self.tray = TrayIcon(
                RESOURCE_DIR + 'icon.png',
                on_show_main=self._restore_from_mini,
                on_show_mini=lambda: self.mini.show_all(),
                on_quit=self.quit_app,
                parent=self,
            )
            self.tray.show()

        # 悬浮层随前台状态自动出现/消失（每 0.4 秒判断一次）
        self._mini_poll = QTimer(self)
        self._mini_poll.setInterval(400)
        self._mini_poll.timeout.connect(self._poll_mini)
        self._mini_poll.start()

        # 三层窗口：主窗口 --最小化--> 悬浮窗 --20 秒--> 右下角小方块
        self.mini = MiniController(
            courses_provider=self._today_courses,
            countdowns_provider=lambda: visible_countdowns(self.display_settings or load_user_settings()),
            lesson_times_provider=self._today_lesson_times,
            on_back=self._restore_from_mini,
        )
        self._configure_desktop_bar()

        # 待办提醒：引擎每 5 秒扫一次，到点弹右下角卡片
        self.reminder_card = None
        self.reminder_engine = ReminderEngine(
            settings_getter=load_user_settings,
            save_settings=save_user_settings,
            parent=self)
        self.reminder_engine.due.connect(self._on_reminders_due)
        self.cloud.changed.connect(self._apply_cloud)
        self.cloud.status_changed.connect(self._cloud_status)
        if self.cloud.active:
            self._apply_cloud()
        self.reminder_engine.start()

        # 启动后静默查一次更新（每天最多一次；失败不打扰）
        self._update_checker = None
        QTimer.singleShot(5000, self._start_auto_update_check)

    # ---------- 班级同步 ----------
    def _apply_cloud(self):
        cloud = self.cloud
        if getattr(self, '_rollcall_generation', None) != cloud.generation:
            self._rollcall_generation = cloud.generation
            if getattr(self, 'wn_random', None) is not None:
                self.wn_random.close()
        self.display_settings = cloud.settings
        self.school_logo = cloud.logo if cloud.active else None
        self.reminder_engine.set_schedule_store(cloud if cloud.active else None)
        color = (cloud.settings or load_user_settings()).get('theme_color', '#9B0D14')
        if color != getattr(self, '_applied_cloud_color', None):
            self._applied_cloud_color = color
            self.apply_theme()
            if self.mini.desktop:
                self.mini.desktop.apply_theme()
        self._reload_general()
        if getattr(self, '_v2', None):
            self._v2.refresh_logo()
            self._v2._msg_sig = None
            self._v2.refresh()
        self._cloud_status()

    def _cloud_status(self):
        view = getattr(self, '_v2', None)
        if not view:
            return
        cloud = self.cloud
        view.msg_add_btn.setVisible(not cloud.active or cloud.can('edit_messages'))
        view.random_btn.setEnabled(not cloud.active or cloud.online)
        view.random_btn.setToolTip('云端点名需要连接服务器' if cloud.active and not cloud.online else '')
        view.sync_status.setText(cloud.status)
        view.sync_status.setVisible(cloud.active and not cloud.online)

    def _start_auto_update_check(self):
        """开机自动检查更新：打包版每天最多一次、失败静默。

        门槛用 ``auto_check_allowed()`` 而不是 ``is_installed_build()``：
        旧安装器的标记/注册表可能缺失，安装版会被误判成便携版；若拿安装版
        判定当门槛，这些用户就永远收不到更新。是否自动安装仍由更新窗口
        里的 ``can_auto_install`` 决定。
        """
        try:
            from services import updater
            # 先消费上次更新的安装结果（版本校验），再写本进程启动环境头
            updater.consume_install_result()
            updater.log_session_start()
            status = updater.log_installation_status()
            if not updater.auto_check_allowed():
                updater.log_update(
                    'check', f'跳过自动检查：{updater.auto_check_skip_reason()}')
                return
            cfg = load_user_settings()
            if not cfg.get('auto_check_update', True):
                updater.log_update('check', '跳过自动检查：用户关闭了自动检查')
                return
            if not updater.should_check(cfg.get('last_update_check', '')):
                return
            updater.log_update(
                'check',
                f'自动检查更新（installed={status.get("installed")} '
                f'method={status.get("method")}，'
                f'当前版本 {updater.current_version()}）')

            from ui.window.update_dialog import UpdateChecker
            checker = UpdateChecker(self)
            checker.found.connect(self._on_update_found)
            checker.failed.connect(self._on_auto_update_failed)
            self._update_checker = checker
            checker.start()
        except Exception as e:                  # noqa: BLE001
            print(f'[update] 自动检查失败: {e!r}')
            self._update_checker = None
            try:
                import traceback
                from services import updater as updater_mod
                updater_mod.log_update(
                    'error', f'自动检查异常: {e!r}\n{traceback.format_exc()}')
            except Exception:                   # noqa: BLE001
                pass

    def _on_auto_update_failed(self, message):
        """自动检查失败：写日志，然后清掉 checker 引用（不打扰用户）。"""
        try:
            from services import updater
            updater.log_update('check-failed', str(message))
        except Exception:                       # noqa: BLE001
            pass
        QTimer.singleShot(0, lambda: setattr(self, '_update_checker', None))

    def _on_update_found(self, release, current):
        from core.release import is_newer
        from services import updater
        from ui.window.update_dialog import UpdateDialog

        self._update_checker = None
        self._remember_update_check()
        if release.get('prerelease'):
            return
        version = release.get('version')
        if not is_newer(version, current):
            return
        if load_user_settings().get('skipped_version') == version:
            return                            # 这个版本用户已经点过「稍后」

        dialog = UpdateDialog(release, current, self,
                              can_auto_install=updater.is_installed_build())
        if dialog.exec() != dialog.Accepted:
            self._remember_update_check(skipped_version=version)

    def _remember_update_check(self, **fields):
        try:
            from services import updater
            cfg = load_user_settings()
            cfg['last_update_check'] = updater.now_stamp()
            cfg.update(fields)
            save_user_settings(cfg)
        except Exception:                       # noqa: BLE001
            pass

    def reload_data(self):
        """重新跑一遍数据加载（重跑向导后调用）。"""
        try:
            from data.store import reset_shared_store
            reset_shared_store()
            self._countdown_labels = []
            self._render_countdowns()
            self.data = loadPool(parent=self, widget=self)
        except Exception as e:                  # noqa: BLE001
            print(f'[reload] 重新加载失败: {e!r}')

    # ---------- 悬浮层显示策略 ----------
    def _configure_desktop_bar(self):
        if QApplication.platformName() == 'windows' and getattr(self, '_v2', None) is not None:
            enabled = load_user_settings().get('desktop_bar', True)
            self.mini.configure_desktop(self, enabled)

    def _poll_mini(self):
        """决定悬浮层是否显示。

        规则（按优先级）：
            1. 拖小窗 / 刚拖完 → 不动
            2. 主窗口最小化 → 显示
            3. 前台是本程序的主窗口 → 收起
            4. 前台是本程序的悬浮层自己 → 保持显示（否则会自己闪）
            5. 没显示时，别的程序铺满屏幕（最大化/全屏）→ 显示
            6. 其它情况 → 保持现状（已经显示就不收）
        """
        import time

        mini = getattr(self, 'mini', None)
        if mini is None:
            return
        if mini.use_desktop:
            from ui.component.winutil import foreground_is_fullscreen
            active = QApplication.activeWindow()
            if not self.isMinimized() and (self.isActiveWindow() or (
                    active is not None and self.isAncestorOf(active))):
                if mini.is_visible():
                    mini.hide_all()
                return self._refresh_reminder_placement()
            if foreground_is_fullscreen():
                if mini.desktop.isVisible():
                    mini.desktop.dismiss()
                if not mini.chip.isVisible():
                    mini.chip.place()
                    mini.chip.show()
                return self._refresh_reminder_placement()
            if mini.chip.isVisible() and not mini.desktop.isVisible():
                mini.show_all()
        if getattr(mini.chip, '_dragging', False) or mini.is_holding():
            return self._refresh_reminder_placement()

        if self.isMinimized():
            if not mini.is_visible():
                log('poll', 'minimized -> show_all')
                mini.show_all()
            return self._refresh_reminder_placement()

        active = QApplication.activeWindow()
        if active is self:
            if mini.is_visible():
                mini.hide_all()
            return self._refresh_reminder_placement()
        if active is mini.bar or active is mini.chip:
            # 用户正在操作悬浮层本身，别收
            if not mini.is_visible():
                mini.show_all()
            return self._refresh_reminder_placement()

        # 已经显示的情况下，只要不是回到主窗口就一直留着：
        # 前面开个小窗口、点开始菜单都不该把它弄没。
        if not mini.is_visible() and not is_shell_foreground() \
                and foreground_covers_screen():
            mini.show_all()
        self._refresh_reminder_placement()

    # ---------- 悬浮窗数据 ----------
    def _today_lesson_times(self):
        """优先用数据库里的作息（当天临时作息 > 按星期），再退回 settings。"""
        if getattr(self, 'cloud', None) and self.cloud.active:
            return self.cloud.times
        return lesson_times_for_today()

    def _today_courses(self) -> list:
        if getattr(self, 'cloud', None) and self.cloud.active:
            return self.cloud.courses
        try:
            df = self.data['model_classlist_today']._df
            return [str(v) for v in df.iloc[:, 0].tolist()]
        except Exception:                       # noqa: BLE001
            return []

    def show_startup_mode(self):
        # setupUi 设置的是中央控件，顶层窗口需要在首次全屏前单独指定还原尺寸。
        area = self.screen().availableGeometry()
        dx, dy = area.width() // 20, area.height() // 20
        self.setGeometry(area.adjusted(dx, dy, -dx, -dy))
        cfg = load_user_settings()
        mode = cfg.get('startup_display', 'fullscreen')
        fullscreen = mode == 'fullscreen' or (
            mode == 'remember' and cfg.get('last_fullscreen', True))
        self._before_fullscreen_maximized = True
        if getattr(self, '_v2', None) is not None and fullscreen:
            self.showFullScreen()
        else:
            self.showMaximized()

    def remember_display_mode(self):
        cfg = load_user_settings()
        if cfg.get('startup_display') == 'remember':
            cfg['last_fullscreen'] = (getattr(self, '_was_fullscreen', False)
                                      if self.isMinimized() else self.isFullScreen())
            try:
                save_user_settings(cfg)
            except OSError as exc:
                log('display', f'无法保存全屏状态：{exc}')

    def toggle_fullscreen(self):
        state = Qt.WindowState
        if not self.isFullScreen():
            self._before_fullscreen_maximized = self.isMaximized()
            target = state.WindowFullScreen
        elif getattr(self, '_before_fullscreen_maximized', True):
            target = state.WindowMaximized
        else:
            target = state.WindowNoState

        # Windows 切换边框时会产生多次尺寸事件，等最终布局就位后再绘制。
        self.setUpdatesEnabled(False)
        self.setWindowState(target)
        # 最大化的原生 resize 晚于零延时计时器，留出两个 60Hz 刷新周期。
        QTimer.singleShot(34, self, self._finish_display_change)

    def _finish_display_change(self):
        try:
            self.layout().activate()
            self._v2.refresh()
        finally:
            self.setUpdatesEnabled(True)

    def _restore_from_mini(self):
        mini = getattr(self, 'mini', None)
        if mini is not None:
            mini.hide_all()
        log('restore', f'enter minimized={self.isMinimized()} '
                       f'modal={type(self._visible_modal()).__name__ if self._visible_modal() else None}')
        """从悬浮层回到主界面。

        如果此时开着模态窗口（设置、向导等），主窗口是被禁用的，
        直接 activateWindow 只会"叮"一声。这种情况把模态窗口带到前面，
        主窗口在它后面恢复。
        """
        from PySide6.QtWidgets import QApplication, QDialog

        modal = None
        for widget in QApplication.topLevelWidgets():
            if (isinstance(widget, QDialog) and widget.isVisible()
                    and widget.parent() is self):
                modal = widget
                break

        if self.isMinimized():
            if getattr(self, '_was_fullscreen', self.isFullScreen()):
                self.showFullScreen()
            elif getattr(self, '_was_maximized', False):
                self.showMaximized()
            else:
                self.showNormal()

        if modal is not None:
            log('restore', 'raise modal')
            modal.raise_()
            modal.activateWindow()
            return

        force_foreground(self, maximize=self.isMaximized())

    def _visible_modal(self):
        """当前属于主窗口的可见模态对话框（设置、向导等）。"""
        from PySide6.QtWidgets import QDialog

        for widget in QApplication.topLevelWidgets():
            if (isinstance(widget, QDialog) and widget.isVisible()
                    and widget.isModal() and widget.parent() is self):
                return widget
        return None

    # ---------- 最小化 / 恢复 ----------
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized() and not event.oldState() & Qt.WindowState.WindowMinimized:
                self._was_fullscreen = bool(event.oldState() & Qt.WindowState.WindowFullScreen)
                self._was_maximized = bool(event.oldState() & Qt.WindowState.WindowMaximized)
            modal = self._visible_modal()
            log('state', f'minimized={self.isMinimized()} '
                         f'active={self.isActiveWindow()} '
                         f'modal={type(modal).__name__ if modal else None}')
        mini = getattr(self, 'mini', None)
        if mini is None:
            return

        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized() and self._visible_modal() is not None:
                # 模态窗口开着时没法操作悬浮层（输入被拦），直接回到主界面
                QTimer.singleShot(0, self._restore_from_mini)
                return
            if self.isMinimized():
                # 用 singleShot 让窗口状态先落定，再摆悬浮窗
                QTimer.singleShot(0, self._poll_mini)
                QTimer.singleShot(0, self._refresh_reminder_placement)
            elif mini.is_visible() and self.isActiveWindow():
                mini.hide_all()
                QTimer.singleShot(0, self._refresh_reminder_placement)
            return

        # 悬浮层的显示/隐藏交给 _poll_mini 轮询处理：
        # 只靠激活事件会漏掉"从桌面点回来""关掉上层窗口"这些路径。

    def closeEvent(self, event):
        if getattr(self, '_really_quit', False):
            mini = getattr(self, 'mini', None)
            if mini is not None:
                mini.hide_all()
            tray = getattr(self, 'tray', None)
            if tray is not None:
                tray.hide()
            super().closeEvent(event)
            return
        # × = 收进悬浮窗，程序继续待命（真要退出走托盘或设置里的「退出程序」）
        event.ignore()
        self.showMinimized()

    def quit_app(self):
        self._really_quit = True
        try:
            self.reminder_engine.stop()
        except Exception:                       # noqa: BLE001
            pass
        if self.reminder_card is not None:
            self.reminder_card.close()
        self.close()

    def updateClock(self):
        time_str = datetime.now().strftime('%Y年\n%m月%d日\n%H:%M:%S\n' + wordday)
        self.time_l.setText(time_str)
        self._update_countdowns()
        mini = getattr(self, 'mini', None)
        if mini is not None and mini.is_visible():
            mini.refresh()

    def _render_countdowns(self):
        """按 settings.json 的 countdowns 重建左侧栏倒计时标签。"""
        layout = self.verticalLayout

        # 清理旧标签（首次运行时的硬编码两个 + 之前渲染过的）
        for attr in ('countdown_l', 'nextclass_l'):
            lbl = getattr(self, attr, None)
            if lbl is not None:
                layout.removeWidget(lbl)
                lbl.deleteLater()
                setattr(self, attr, None)
        for lbl in self._countdown_labels:
            layout.removeWidget(lbl)
            lbl.deleteLater()
        self._countdown_labels = []

        cfg = load_user_settings()
        countdowns = visible_countdowns(cfg)

        idx_time = layout.indexOf(self.time_l)
        insert_at = idx_time + 1
        for _ in countdowns:
            lbl = QLabel(self.sidebar_wg)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setMinimumSize(100, 180)
            layout.insertWidget(insert_at, lbl)
            self._countdown_labels.append(lbl)
            insert_at += 1

        # 重置拉伸：时间 / 倒计时等比，底部设置区（按钮 + logo）固定高度
        for i in range(layout.count()):
            w = layout.itemAt(i).widget()
            fixed = w in (self.setting_pb, self.icon_l)
            layout.setStretch(i, 0 if fixed else 1)

        self._update_countdowns()

    def _update_countdowns(self):
        if not self._countdown_labels:
            return
        now = datetime.now()
        cfg = load_user_settings()
        countdowns = visible_countdowns(cfg)
        for lbl, cd in zip(self._countdown_labels, countdowns):
            label = cd.get('label', '目标')
            date_str = cd.get('date', '')
            try:
                target = datetime.strptime(date_str, '%Y-%m-%d')
                days = (target - now).days + 1
                lbl.setText(
                    f'<p><span style="font-size:20pt;font-weight:bold;">'
                    f'距离{label}还有 </span></p>'
                    f'<p><span style="font-size:40pt;font-weight:bold;">{days}</span>'
                    f'<span style="font-size:20pt;font-weight:bold;"> 天</span></p>'
                )
            except Exception:
                lbl.setText(f'<p>{label}</p><p>{date_str}</p>')

    def _on_message_double_click(self, event):
        self.openWn_Message()

    def _on_app_context_menu(self, pos):
        index = self.applink_tv.indexAt(pos)
        if not index.isValid():
            return
        appname = index.data()
        # 空单元格 / 右下角的“添加”按钮不弹菜单
        if not appname or appname == '...':
            return

        menu = QMenu(self)
        act_del = menu.addAction(f'删除 "{appname}"')
        act_del.triggered.connect(partial(self._delete_app, appname))
        menu.exec(self.applink_tv.viewport().mapToGlobal(pos))

    def _delete_app(self, appname):
        ans = QMessageBox.question(
            self, '确认删除',
            f'确定要删除应用 "{appname}" 吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return

        chain = self.data.app_chain
        if not chain.delete(appname):
            QMessageBox.warning(self, '提示', f'删除 "{appname}" 失败，请检查 CSV 是否被占用')
            return

        # 同步刷新界面
        chain.play(self)
        # open_app 读的是 self.data['applications']，需要同步
        self.data.results['applications'] = chain.applications

    def open_start_menu(self):
        """点 logo 弹出开始菜单；开着时再点一次收起。

        面板是 Qt.Popup：点 logo 时那一击会先关掉面板、再传给 logo，
        "关闭"与"重新打开"会撞在一起。用 _menu_closed_at 做 0.4 秒防抖，
        让关闭它的那一下不会又把它打开。
        """
        import time
        from ui.component.start_menu import StartMenu

        closed_at = getattr(self, '_menu_closed_at', 0.0)
        if closed_at and (time.monotonic() - closed_at) < 0.4:
            self._menu_closed_at = 0.0
            return                       # 这一下是关闭动作，忽略

        current = getattr(self, '_start_menu', None)
        if current is not None and current.isVisible():
            current.close()
            self._start_menu = None
            return

        # v2 里真正的侧栏是 main_v2.sidebar；旧的 sidebar_wg 已隐藏，
        # 再用它定位会得到 (0, 0)，菜单就被挤到屏幕左上角。
        v2 = getattr(self, '_v2', None)
        if v2 is not None and v2.sidebar.isVisible():
            sidebar = v2.sidebar
            logo = v2.logo_lbl
        else:
            sidebar = self.sidebar_wg
            logo = self.icon_l

        menu = StartMenu(
            on_settings=lambda: self.open_settings(),
            on_minimize=lambda: self.showMinimized(),
            on_fullscreen=(lambda: self.toggle_fullscreen()) if v2 is not None else None,
            on_quit=lambda: self.quit_app(),
            parent=self,
        )
        menu.on_closed = lambda: setattr(
            self, '_menu_closed_at', time.monotonic())

        # 盖住当前可见侧栏，但把底部 logo 让出来：还能再点图标收起。
        logo_h = (logo.height() + 24) if logo.isVisible() else 24
        top_left = sidebar.mapToGlobal(QPoint(0, 0))
        menu.show_over(top_left, sidebar.width(),
                       max(120, sidebar.height() - logo_h))
        self._start_menu = menu          # 持有引用，避免被回收

    def open_settings(self):
        """打开设置。

        用非模态 show() 而不是 exec()：模态会拦掉同程序其它窗口的输入，
        最小化后连「班级」小窗都点不动（系统只会响一声）。
        """
        existing = getattr(self, '_settings_dlg', None)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return

        dlg = SettingsDialog(self)
        dlg.setModal(False)                 # 明确非模态
        dlg.changed.connect(self._on_settings_changed)
        self._settings_dlg = dlg            # 持有引用，避免被回收
        dlg.finished.connect(self._drop_settings_dlg)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _drop_settings_dlg(self, _result=0):
        """设置窗口关闭后真正销毁，否则每开一次就多留一份（8 个 Tab）。"""
        dlg = getattr(self, '_settings_dlg', None)
        self._settings_dlg = None
        if dlg is not None:
            dlg.deleteLater()

    def _on_settings_changed(self, keys: set):
        for k in keys:
            fn = {
                'general':   self._reload_general,
                'stu':       self._reload_stu,
                'classlist': self._reload_classlist,
                'onduty':    self._reload_onduty,
                'countdown': self._render_countdowns,   # 新增
                'reminders': self._reload_reminders,
            }.get(k)
            if fn:
                fn()
        # v2 的所有面板统一在设置保存后刷新一次（课表/值日/倒计时/消息都可能变）。
        v2 = getattr(self, '_v2', None)
        if v2 is not None:
            if 'general' in keys:
                v2.apply_theme()          # 顺带把学校名/班级名换成新值
                self._configure_desktop_bar()
            v2.refresh()

    # ---------- 待办提醒 ----------
    def _reload_reminders(self):
        """设置里改完提醒：重读配置并重算今天的候选点。"""
        try:
            self.reminder_engine.reload()
        except Exception as e:                  # noqa: BLE001
            log('reminder', f'重新加载失败: {e!r}')

    def _on_reminders_due(self, items):
        """引擎说「该响这些了」：弹卡片 + 托盘气泡 + 可选提示音。"""
        if not items:
            return
        try:
            if self.reminder_card is None:
                self.reminder_card = ReminderCard()
                self.reminder_card.cleared.connect(
                    self._on_reminder_card_cleared)
                self.reminder_card.nagged.connect(self._on_reminder_nagged)
                self.reminder_card.item_finished.connect(
                    self._on_reminder_item_finished)
            self.reminder_card.set_avoid_rects(self._reminder_avoid_rects())
            self.reminder_card.add_items(items)

            titles = '、'.join(
                str((entry.get('reminder') or {}).get('title') or '提醒')
                for entry in items[:3])
            if self.tray is not None:
                self.tray.notify('现在要做', titles)
            if self._reminder_sound_enabled(items):
                self._play_reminder_sound()
        except Exception as e:                  # noqa: BLE001
            log('reminder', f'弹出提醒失败: {e!r}')

    def _on_reminder_card_cleared(self):
        """卡片清空后丢掉引用，下次到点再新建（避免留着空窗口）。"""
        if self.reminder_card is not None:
            self.reminder_card.deleteLater()
        self.reminder_card = None

    def _on_reminder_item_finished(self, payload):
        """一次性提醒处理完就从列表删掉，别留一条停用的残骸。"""
        reminder = (payload or {}).get('reminder') or {}
        trigger = reminder.get('trigger') or {}
        repeat = trigger.get('repeat') or {}
        if trigger.get('kind') != KIND_CLOCK or repeat.get('type') != REPEAT_ONCE:
            return
        self.reminder_engine.remove_reminder(reminder.get('id'))

    def _on_reminder_nagged(self, item):
        """「隔一会儿再提醒」到点，重新响一声。"""
        if self._reminder_sound_enabled([{'reminder': item}]):
            self._play_reminder_sound()

    def _reminder_sound_enabled(self, items) -> bool:
        """单条设置优先：True 强制响，False 强制静音，None 跟随全局。"""
        try:
            global_on = bool(load_user_settings().get('reminder_sound'))
        except Exception:                       # noqa: BLE001
            global_on = False
        forced = [((entry.get('reminder') or {}).get('sound'))
                  for entry in items or []]
        if any(flag is True for flag in forced):
            return True
        if forced and all(flag is False for flag in forced):
            return False
        return global_on

    @staticmethod
    def _play_reminder_sound():
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:                       # noqa: BLE001
            pass

    def _reminder_avoid_rects(self):
        """悬浮层此刻占的位置：顶条和右下角小方块分别算，不能 union。"""
        try:
            mini = self.mini
            return [widget.frameGeometry()
                    for widget in (mini.bar, mini.chip)
                    if widget.isVisible()]
        except Exception:                       # noqa: BLE001
            return []

    def _refresh_reminder_placement(self):
        """悬浮层显隐/移动后，让已经显示的提醒卡片重新避让。"""
        card = getattr(self, 'reminder_card', None)
        if card is None:
            return
        try:
            card.set_avoid_rects(self._reminder_avoid_rects())
        except Exception as e:                  # noqa: BLE001
            log('reminder', f'重新定位卡片失败: {e!r}')

    def _reload_general(self):
        cfg = dict(load_user_settings())
        if getattr(self, 'display_settings', None):
            cfg.update(self.display_settings)
        self.setWindowTitle(f'{cfg["class_full_name"]}  班级管理系统')
        self.title_l.setText(f'{cfg["school_name"]} {cfg["class_full_name"]}')

    def _reload_stu(self):
        self.data.stu_chain.load()
        self.data.stu_chain.process()

    def _reload_classlist(self):
        self.data.classlist_chain.load()
        self.data.classlist_chain.process()
        self.data.classlist_chain.play(self)

    def _reload_onduty(self):
        self.data.onduty_chain.load()
        self.data.onduty_chain.process()
        self.data.onduty_chain.play(self)


    def openWn_random(self):
        if getattr(self, 'cloud', None) and self.cloud.active:
            from ui.window.cloud_settings import open_cloud_action
            return open_cloud_action(self, 'random')
        # 非模态下连点会开出多个「随机点人」窗口。
        # 但再点一次的本意是「再抽一个人」，所以复用已有窗口并重新抽，
        # 而不是简单地把旧窗口抬到前面（那样点了没反应，像卡住）。
        if self.reuse_dialog('wn_random'):
            self.wn_random.retry()
            return
        names = self.data['stu_model']._df['name'].tolist()
        dlg = self.track_dialog('wn_random', wn_random(data=names))
        dlg.show()
        dlg.raise_()

    def openWn_classlist(self, lesson: QModelIndex|None = None):
        if getattr(self, 'cloud', None) and self.cloud.active:
            from ui.window.cloud_settings import open_cloud_action
            return open_cloud_action(self, 'classlist', lesson=lesson)
        # 同一个编辑窗口同时只能存在一个：两个编辑器共用一个 model，
        # 后关的那个会把先改的内容覆盖掉
        if self.reuse_dialog('wn_classlist'):
            return
        # v2 卡片可能只提供节次；没有索引时也要能打开编辑器，
        # 不能像旧表格那样把 None 当成“用户没点中”直接返回。
        if lesson is None or not lesson.isValid():
            model = self.classlist_tv.model()
            lesson = (model.index(0, 0)
                      if model is not None and model.rowCount() > 0
                      else QModelIndex())
        data = lesson.data() if lesson.isValid() else None
        self.onduty_tv.clearSelection()
        selected_index = list(zip(*where(
            self.data['model_classlist_today']._df == data)))

        # 按实际行数决定窗口大小（+1 为表头行）
        n_rows = self.data['model_classlist_today']._df.shape[0]
        show_size = f'{max(n_rows + 1, 2)}x5'

        # 左侧「临时作息（仅今天）」：面板显示今天生效值（有覆盖用覆盖），
        # 但"原作息"基准必须是周模板 —— 否则已有覆盖时点完成/恢复原作息
        # 会把覆盖本身当成基准，误删覆盖或"恢复"成覆盖值。
        # 只动这个日期，周模板和其他日期都不碰。
        day = today.date()
        weekly_times = weekly_times_for_today(day)
        try:
            override = shared_store().load_lesson_time_overrides(day)
        except Exception as e:                  # noqa: BLE001
            print(f'[classlist] 读取当天临时作息失败: {e!r}')
            override = []
        side = TempScheduleEditor(rows=n_rows)
        side.set_original(weekly_times)
        side.set_times(override or weekly_times)

        def _save_classlist_and_times(df):
            """保存课表 + 当天临时作息；面板值等于原作息时删掉覆盖。"""
            save_today_classlist_and_times(df, side, day)

        if len(selected_index):
            dlg = TableEditor(
                self.data['model_classlist_today'],
                selected_index=selected_index,
                filter=self.data['classes'], title='调整课表',
                savepath='',
                on_save=_save_classlist_and_times,
                show_size=show_size, default_simple=True,
                row_ops=True,                       # ← 允许加/删行
                side_widget=side)                   # ← 左侧临时作息面板
        else:
            dlg = TableEditor(
                self.data['model_classlist_today'],
                filter=self.data['classes'], title='调整课表',
                savepath='',
                on_save=_save_classlist_and_times,
                default_simple=True, show_size=show_size,
                row_ops=True,                       # ← 允许加/删行
                side_widget=side)                   # ← 左侧临时作息面板

        self.track_dialog('wn_classlist', dlg)
        dlg.finished.connect(self._after_classlist_edit)
        dlg.show()
        dlg.raise_()

    def _after_classlist_edit(self, _result=0):
        self.data.classlist_chain.play(self)
        self.classlist_tv.clearSelection()
        self.classlist_tv.setCurrentIndex(QModelIndex())
        if getattr(self, '_v2', None) is not None:
            self._v2.refresh()
        # 保存后重算提醒候选点：当天临时作息改了，提醒时间必须跟着变。
        # 取消（Rejected）时数据没变，不重算，免得把刚算好的候选点/触发窗口弄丢。
        if _result == QDialog.Accepted:
            try:
                self.reminder_engine.reload()
            except Exception as e:              # noqa: BLE001
                log('reminder', f'课表/临时作息保存后重载失败: {e!r}')

    def openWn_Onduty(self, stu: QModelIndex|None = None):
        if getattr(self, 'cloud', None) and self.cloud.active:
            from ui.window.cloud_settings import open_cloud_action
            return open_cloud_action(self, 'onduty')
        """双击主页值日表 → 调整今日值日。

        只打开"当天"这一列，保存时也只替换当天记录。未来值日的整表
        编辑留在设置页「值日生生成 → 直接编辑未来值日」。
        v2 值日行只携带业务行号；空索引时仍然打开今日值日编辑器。
        """
        if self.reuse_dialog('wn_Onduty'):
            return
        self.onduty_tv.clearSelection()

        dlg = TodayOndutyEditor(
            self.data['model_onduty_today'],
            day=str_date,
            names=self.data['stu_model']['name'].tolist(),
            on_save=_save_today_onduty,
        )
        self.track_dialog('wn_Onduty', dlg)
        dlg.finished.connect(self._after_onduty_edit)
        dlg.show()
        dlg.raise_()

    def _after_onduty_edit(self, _result=0):
        self.data.onduty_chain.load()
        self.data.onduty_chain.process()
        self.data.onduty_chain.play(self)
        # 编辑完清掉选中框，避免看起来"卡在某一格"
        self.onduty_tv.clearSelection()
        self.onduty_tv.setCurrentIndex(QModelIndex())
        if getattr(self, '_v2', None) is not None:
            self._v2.refresh()

    def openWn_AddApp(self, urls=None):
        self.wn_AddApp = AddApp(self, urls=urls)
        if self.wn_AddApp.exec() == QDialog.Accepted:
            self.data.load(self.data.app_chain)
            wait_all(self.data)

    def apply_theme(self):
        """主题色改变后重新渲染样式（全局 QSS + 各控件的局部 QSS）。"""
        from ui.tokens import set_primary
        cfg = getattr(self, 'display_settings', None) or load_user_settings()
        set_primary(cfg.get('theme_color', '#9B0D14'))

        setQss(QSS_DIR + 'mainpage.qss', QApplication.instance())
        setQss(QSS_DIR + 'title.qss', self.title_l)
        setQss(QSS_DIR + 'tableview.qss', self.onduty_tv)
        setQss(QSS_DIR + 'tableview.qss', self.classlist_tv,
               extra='QTableView::item { padding: 6px 5px; }')
        setQss(QSS_DIR + 'applink.qss', self.applink_tv)
        setQss(QSS_DIR + 'sidebar.qss', self.sidebar_wg)
        # 上面的调用更新 v1；真正可见的 v2 也要立即换肤。
        if getattr(self, '_v2', None) is not None:
            self._v2.apply_theme()
        self.update()

    def refresh_logo(self):
        """设置里换过学校图标后，立即刷新当前可见的侧栏。"""
        self._logo_source = QPixmap(school_logo_path())
        self._fit_logo()
        if getattr(self, '_v2', None) is not None:
            self._v2.refresh_logo()

    def _fit_logo(self):
        """让学校图标铺满侧栏宽度（只调高度，绝不动宽度约束）。

        icon_l 是 RatioPixmapQLabel，会把 pixmap 缩放成标签自身尺寸；
        而标签宽度由布局决定 = 侧栏宽度。这里只把高度按原图比例设好，
        宽度交给布局，避免反过来把侧栏挤窄。
        """
        if self._logo_source.isNull():
            return
        layout = self.sidebar_wg.layout()
        margins = layout.contentsMargins() if layout is not None else None
        pad = (margins.left() + margins.right()) if margins is not None else 16
        width = max(self.sidebar_wg.minimumWidth(), self.sidebar_wg.width()) - pad
        width = max(80, width)
        height = int(width * self._logo_source.height() / max(1, self._logo_source.width()))
        height = max(40, min(height, 200))

        self.icon_l.setMinimumWidth(0)
        self.icon_l.setMaximumWidth(16777215)          # QWIDGETSIZE_MAX，等于不限制
        self.icon_l.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.icon_l.setFixedHeight(height)
        self.icon_l.setPixmap(self._logo_source)
        self.icon_l.updatePixmap()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_logo()

    def refresh_apps(self):
        """设置里改完应用链接后，刷新主界面的图标网格。"""
        try:
            self.data.load(self.data.app_chain)
            wait_all(self.data)
        except Exception as e:                  # noqa: BLE001
            print(f'[apps] 刷新失败: {e!r}')

    def openWn_Message(self, message_id=None):
        if getattr(self, 'cloud', None) and self.cloud.active:
            from ui.window.cloud_settings import open_cloud_action
            return open_cloud_action(self, 'messages', message_id)
        if getattr(self, '_v2', None) is not None:
            from ui.window.message_manager import MessageManager
            dlg = MessageManager(self, message_id)
            dlg.finished.connect(lambda _=0, d=dlg: d.deleteLater())
            dlg.exec()
        else:
            dlg = wn_Message(self)
            dlg.finished.connect(lambda _=0, d=dlg: d.deleteLater())
            dlg.exec()
        self.data.load(self.data.message_chain)
        wait_all(self.data)
        if getattr(self, '_v2', None) is not None:
            self._v2.refresh()

    def open_app(self, appIndex: QModelIndex):
        appname = appIndex.data()
        if not appname:
            return
        if appname == '...':
            self.applink_tv.clearSelection()
            self.openWn_AddApp()
            return

        self.applink_tv.clearSelection()
        apps = self.data['applications']._df
        matches = apps[apps['软件链接'] == appname]
        if matches.empty:
            QMessageBox.warning(self, '提示', f'未找到应用 "{appname}"')
            return

        app_path = matches['path'].to_list()[0]
        appthread = LoadApp(self, app_path)
        appthread.start()
        self.showMinimized()
