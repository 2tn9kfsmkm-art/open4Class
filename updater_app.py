"""独立的更新程序（``ClassManagerUpdater.exe``）——不依赖 Qt，只用标准库。

主程序确认更新后会启动本程序并立刻退出。本程序负责：

1. 等主程序进程（``--pid``）退出；超过 ``--wait`` 秒仍不退出时用
   ``taskkill /PID <pid> /F`` 强制结束，确保安装时文件不被占用。
   **不能加 ``/T``**：本程序就是主程序 ``Popen`` 出来的子进程，``/T`` 会
   结束整棵进程树（包括 updater 自己），更新流程会在「打开安装包」前
   静默中断；
2. 用 ``subprocess.Popen([installer])`` **正常打开**安装包——绝不传
   ``/SILENT``、``/CLOSEAPPLICATIONS`` 等静默参数，用户按安装向导操作；
3. 安装器自己的 ``[Run]`` 段会在装完后启动新版本。

打包要求：``build.ps1`` 用 Nuitka ``--onefile --windows-console-mode=disable``
把本文件编译成 ``ClassManagerUpdater.exe``，放进 ``build/main.dist``。
失败时只弹 Windows MessageBox / 写 ``update.log``，绝不把 Python traceback
甩给用户，也不弹黑框。
"""

import os
import subprocess
import sys
import time

APP_TITLE = '班级管理系统更新'

# 等主程序自己退出的时长；超过后强制结束
DEFAULT_WAIT_TIMEOUT_SECONDS = 15.0
# 强制结束后再等这么久，确认进程真的没了
FORCE_KILL_GRACE_SECONDS = 5.0
# 轮询间隔：0.2 秒既不会太吵，也能在进程退出后迅速启动安装器
POLL_INTERVAL_SECONDS = 0.2

# 更新日志的 stage 前缀：行形如 ``... [updater] 等待主程序退出 ...``
LOG_STAGE = 'updater'

_ARG_NAMES = ('--installer', '--pid', '--expected')


class UpdaterAppError(Exception):
    """更新程序自身的可预期失败（参数、路径、打开安装包）。"""


# ---------------------------------------------------------------- 日志 / 提示
def log(message):
    """写一条 ``[updater]`` 更新日志（与主程序同一个 update.log）。

    日志失败必须静默：不能让诊断信息影响更新流程。
    """
    text = str(message or '')
    try:
        from services import updater as updater_service
        updater_service.log_update(LOG_STAGE, text)
    except Exception:                       # noqa: BLE001 - 日志绝不能影响更新
        pass


def show_error(message, title=APP_TITLE):
    """Windows 错误 MessageBox；其它平台/失败时只返回 False，绝不抛异常。"""
    try:
        if os.name != 'nt':
            return False
        import ctypes
        user32 = ctypes.windll.user32
        user32.MessageBoxW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        user32.MessageBoxW.restype = ctypes.c_int
        # MB_ICONERROR = 0x10
        user32.MessageBoxW(None, str(message or ''), str(title or APP_TITLE), 0x10)
        return True
    except Exception:                       # noqa: BLE001
        return False


# ---------------------------------------------------------------- 参数
def parse_args(argv=None):
    """解析 ``--installer`` / ``--pid`` / ``--expected``，返回字典。

    同时接受 ``--name value`` 和 ``--name=value`` 两种写法；未知参数忽略。

    Returns:
        ``{'installer': str, 'pid': int, 'expected': str}``。

    Raises:
        ValueError: ``--pid`` 不是正整数，或某个参数缺少值。
    """
    tokens = list(argv or [])
    args = {'installer': '', 'pid': 0, 'expected': ''}
    index = 0
    while index < len(tokens):
        token = str(tokens[index])
        name, sep, inline_value = token.partition('=')
        if name in _ARG_NAMES:
            if sep:
                value = inline_value
                index += 1
            else:
                if index + 1 >= len(tokens):
                    raise ValueError(f'参数 {name} 缺少值')
                value = str(tokens[index + 1])
                index += 2
        else:
            index += 1
            continue
        if name == '--installer':
            args['installer'] = value.strip()
        elif name == '--expected':
            args['expected'] = value.strip()
        else:
            try:
                pid = int(str(value).strip())
            except (TypeError, ValueError):
                raise ValueError(f'参数 --pid 不是整数：{value!r}') from None
            if pid < 0:
                raise ValueError(f'参数 --pid 不能是负数：{pid}')
            args['pid'] = pid
    return args


# ---------------------------------------------------------------- 进程等待 / 强杀
def _windows_process_alive(pid):
    """Windows：OpenProcess + GetExitCodeProcess 判断进程是否仍在运行。"""
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:                     # pragma: no cover - 非 Windows
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # 打不开（进程不存在 / 已退出）都按「不存活」处理
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:                       # noqa: BLE001 - 查询失败按不存活
        return False


def _posix_process_alive(pid):
    """POSIX：``os.kill(pid, 0)`` 探活（信号 0 不真发信号）。"""
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                         # 进程存在，只是没权限
    except (OSError, ValueError):
        return False
    return True


