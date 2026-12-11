"""在线更新：查 GitHub Release、下载安装包、校验哈希、拉起独立更新程序。

分工：
- ``core/release.py``：纯函数（版本比较、挑资产、哈希比对）
- 本模块：网络、文件、进程——所有失败都转成 ``UpdaterError``，上层只处理文案
- ``updater_app.py``：独立的 ``ClassManagerUpdater.exe``，等主程序退出后正常打开安装包

设计约束（与项目其它部分一致）：
- 不引入新依赖，用标准库 urllib；TLS 默认校验（不关证书）
- 自动检查对打包版一律放行；是否允许自动安装由安装版判定决定
- 下载先走 GitHub 镜像（gh-proxy / ghfast / ghproxy），官方地址兜底；
  每个候选都必须校验 SHA-256（发布方给了哈希时）
- 安装不再静默：独立更新程序等主程序退出后**正常打开**安装包
- 每个更新阶段写 ``%APPDATA%\\ClassManager\\data\\update.log``（写失败静默）
"""

import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from core.release import (
    DEV_VERSION,
    LATEST_API,
    REPO,
    digest_matches,
    human_size,
    normalize_tag,
    pick_setup_asset,
    release_info,
)

try:                                    # 只有 Windows 有 winreg；其它平台单测也要能 import
    import winreg
except ImportError:                     # pragma: no cover - 非 Windows 环境
    winreg = None

USER_AGENT = (
    'ClassManager-Updater/1.0 '
    '(+https://github.com/2tn9kfsmkm-art/open4Class)'
)
CHECK_INTERVAL_HOURS = 24
UPDATE_DIR_NAME = 'ClassManager-update'

# GitHub 下载镜像：拼法是「镜像前缀 + 官方地址」，按顺序尝试，官方地址放最后兜底。
# 三个镜像都失败才判定为下载失败；不要并发下载多个。
GITHUB_ASSET_MIRRORS = (
    'https://gh-proxy.com/',
    'https://ghfast.top/',
    'https://ghproxy.net/',
)

# 独立更新程序（由 build.ps1 编译 updater_app.py 得到，随主程序一起分发）
UPDATER_EXE_NAME = 'ClassManagerUpdater.exe'

# 本次进程的更新日志 run id：日志里每一行都带，便于把一次启动的事件串起来
RUN_ID = uuid.uuid4().hex[:8]
# 启动环境头（[boot]）每个进程只写一次
_SESSION_STARTED = False

# 安装标记：由 installer.iss 在安装时写入 {app}\install-info.ini，便携包没有
INSTALL_MARKER_NAME = 'install-info.ini'
INSTALL_MARKER_SECTION = 'ClassManager'
APP_ID = '8F3A62C1-4B7E-4A55-9C2D-1A6B7E9F0C31'

# 安装注册表：installer.iss 写 HKCU\Software\ClassManager\InstallPath
REGISTRY_SUBKEY = r'Software\ClassManager'
REGISTRY_INSTALL_PATH = 'InstallPath'
REGISTRY_HIVE = 'HKCU'

# 源码运行时解释器名：这些不算打包版，自动检查更新不启动
SOURCE_EXE_NAMES = frozenset({'python', 'python.exe', 'pythonw', 'pythonw.exe'})

UPDATE_LOG_MAX_BYTES = 256 * 1024

# 安装批处理留下的现场文件（下一次启动时由 consume_install_result 消费）
PENDING_UPDATE_NAME = 'pending-update.json'
INSTALL_RESULT_NAME = 'install-result.txt'
_INSTALLER_VERSION_RE = re.compile(
    r'ClassManager-Setup-(?P<version>v?\d[\w.\-]*)\.exe$', re.I)


class UpdaterError(Exception):
    """更新流程中的可预期失败（网络、磁盘、安装器）。"""


# ---------------------------------------------------------------- 版本 / 环境
def _search_roots():
    """找 ``version.txt`` 的位置：打包后 exe 同目录，源码运行时仓库根目录。"""
    roots = [os.path.dirname(os.path.abspath(sys.executable))]
    roots.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return roots


def current_version():
    """当前程序版本：环境变量 > version.txt > ``0.0.0-dev``。"""
    from_env = os.environ.get('CLASSMANAGER_VERSION', '').strip()
    if from_env:
        return from_env
    for root in _search_roots():
        path = os.path.join(root, 'version.txt')
        try:
            with open(path, 'r', encoding='utf-8') as f:
                text = f.read().strip()
        except OSError:
            continue
        if text:
            return text
    return DEV_VERSION


def install_dir():
    """安装目录（exe 所在目录）。"""
    return os.path.dirname(os.path.abspath(sys.executable))


def installed_root():
    """``%LOCALAPPDATA%\\ClassManager``（Inno 安装器的目标目录）。"""
    base = os.environ.get('LOCALAPPDATA') or ''
    return os.path.join(base, 'ClassManager') if base else ''


# ---------------------------------------------------------------- 路径规范化
def canonical_path(path):
    """把路径规范成可比较的形式：先 ``Path.resolve``，失败退回 ``normcase``。

    安装目录可能在环境变量里带 ``..``、短路径（``PROGRA~1``）、大小写差异，
    直接字符串比较会把同一个目录判成两个。
    """
    text = str(path or '').strip()
    if not text:
        return ''
    try:
        return os.path.normcase(str(Path(text).expanduser().resolve()))
    except (OSError, RuntimeError, ValueError):
        try:
            return os.path.normcase(os.path.abspath(text))
        except (OSError, ValueError):
            return os.path.normcase(text)


def same_path(left, right):
    """两个路径是否指向同一位置：优先 ``samefile``，再比规范化字符串。"""
    left_text = str(left or '').strip()
    right_text = str(right or '').strip()
    if not left_text or not right_text:
        return False
    try:
        if os.path.samefile(left_text, right_text):
            return True
    except (OSError, ValueError):
        pass
    return canonical_path(left_text) == canonical_path(right_text)


# ---------------------------------------------------------------- 安装标记 / 注册表
def install_marker_path(exe_dir=None):
    """安装标记文件路径：``<exe 所在目录>\\install-info.ini``。"""
    base = exe_dir or install_dir()
    return os.path.join(base, INSTALL_MARKER_NAME)


def _decode_text_bytes(raw):
    """安装器/批处理写的文本可能是 UTF-8 BOM，也可能是系统 ANSI（中文路径）。"""
    for encoding in ('utf-8-sig', 'utf-8', 'mbcs', 'gbk'):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode('latin-1', errors='replace')


def _parse_marker_text(text):
    """手写 INI 解析：只要 ``[ClassManager]`` 段里的 key=value。

    不引 configparser：安装器可能写进 ``%``、反斜杠路径，避免插值规则干扰；
    也能容忍文件末尾的 BOM / CRLF / 注释。
    """
    entries = {}
    section = ''
    for raw_line in str(text or '').splitlines():
        line = raw_line.strip().lstrip('\ufeff')
        if not line or line.startswith((';', '#')):
            continue
        if line.startswith('[') and line.endswith(']'):
            section = line[1:-1].strip()
            continue
        if section.lower() != INSTALL_MARKER_SECTION.lower():
            continue
        key, sep, value = line.partition('=')
        if sep:
            entries[key.strip().lower()] = value.strip()
    return entries


def read_install_marker(path=None):
    """读安装标记；不存在或格式不对时返回 ``{}``。"""
    path = path or install_marker_path()
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError:
        return {}
    return _parse_marker_text(_decode_text_bytes(raw))


def registry_install_path():
    """读 ``HKCU\\Software\\ClassManager\\InstallPath``；读不到返回 ``''``。

    单独包成函数，测试里 monkeypatch 它即可，不会碰真实注册表。
    """
    if winreg is None:
        return ''
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_SUBKEY) as key:
            value, _ = winreg.QueryValueEx(key, REGISTRY_INSTALL_PATH)
    except OSError:
        return ''
    return str(value or '').strip()


def known_install_roots():
    """已知安装目录（Inno 安装器的默认目标）：``%LOCALAPPDATA%\\ClassManager``。"""
    root = installed_root()
    return [root] if root else []


def installation_status():
    """诊断用：当前进程被判定成安装版还是便携版，以及判据。

    Returns:
        dict，至少包含 ``installed``、``method``（marker/registry/path/portable）、
        ``reason``、``exe_dir``、``expected_root``、``marker_path``、``registry_path``；
        另有 ``marker_root``、``registry_value``、``checks``（逐项诊断文本）。
    """
    status = {
        'installed': False,
        'method': 'portable',
        'reason': '',
        'exe_dir': '',
        'expected_root': installed_root(),
        'marker_path': '',
        'registry_path': f'{REGISTRY_HIVE}\\{REGISTRY_SUBKEY}',
        'marker_root': '',
        'registry_value': '',
        'checks': [],
    }
    checks = status['checks']

    try:
        exe_dir = install_dir()
    except Exception as e:                  # noqa: BLE001
        status['reason'] = f'无法确定程序目录：{e!r}'
        checks.append(status['reason'])
        return status
    status['exe_dir'] = exe_dir
    status['marker_path'] = install_marker_path(exe_dir)

    # 1) 安装标记：installer.iss 安装时写入，便携包没有
    try:
        marker = read_install_marker(status['marker_path'])
    except Exception as e:                  # noqa: BLE001
        marker = {}
        checks.append(f'install-info.ini 读取异常：{e!r}')
    marker_root = str((marker or {}).get('root') or '')
    status['marker_root'] = marker_root
    if marker:
        marker_flag = str(marker.get('marker') or '').strip().lower()
        marker_app_id = str(marker.get('app_id') or '').strip()
        if marker_flag not in ('1', 'true', 'yes', 'on'):
            checks.append('install-info.ini 存在但 marker 不是 1')
        elif marker_app_id and marker_app_id.upper() != APP_ID:
            checks.append(f'install-info.ini 的 app_id 不匹配：{marker_app_id}')
        elif marker_root and same_path(marker_root, exe_dir):
            status.update(
                installed=True,
                method='marker',
                reason=f'安装标记匹配：{marker_root}')
            checks.append(status['reason'])
            return status
        elif marker_root:
            checks.append(f'安装标记的 root 与程序目录不一致：{marker_root}')
        else:
            checks.append('install-info.ini 缺少 root')
    else:
        checks.append('没有 install-info.ini 安装标记')

    # 2) 注册表：installer.iss 写 HKCU\Software\ClassManager\InstallPath
    try:
        registry_value = registry_install_path()
    except Exception as e:                  # noqa: BLE001
        registry_value = ''
        checks.append(f'注册表读取异常：{e!r}')
    status['registry_value'] = registry_value
    if registry_value and same_path(registry_value, exe_dir):
        status.update(
            installed=True,
            method='registry',
            reason=f'注册表安装路径匹配：{registry_value}')
        checks.append(status['reason'])
        return status
    if registry_value:
        checks.append(f'注册表安装路径与程序目录不一致：{registry_value}')
    else:
        checks.append('注册表没有 InstallPath')

    # 3) 已知安装目录兜底：%LOCALAPPDATA%\ClassManager
    for root in known_install_roots():
        if same_path(root, exe_dir):
            status.update(
                installed=True,
                method='path',
                reason=f'程序目录与已知安装目录一致：{root}')
            checks.append(status['reason'])
            return status
    expected = status['expected_root']
    if expected:
        checks.append(f'程序目录与已知安装目录不一致：{exe_dir} != {expected}')
    else:
        checks.append('没有可用的 LOCALAPPDATA，无法按目录判断')

    status['reason'] = '未发现安装标记，注册表与已知安装目录也都不匹配（按便携版处理）'
    return status