def process_alive(pid):
    """指定 PID 是否仍在运行；PID 无效/查询失败都按「不存活」处理。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == 'nt':
        return _windows_process_alive(pid)
    return _posix_process_alive(pid)


def wait_for_process_exit(pid, timeout=DEFAULT_WAIT_TIMEOUT_SECONDS, *,
                          interval=POLL_INTERVAL_SECONDS,
                          clock=None, sleep=None):
    """轮询等待进程退出。

    Args:
        pid: 目标进程 PID；``<=0`` 时视为没有需要等待的进程，直接返回 True。
        timeout: 最长等待秒数。
        interval: 轮询间隔秒数。
        clock: 计时函数（默认 ``time.monotonic``，测试可注入）。
        sleep: 休眠函数（默认 ``time.sleep``，测试可注入）。
    Returns:
        True 表示进程已退出（或本来就不存在），False 表示超时仍未退出。
    """
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    try:
        pid = int(pid)
        timeout = max(0.0, float(timeout))
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return True
    interval = max(0.01, float(interval or POLL_INTERVAL_SECONDS))
    deadline = clock() + timeout
    while True:
        if not process_alive(pid):
            return True
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        sleep(min(interval, remaining))


def _no_window_flags():
    """子进程不弹控制台窗口（``CREATE_NO_WINDOW``）。"""
    return getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def terminate_process(pid):
    """``taskkill /PID <pid> /F`` 强制结束主程序。

    **不要加 ``/T``**：updater 自己就是主程序 ``Popen`` 出来的子进程，
    ``/T`` 会结束整棵进程树，把 updater 一并杀掉，后面的「打开安装包」
    永远不会执行（实测 update.log 在 taskkill 那行直接中断）。主程序的
    子进程由主程序退出时自行处理，这里只精确结束目标 pid。

    Returns:
        True 表示 taskkill 报告成功；False 表示失败（进程可能已经退出）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    command = ['taskkill', '/PID', str(pid), '/F']
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=_no_window_flags(), check=False)
    except (OSError, ValueError) as e:
        log(f'强制结束主程序失败（无法执行 taskkill）：{type(e).__name__}: {e}')
        return False
    return getattr(result, 'returncode', 1) == 0


# ---------------------------------------------------------------- 打开安装包
def open_installer(installer_path):
    """正常打开安装包（GUI 向导），**不加任何静默参数**。

    Args:
        installer_path: 安装包路径（通常是 ``%TEMP%\\ClassManager-update`` 下）。
    Returns:
        实际打开的绝对路径。
    Raises:
        UpdaterAppError: 路径为空或安装包不存在。
        OSError: 系统拒绝启动安装包。
    """
    path = os.path.abspath(str(installer_path or '').strip())
    if not str(installer_path or '').strip():
        raise UpdaterAppError('没有提供安装包路径')
    if not os.path.isfile(path):
        raise UpdaterAppError(f'安装包不存在：{path}')
    subprocess.Popen([path])
    return path


# ---------------------------------------------------------------- 主流程
def run(argv=None):
    """执行一次更新：等主程序退出 → 正常打开安装包。返回进程退出码。"""
    tokens = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parse_args(tokens)
    except ValueError as e:
        log(f'参数错误：{e}')
        show_error('更新程序参数不完整，无法打开安装包。\n'
                   '请到发布页手动下载最新版本。')
        return 2

    installer = args['installer']
    pid = args['pid']
    expected = args['expected']
    log(f'启动：installer={installer or "（空）"} '
        f'pid={pid} expected={expected or "未知"}')
    if not installer:
        log('缺少 --installer 参数')
        show_error('更新程序缺少安装包路径。\n请到发布页手动下载最新版本。')
        return 2
    if not os.path.isfile(installer):
        log(f'安装包不存在：{installer}')
        show_error('更新安装包不存在或已被删除。\n请到发布页手动下载最新版本。')
        return 3

    if pid > 0:
        log(f'等待主程序退出（pid={pid}，最多 {int(DEFAULT_WAIT_TIMEOUT_SECONDS)} 秒）')
        if wait_for_process_exit(pid, DEFAULT_WAIT_TIMEOUT_SECONDS):
            log(f'主程序已退出：pid={pid}')
        else:
            log(f'主程序 {int(DEFAULT_WAIT_TIMEOUT_SECONDS)} 秒内未退出，'
                f'强制结束：pid={pid}')
            terminate_process(pid)
            if wait_for_process_exit(pid, FORCE_KILL_GRACE_SECONDS):
                log(f'主程序已被强制结束：pid={pid}')
            else:
                log(f'强制结束后主程序仍在运行：pid={pid}')
                show_error('无法关闭正在运行的班级管理系统，更新已取消。\n'
                           '请手动退出程序后，重新打开已下载的安装包。')
                return 4

    try:
        launched = open_installer(installer)
    except (UpdaterAppError, OSError) as e:
        log(f'打开安装包失败：{type(e).__name__}: {e}')
        show_error(f'无法打开更新安装包：\n{e}\n请到发布页手动下载最新版本。')
        return 5
    log(f'已正常打开安装包（非静默）：{launched} '
        f'expected={expected or "未知"}')
    return 0


def main(argv=None):
    """程序入口：兜住所有异常，只弹 MessageBox / 写日志，不暴露 traceback。"""
    try:
        return int(run(argv))
    except SystemExit:
        raise
    except BaseException as e:              # noqa: BLE001 - 兜底，绝不给用户看 traceback
        try:
            log(f'更新程序异常退出：{type(e).__name__}: {e}')
        except Exception:                   # noqa: BLE001
            pass
        try:
            show_error('更新程序运行出错，更新已取消。\n'
                       '请到发布页手动下载最新版本。')
        except Exception:                   # noqa: BLE001
            pass
        return 1


if __name__ == '__main__':
    sys.exit(main())