def is_installed_build():
    """是不是「装到用户目录里的正式版」——只有这种才允许自动安装更新。

    判定按可信度排序，不再单看路径字符串或 exe 文件名：

    1. ``<exe 目录>\\install-info.ini`` 里的 ``root`` 与当前 exe 目录一致；
    2. ``HKCU\\Software\\ClassManager\\InstallPath`` 与当前 exe 目录一致；
    3. 当前 exe 目录就是已知安装目录 ``%LOCALAPPDATA%\\ClassManager``。

    源码运行（python main.py）和拷来拷去的便携版三条都不满足。
    """
    try:
        return bool(installation_status().get('installed'))
    except Exception:                       # noqa: BLE001
        return False


def is_packaged_build():
    """当前进程是不是打包后的可执行文件（而不是 python 解释器在跑源码）。"""
    try:
        if getattr(sys, 'frozen', False):
            return True
        executable = str(getattr(sys, 'executable', '') or '')
        name = os.path.basename(executable).strip().lower()
        if not name:
            return False
        return name not in SOURCE_EXE_NAMES
    except Exception:                       # noqa: BLE001
        return False


def auto_check_allowed():
    """是否允许在启动时发起自动更新检查。

    门槛刻意**不用** ``is_installed_build()``：旧安装器没写标记/注册表时它会
    把安装版误判成便携版，若拿它当门槛，这些用户就永远收不到更新提示。
    这里只排除源码运行（python.exe / pythonw.exe）；是否允许自动安装仍由
    ``is_installed_build()`` 决定，误判的便携版最多是多看一次更新提示。
    """
    return is_packaged_build()


def auto_check_skip_reason():
    """``auto_check_allowed()`` 为假时的原因文案（写日志用）。"""
    if is_packaged_build():
        return ''
    executable = os.path.basename(str(getattr(sys, 'executable', '') or ''))
    return f'当前是源码运行（{executable or "未知解释器"}），不做自动更新检查'


def installed_exe():
    """安装器装出来的主程序：``%LOCALAPPDATA%\\ClassManager\\ClassManager.exe``。

    便携版触发自动安装后要重启的是这个路径，而不是当前的便携副本
    （``sys.executable`` 可能指向临时目录或被拷到别处的旧 exe）。
    """
    root = installed_root()
    return os.path.join(root, 'ClassManager.exe') if root else ''


def restart_exe_after_update():
    """更新装完后应该重新启动哪个 exe。

    - 已安装版（``is_installed_build()`` 为 True）：重启**当前** exe。
      安装目录不一定是默认的 ``%LOCALAPPDATA%\\ClassManager``（安装时用户
      可以自选目录），写死默认路径会去启动一个不存在的文件。
    - 便携版（或没标记/注册表、被判定成便携版的旧安装版）：自动安装会把
      程序装进安装器目标目录，应重启那里新装的 ``ClassManager.exe``，
      而不是旧的便携副本。
    - 两者都拿不到时退回当前 exe。
    """
    try:
        if is_installed_build():
            return os.path.abspath(sys.executable)
    except Exception:                       # noqa: BLE001
        pass
    return installed_exe() or os.path.abspath(sys.executable)


# ---------------------------------------------------------------- 更新日志
def update_log_path():
    """更新日志：``%APPDATA%\\ClassManager\\data\\update.log``。"""
    base = os.environ.get('APPDATA') or os.path.join(
        os.path.expanduser('~'), 'AppData', 'Roaming')
    return os.path.join(base, 'ClassManager', 'data', 'update.log')


def now_precise():
    """毫秒精度时间戳串（日志与 pending-update.json 共用）。"""
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]


def log_update(stage, message=''):
    """写一条更新阶段日志。任何失败都静默——日志绝不能影响更新本身。

    行格式：``2026-12-10 22:31:05.123 [run=abcd1234] [stage] message``。
    """
    try:
        path = update_log_path()
        if not path:
            return
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > UPDATE_LOG_MAX_BYTES:
            os.remove(path)
        line = f'{now_precise()} [run={RUN_ID}] [{stage}] {message}\n'
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line)
    except Exception:                       # noqa: BLE001
        pass


def _log_exception(stage, message=''):
    """把当前异常的堆栈写进更新日志（只在 except 块里调用）。"""
    log_update(stage, f'{message}\n{traceback.format_exc()}')


def safe_url(url):
    """日志/诊断用的安全 URL：只留 ``scheme://host/path``。

    去掉 query、fragment 和 userinfo，避免把 token / 签名写进日志。
    """
    text = str(url or '').strip()
    if not text:
        return ''
    try:
        parts = urlsplit(text)
    except ValueError:
        return ''
    if not parts.scheme or not parts.netloc:
        # 不是标准 URL：至少砍掉可能带凭据的 query/fragment
        return text.split('?', 1)[0].split('#', 1)[0]
    host = parts.hostname or ''
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        host = f'{host}:{port}'
    return urlunsplit((parts.scheme, host, parts.path, '', ''))


def _response_url(response, fallback=''):
    """取响应的最终 URL（跟随重定向后）；取不到时用请求 URL。"""
    try:
        return str(response.geturl() or fallback)
    except Exception:                       # noqa: BLE001
        return str(fallback or '')


def _elapsed_ms(started):
    """从 ``time.perf_counter()`` 起点到现在的毫秒数。"""
    try:
        return max(0, int((time.perf_counter() - started) * 1000))
    except (TypeError, ValueError):
        return 0


def _error_details(exc):
    """异常的可诊断字段：类型 / HTTP code / errno / Windows winerror。"""
    bits = [f'type={type(exc).__name__}']
    code = getattr(exc, 'code', None)
    if isinstance(code, int):
        bits.append(f'http={code}')
    errno = getattr(exc, 'errno', None)
    if errno is not None:
        bits.append(f'errno={errno}')
    winerror = getattr(exc, 'winerror', None)
    if winerror is not None:
        bits.append(f'winerror={winerror}')
    return ' '.join(bits)


def _disk_free(directory):
    """目录所在磁盘剩余字节数；取不到返回 None。"""
    try:
        return shutil.disk_usage(directory).free
    except (OSError, ValueError):
        return None


def _average_speed(received, elapsed_ms):
    """平均下载速度文案（如 ``1.2 MB/s``）。"""
    if received <= 0 or elapsed_ms <= 0:
        return '未知'
    return human_size(int(received * 1000 / elapsed_ms)) + '/s'


def log_session_start():
    """每次进程只写一次 [boot] 启动环境头，返回是否真的写了。

    只记录排障需要的环境事实；不记用户名、主机名等隐私。
    """
    global _SESSION_STARTED
    if _SESSION_STARTED:
        return False
    _SESSION_STARTED = True
    try:
        try:
            status = installation_status()
        except Exception:                   # noqa: BLE001
            status = {}
        log_update('boot', ' '.join([
            f'version={current_version()}',
            f'exe={sys.executable}',
            f'installed={status.get("installed")}',
            f'method={status.get("method")}',
            f'reason={status.get("reason")}',
            f'platform={platform.platform()}',
            f'arch={platform.machine() or "unknown"}/'
            f'{struct.calcsize("P") * 8}bit',
            f'python={platform.python_version()}',
            f'pid={os.getpid()}',
            f'appdata={os.environ.get("APPDATA", "")}',
            f'localappdata={os.environ.get("LOCALAPPDATA", "")}',
            f'temp={tempfile.gettempdir()}',
            f'now={now_precise()}',
        ]))
    except Exception:                       # noqa: BLE001
        pass
    return True


def log_installation_status():
    """把当前安装版判定结果写进更新日志，并返回 status（供调用方复用）。"""
    status = installation_status()
    log_update(
        'detect',
        '安装版判定：installed={installed} method={method} reason={reason} '
        'exe_dir={exe_dir} expected_root={expected_root} '
        'marker={marker_path} registry={registry_path}'.format(**status))
    return status


def update_dir():
    """下载缓存目录：``%TEMP%\\ClassManager-update``。"""
    return os.path.join(tempfile.gettempdir(), UPDATE_DIR_NAME)


# ---------------------------------------------------------------- 网络
def _open(url, timeout):
    request = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/vnd.github+json',
    })
    return urllib.request.urlopen(request, timeout=timeout)


def fetch_latest_release(repo=REPO, timeout=8.0):
    """拉取 GitHub 最新 Release（不含 pre-release，API 的 latest 语义）。

    Raises:
        UpdaterError: 网络失败、超时、404（还没有 Release）、JSON 异常。
    """
    url = LATEST_API.format(repo=repo)
    safe = safe_url(url)
    started = time.perf_counter()
    status_code = None
    final_url = safe
    log_update('check', f'开始检查更新：{safe}（当前版本 {current_version()}）')
    try:
        with _open(url, timeout) as response:
            status_code = getattr(response, 'status', None)
            final_url = safe_url(_response_url(response, url))
            raw = response.read()
    except urllib.error.HTTPError as e:
        elapsed = _elapsed_ms(started)
        log_update(
            'fetch-failed',
            f'HTTP {e.code} {safe_url(_response_url(e, url))} '
            f'elapsed={elapsed}ms err={_error_details(e)}')
        if e.code == 404:
            raise UpdaterError('这个仓库还没有发布过版本') from e
        raise UpdaterError(f'获取版本信息失败（HTTP {e.code}）') from e
    except urllib.error.URLError as e:
        _log_exception(
            'fetch-failed',
            f'网络不可用：{e.reason} elapsed={_elapsed_ms(started)}ms '
            f'err={_error_details(e)}')
        raise UpdaterError(f'网络不可用：{e.reason}') from e
    except TimeoutError as e:
        _log_exception(
            'fetch-failed',
            f'连接 GitHub 超时 elapsed={_elapsed_ms(started)}ms '
            f'err={_error_details(e)}')
        raise UpdaterError('连接 GitHub 超时') from e
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as e:
        _log_exception(
            'fetch-failed',
            f'版本信息格式不对 HTTP {status_code} {final_url} '
            f'elapsed={_elapsed_ms(started)}ms')
        raise UpdaterError('版本信息格式不对') from e
    info = release_info(data)
    log_update(
        'fetch',
        f'HTTP {status_code} {final_url} elapsed={_elapsed_ms(started)}ms '
        f'version={info.get("version") or "（未知）"}')
    return info


def download_asset(url, dest, *, progress=None, cancelled=None,
                   timeout=30.0, chunk=64 * 1024):
    """下载到 ``dest``；先写 ``.part``，完成后再改名，避免半截文件被当成品。

    Args:
        url: 资产下载地址。
        dest: 目标文件路径。
        progress: ``callable(received, total)``，total 未知时为 0。
        cancelled: ``callable() -> bool``，返回 True 时中止。
    Raises:
        UpdaterError: 网络、磁盘或取消。
    """
    parent = os.path.dirname(os.path.abspath(dest))
    os.makedirs(parent, exist_ok=True)
    part = dest + '.part'
    received = 0
    started = time.perf_counter()
    status_code = None
    final_url = safe_url(url)
    disk_free = _disk_free(parent)
    log_update(
        'download',
        f'开始下载：{final_url} → {dest} disk_free={disk_free if disk_free is not None else "未知"}')
    try:
        with _open(url, timeout) as response, open(part, 'wb') as f:
            status_code = getattr(response, 'status', None)
            final_url = safe_url(_response_url(response, url))
            total = int(response.headers.get('Content-Length') or 0)
            log_update(
                'download',
                f'HTTP {status_code} {final_url} content_length={total} '
                f'disk_free={_disk_free(parent)}')
            while True:
                if cancelled and cancelled():
                    raise UpdaterError('已取消下载')
                block = response.read(chunk)
                if not block:
                    break
                f.write(block)
                received += len(block)
                if progress:
                    progress(received, total)
        os.replace(part, dest)
    except UpdaterError:
        _silent_remove(part)
        log_update(
            'download-failed',
            f'下载已取消 bytes={received} elapsed={_elapsed_ms(started)}ms')
        raise
    except urllib.error.HTTPError as e:
        _silent_remove(part)
        _log_exception(
            'download-failed',
            f'HTTP {e.code} elapsed={_elapsed_ms(started)}ms bytes={received} '
            f'err={_error_details(e)}')
        raise UpdaterError(f'下载失败（HTTP {e.code}）') from e
    except urllib.error.URLError as e:
        _silent_remove(part)
        _log_exception(
            'download-failed',
            f'下载失败：{e.reason} elapsed={_elapsed_ms(started)}ms '
            f'bytes={received} err={_error_details(e)}')
        raise UpdaterError(f'下载失败：{e.reason}') from e
    except OSError as e:
        _silent_remove(part)
        _log_exception(
            'download-failed',
            f'写入下载文件失败：{e} elapsed={_elapsed_ms(started)}ms '
            f'bytes={received} err={_error_details(e)}')
        raise UpdaterError(f'写入下载文件失败：{e}') from e
    elapsed = _elapsed_ms(started)
    log_update(
        'download',
        f'下载完成：{dest} bytes={received} elapsed={elapsed}ms '
        f'speed={_average_speed(received, elapsed)} '
        f'disk_free={_disk_free(parent)}')
    return dest


def sha256_file(path, chunk=256 * 1024):
    """计算文件 SHA-256（小写十六进制）。"""
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def asset_download_urls(official_url):
    """安装包的候选下载地址：三个 GitHub 镜像优先，官方地址最后兜底。

    Args:
        official_url: GitHub Release 资产的官方下载地址
            （``https://github.com/<owner>/<repo>/releases/download/...``）。
    Returns:
        去重后的 URL 列表；``official_url`` 为空时返回 ``[]``。
    """
    text = str(official_url or '').strip()
    if not text:
        return []
    urls = []
    for prefix in GITHUB_ASSET_MIRRORS:
        candidate = prefix + text
        if candidate not in urls:
            urls.append(candidate)
    if text not in urls:
        urls.append(text)
    return urls


def prepare_installer(release, *, progress=None, cancelled=None, repo=REPO):
    """按镜像顺序下载安装包并逐个校验，返回 ``(路径, 资产信息, 校验结果)``。

    逐个尝试 ``asset_download_urls()`` 返回的地址：某个地址网络失败或
    校验不通过时记录**脱敏后**的地址并换下一个，全部失败才抛错；不会并发下载。
    只有哈希校验通过（发布方提供了哈希时）的候选才会被采用。

    校验结果为 True（匹配）、None（发布方未提供哈希，调用方需让用户确认）。

    Raises:
        UpdaterError: 没有安装包资产、所有地址都下载失败、下载被取消、
            哈希不匹配（所有候选都校验失败）。
    """
    asset = pick_setup_asset(release.get('assets'))
    if not asset or not asset.get('url'):
        log_update('installer', '这个版本没有可下载的安装包')
        raise UpdaterError('这个版本没有可下载的安装包')
    target = os.path.join(update_dir(), asset['name'])
    urls = asset_download_urls(asset['url'])
    if not urls:
        log_update('installer', '安装包下载地址为空')
        raise UpdaterError('这个版本没有可下载的安装包')
    log_update(
        'installer',
        f'准备安装包：{asset.get("name")}（{asset.get("size") or 0} 字节），'
        f'候选下载地址 {len(urls)} 个')

    failures = []                     # [(脱敏地址, 失败原因)]
    for index, url in enumerate(urls, 1):
        safe = safe_url(url)
        log_update('installer',
                   f'尝试下载地址 {index}/{len(urls)}：{safe}')
        try:
            download_asset(url, target, progress=progress,
                           cancelled=cancelled)
        except UpdaterError as e:
            if cancelled and cancelled():
                log_update('installer', f'下载被取消，停止尝试剩余地址：{safe}')
                raise
            log_update(
                'installer',
                f'下载地址不可用，换下一个：{safe}（{e}）')
            failures.append((safe, '下载失败'))
            continue
        actual = sha256_file(target)
        verdict = digest_matches(asset.get('digest'), actual)
        label = {True: '通过', False: '不匹配', None: '发布方未提供哈希，跳过'}[verdict]
        log_update(
            'hash',
            f'SHA-256 校验：{label}（来源 {safe}，'
            f'期望 {asset.get("digest") or "无"}，实际 {actual or "无"}）')
        if verdict is False:
            _silent_remove(target)
            log_update(
                'hash',
                f'哈希不匹配，已删除下载文件并换下一个地址：{safe}')
            failures.append((safe, '哈希不匹配'))
            continue
        log_update('installer', f'使用下载地址：{safe}')
        return target, asset, verdict

    log_update(
        'installer',
        '全部下载地址都失败（{count} 个）：{detail}'.format(
            count=len(failures),
            detail='；'.join(f'{safe}（{reason}）'
                            for safe, reason in failures)))
    if failures and all(reason == '哈希不匹配' for _safe, reason in failures):
        raise UpdaterError('安装包校验失败（哈希不匹配），已删除，请到发布页手动下载')
    raise UpdaterError('下载安装包失败（所有下载地址都不可用），请到发布页手动下载')


def _silent_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------- 安装
def _bat_quote(text):
    return '"' + str(text).replace('"', '') + '"'


def expected_version_from_installer(installer_path):
    """从安装包文件名 ``ClassManager-Setup-X.Y.Z.exe`` 解析期望版本。

    解析失败返回 ``''``（例如用户把安装包重命名了），此时只能按退出码判断。
    """
    name = os.path.basename(str(installer_path or ''))
    match = _INSTALLER_VERSION_RE.search(name)
    if not match:
        return ''
    return normalize_tag(match.group('version'))


def install_result_paths():
    """批处理留下的两个现场文件：``(pending-update.json, install-result.txt)``。"""
    base = update_dir()
    return (os.path.join(base, PENDING_UPDATE_NAME),
            os.path.join(base, INSTALL_RESULT_NAME))


def _write_pending_update(path, installer_path, restart_exe, fallback_exe):
    """写 pending-update.json：记录本次安装的期望版本，供下次启动对比。"""
    payload = {
        'run_id': RUN_ID,
        'from_version': current_version(),
        'expected_version': expected_version_from_installer(installer_path),
        'installer_path': installer_path,
        'restart_exe': restart_exe,
        'fallback_exe': fallback_exe,
        'created_at': now_precise(),
    }
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except OSError as e:
        log_update('install', f'写 {PENDING_UPDATE_NAME} 失败：{e!r}')
        return {}
    return payload


def _encode_script_text(text):
    """把批处理文本编码成字节：Windows 优先 ``mbcs``，编不了回退 utf-8/ascii。

    旧实现用 ``ascii`` + ``errors='replace'``，中文用户名路径会变成 ``?``，
    安装器/重启命令直接失败。这里按系统代码页编码，尽量让 cmd 正确读到中文。

    Returns:
        ``(bytes, 实际使用的编码名)``
    """
    candidates = ('mbcs', 'utf-8') if os.name == 'nt' else ('utf-8', 'mbcs')
    for encoding in candidates:
        try:
            return text.encode(encoding), encoding
        except (UnicodeEncodeError, LookupError):
            continue
    return text.encode('ascii', errors='replace'), 'ascii'


def updater_exe_path():
    """独立更新程序 ``ClassManagerUpdater.exe`` 的路径；找不到返回 ``''``。

    查找顺序：当前主程序 exe 同目录 → 已知安装目录
    （``%LOCALAPPDATA%\\ClassManager``）。便携包/开发环境里通常没有，
    此时 ``launch_updater()`` 会退回普通安装脚本。
    """
    candidates = []
    try:
        candidates.append(os.path.join(install_dir(), UPDATER_EXE_NAME))
    except Exception:                       # noqa: BLE001
        pass
    for root in known_install_roots():
        candidates.append(os.path.join(root, UPDATER_EXE_NAME))
    for path in candidates:
        try:
            if os.path.isfile(path):
                return os.path.abspath(path)
        except OSError:
            continue
    return ''


def write_install_script(installer_path, app_exe=None, delay_seconds=2):
    """生成「等程序退出 → 正常打开安装器 → 重启」的批处理，并写 pending-update.json。

    这是没有独立 ``ClassManagerUpdater.exe`` 时的**兜底方案**：安装器以
    普通（非静默）方式打开，用户按向导完成安装。绝不传 ``/SILENT``。

    用批处理而不是直接 ``Popen`` 串命令，是为了：路径里有空格/中文也不会出错；
    出问题时用户能打开这个 .bat 看到完整命令。

    批处理会：
    1. 先把 started 时间写进 install-result.txt；
    2. ``start /wait`` 正常打开安装器，明确等它退出后**立刻**把
       ``%ERRORLEVEL%`` 存进变量再写文件；
    3. 写 finished 时间；
    4. 重启目标 exe；目标不存在时回退启动当前 exe，避免更新失败后程序消失。

    ``app_exe`` 默认由 ``restart_exe_after_update()`` 决定：已安装版重启
    当前 exe（安装目录可能是用户自选的非默认位置），便携版重启安装器目标
    目录里的新程序。
    """
    installer_path = os.path.abspath(installer_path)
    app_exe = os.path.abspath(app_exe or restart_exe_after_update())
    fallback_exe = os.path.abspath(sys.executable)
    script_dir = update_dir()
    os.makedirs(script_dir, exist_ok=True)
    pending_path, result_path = install_result_paths()
    _write_pending_update(pending_path, installer_path, app_exe, fallback_exe)
    script_path = os.path.join(script_dir, 'install-update.bat')
    script = '\r\n'.join([
        '@echo off',
        'rem Generated by ClassManager: wait for exit, open installer, restart',
        'rem install-result.txt: started / exit / finished; restart with fallback',
        f'timeout /t {int(delay_seconds)} /nobreak >nul',
        f'set "CM_RESULT={result_path}"',
        f'>"%CM_RESULT%" echo started=%DATE% %TIME%',
        f'start "" /wait {_bat_quote(installer_path)}',
        'set "CM_EXIT=%ERRORLEVEL%"',
        '>>"%CM_RESULT%" echo exit=%CM_EXIT%',
        '>>"%CM_RESULT%" echo finished=%DATE% %TIME%',
        f'if exist {_bat_quote(app_exe)} start "" {_bat_quote(app_exe)}',
        f'if not exist {_bat_quote(app_exe)} start "" {_bat_quote(fallback_exe)}',
        '',
    ])
    data, encoding = _encode_script_text(script)
    with open(script_path, 'wb') as f:
        f.write(data)
    log_update(
        'install',
        f'已生成安装脚本：{script_path}（编码={encoding}，重启目标：{app_exe}，'
        f'fallback：{fallback_exe}，pending={pending_path}，result={result_path}）')
    return script_path


def launch_installer(installer_path, app_exe=None, delay_seconds=2):
    """后台拉起普通（非静默）安装脚本；仅在没有独立 updater 时兜底使用。

    调用方随后应尽快退出程序。返回批处理脚本路径。

    Raises:
        UpdaterError: 批处理写不出来或无法启动。
    """
    script = write_install_script(installer_path, app_exe, delay_seconds)
    flags = 0
    for name in ('DETACHED_PROCESS', 'CREATE_NEW_PROCESS_GROUP', 'CREATE_NO_WINDOW'):
        flags |= getattr(subprocess, name, 0)
    try:
        subprocess.Popen([script], creationflags=flags, close_fds=True)
    except OSError as e:
        _log_exception('install-failed', f'无法启动安装程序：{e}')
        raise UpdaterError(f'无法启动安装程序：{e}') from e
    log_update('install', f'已启动安装脚本（正常安装，非静默）：{script}')
    return script


def _detached_flags():
    """让子进程脱离当前控制台/进程组，主程序退出后仍能继续运行。"""
    flags = 0
    for name in ('DETACHED_PROCESS', 'CREATE_NEW_PROCESS_GROUP', 'CREATE_NO_WINDOW'):
        flags |= getattr(subprocess, name, 0)
    return flags


def launch_updater(installer_path, expected_version=None):
    """启动独立更新程序，由它等主程序退出后正常打开安装包。

    更新动作本身**不再静默安装**：这里只负责拉起
    ``ClassManagerUpdater.exe --installer <path> --pid <当前PID> --expected <版本>``。
    找不到 updater exe 或启动失败时，退回普通（非静默）安装脚本，绝不回退到
    ``/SILENT``。

    Args:
        installer_path: 已下载并校验过的安装包路径。
        expected_version: 期望安装到的版本；省略时从安装包文件名解析。
    Returns:
        实际拉起的程序路径（updater exe 或兜底批处理脚本）。
    Raises:
        UpdaterError: updater 与兜底脚本都无法启动。
    """
    installer_path = os.path.abspath(installer_path)
    expected = str(expected_version or '').strip() \
        or expected_version_from_installer(installer_path)
    updater_exe = updater_exe_path()
    if not updater_exe:
        log_update(
            'updater',
            f'没有找到 {UPDATER_EXE_NAME}，退回普通安装脚本（非静默）')
        return launch_installer(installer_path)

    args = [
        updater_exe,
        '--installer', installer_path,
        '--pid', str(os.getpid()),
        '--expected', expected,
    ]
    try:
        subprocess.Popen(args, creationflags=_detached_flags(), close_fds=True)
    except OSError as e:
        _log_exception(
            'updater-failed',
            f'无法启动独立更新程序，退回普通安装脚本（非静默）：{e}')
        return launch_installer(installer_path)
    log_update(
        'updater',
        f'已启动独立更新程序：{updater_exe}（pid={os.getpid()}，'
        f'expected={expected or "未知"}，installer={installer_path}）')
    return updater_exe


# ---------------------------------------------------------------- 安装结果校验
def _read_json_dict(path):
    """读 JSON 字典；缺失/损坏都返回 ``{}``（静默）。"""
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            data = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_key_value_file(path):
    """读批处理写的 ``key=value`` 结果文件；缺失返回 ``{}``。"""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return {}
    data = {}
    for line in _decode_text_bytes(raw).splitlines():
        key, sep, value = line.partition('=')
        if sep:
            data[key.strip().lower()] = value.strip()
    return data


def _install_elapsed_seconds(pending_path, result_path):
    """安装耗时：用两个现场文件的修改时间差（批处理的 DATE/TIME 受区域设置影响）。"""
    try:
        return round(max(0.0, os.path.getmtime(result_path)
                         - os.path.getmtime(pending_path)), 1)
    except OSError:
        return None


def _fmt_seconds(seconds):
    return f'{seconds}s' if seconds is not None else '未知'


def consume_install_result():
    """校验上一次更新是否装成功，并消费掉批处理留下的现场文件。

    读取 ``pending-update.json``（期望版本）与 ``install-result.txt``
    （started/exit/finished），写 ``[install-result]``，再按
    ``current_version() == expected_version`` 写 ``[update-success]`` 或
    ``[update-failed]``；记录完删除两个临时文件。

    Returns:
        dict: ``found``（是否发现记录）、``success``、``exit_code``、
        ``expected``、``actual``、``elapsed_s``、``from_version``。

    该函数不会抛异常：读/删失败一律静默，不影响程序启动。
    """
    outcome = {
        'found': False,
        'success': None,
        'exit_code': None,
        'expected': '',
        'actual': current_version(),
        'elapsed_s': None,
        'from_version': '',
    }
    try:
        pending_path, result_path = install_result_paths()
        pending_exists = os.path.isfile(pending_path)
        result_exists = os.path.isfile(result_path)
        if not pending_exists and not result_exists:
            return outcome

        pending = _read_json_dict(pending_path) if pending_exists else {}
        raw_result = _read_key_value_file(result_path) if result_exists else {}
        outcome['found'] = True
        outcome['from_version'] = str(pending.get('from_version') or '')
        outcome['expected'] = str(pending.get('expected_version') or '')
        exit_text = str(raw_result.get('exit') or '').strip()
        try:
            exit_code = int(exit_text)
        except (TypeError, ValueError):
            exit_code = None
        outcome['exit_code'] = exit_code
        if result_exists:
            outcome['elapsed_s'] = _install_elapsed_seconds(
                pending_path, result_path)

        log_update(
            'install-result',
            f'prev_run={pending.get("run_id") or "未知"} exit={exit_code} '
            f'expected={outcome["expected"] or "未知"} '
            f'actual={outcome["actual"]} '
            f'elapsed={_fmt_seconds(outcome["elapsed_s"])} '
            f'result_file={"有" if result_exists else "缺失"}')

        success = bool(result_exists) and exit_code == 0 and (
            not outcome['expected'] or outcome['expected'] == outcome['actual'])
        outcome['success'] = success
        if success:
            log_update(
                'update-success',
                f'from={outcome["from_version"] or "未知"} '
                f'expected={outcome["expected"] or "未知"} '
                f'actual={outcome["actual"]} '
                f'elapsed={_fmt_seconds(outcome["elapsed_s"])}')
        else:
            if not result_exists:
                reason = '安装结果文件缺失（安装可能中断）'
            elif exit_code is None:
                reason = '没有捕获到安装器退出码'
            elif exit_code != 0:
                reason = f'安装器退出码 {exit_code}'
            else:
                reason = (f'版本未变（期望 {outcome["expected"] or "未知"}，'
                          f'实际 {outcome["actual"]}）')
            log_update(
                'update-failed',
                f'from={outcome["from_version"] or "未知"} '
                f'expected={outcome["expected"] or "未知"} '
                f'actual={outcome["actual"]} exit={exit_code} reason={reason}')
    except Exception:                       # noqa: BLE001
        pass
    finally:
        try:
            pending_path, result_path = install_result_paths()
            _silent_remove(pending_path)
            _silent_remove(result_path)
        except Exception:                   # noqa: BLE001
            pass
    return outcome


# ---------------------------------------------------------------- 节流
def should_check(last_check_iso, now=None, hours=CHECK_INTERVAL_HOURS):
    """距上次检查是否已超过 ``hours`` 小时（空/解析失败都算「该查了」）。

    Args:
        last_check_iso: 形如 ``2026-11-29 17:30:00`` 或 ``2026-11-29`` 的时间串。
    """
    text = str(last_check_iso or '').strip()
    if not text:
        return True
    now = now or time.time()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d'):
        try:
            stamp = time.mktime(time.strptime(text[:len(time.strftime(fmt))], fmt))
        except ValueError:
            continue
        return (now - stamp) >= hours * 3600
    return True


def now_stamp():
    """当前时间戳串，写进 settings 用于节流。"""
    return time.strftime('%Y-%m-%d %H:%M:%S')
