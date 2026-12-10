"""在线更新：查 GitHub Release、下载安装包、校验哈希、拉起安装器。

分工：
- ``core/release.py``：纯函数（版本比较、挑资产、哈希比对）
- 本模块：网络、文件、进程——所有失败都转成 ``UpdaterError``，上层只处理文案

设计约束（与项目其它部分一致）：
- 不引入新依赖，用标准库 urllib；TLS 默认校验（不关证书）
- 自动检查对打包版一律放行；是否允许自动安装由安装版判定决定
- 下载必须校验 SHA-256（发布方给了才有得校；没给时由上层提示用户确认）
- 每个更新阶段写 ``%APPDATA%\\ClassManager\\data\\update.log``（写失败静默）
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from core.release import (
    DEV_VERSION,
    LATEST_API,
    REPO,
    digest_matches,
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


def _decode_ini_bytes(raw):
    """安装器写的 INI 可能是 UTF-8 BOM，也可能是系统 ANSI（中文路径）。"""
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
    return _parse_marker_text(_decode_ini_bytes(raw))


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


def log_update(stage, message=''):
    """写一条更新阶段日志。任何失败都静默——日志绝不能影响更新本身。"""
    try:
        path = update_log_path()
        if not path:
            return
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > UPDATE_LOG_MAX_BYTES:
            os.remove(path)
        line = f'{datetime.now():%Y-%m-%d %H:%M:%S} [{stage}] {message}\n'
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line)
    except Exception:                       # noqa: BLE001
        pass


def _log_exception(stage, message=''):
    """把当前异常的堆栈写进更新日志（只在 except 块里调用）。"""
    log_update(stage, f'{message}\n{traceback.format_exc()}')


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
    log_update('check', f'开始检查更新：{url}（当前版本 {current_version()}）')
    try:
        with _open(url, timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            log_update('fetch-failed', '仓库还没有发布过版本（HTTP 404）')
            raise UpdaterError('这个仓库还没有发布过版本') from e
        log_update('fetch-failed', f'获取版本信息失败（HTTP {e.code}）')
        raise UpdaterError(f'获取版本信息失败（HTTP {e.code}）') from e
    except urllib.error.URLError as e:
        _log_exception('fetch-failed', f'网络不可用：{e.reason}')
        raise UpdaterError(f'网络不可用：{e.reason}') from e
    except TimeoutError as e:
        _log_exception('fetch-failed', '连接 GitHub 超时')
        raise UpdaterError('连接 GitHub 超时') from e
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as e:
        _log_exception('fetch-failed', '版本信息格式不对')
        raise UpdaterError('版本信息格式不对') from e
    info = release_info(data)
    log_update('fetch', f'获取成功：最新版本 {info.get("version") or "（未知）"}')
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
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    part = dest + '.part'
    received = 0
    log_update('download', f'开始下载：{url} → {dest}')
    try:
        with _open(url, timeout) as response, open(part, 'wb') as f:
            total = int(response.headers.get('Content-Length') or 0)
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
        log_update('download-failed', '下载已取消')
        raise
    except urllib.error.URLError as e:
        _silent_remove(part)
        _log_exception('download-failed', f'下载失败：{e.reason}')
        raise UpdaterError(f'下载失败：{e.reason}') from e
    except OSError as e:
        _silent_remove(part)
        _log_exception('download-failed', f'写入下载文件失败：{e}')
        raise UpdaterError(f'写入下载文件失败：{e}') from e
    log_update('download', f'下载完成：{dest}（{received} 字节）')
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


def prepare_installer(release, *, progress=None, cancelled=None, repo=REPO):
    """挑安装包 → 下载 → 校验，返回 ``(路径, 资产信息, 校验结果)``。

    校验结果为 True（匹配）、None（发布方未提供哈希，调用方需让用户确认）。
    不匹配时抛错并删除下载文件。

    Raises:
        UpdaterError: 没有安装包资产、下载失败、哈希不匹配。
    """
    asset = pick_setup_asset(release.get('assets'))
    if not asset or not asset.get('url'):
        log_update('installer', '这个版本没有可下载的安装包')
        raise UpdaterError('这个版本没有可下载的安装包')
    target = os.path.join(update_dir(), asset['name'])
    log_update('installer', f'准备安装包：{asset.get("name")}（{asset.get("size") or 0} 字节）')
    download_asset(asset['url'], target, progress=progress,
                   cancelled=cancelled)
    actual = sha256_file(target)
    verdict = digest_matches(asset.get('digest'), actual)
    label = {True: '通过', False: '不匹配', None: '发布方未提供哈希，跳过'}[verdict]
    log_update(
        'hash',
        f'SHA-256 校验：{label}（期望 {asset.get("digest") or "无"}，'
        f'实际 {actual or "无"}）')
    if verdict is False:
        _silent_remove(target)
        log_update('hash', '哈希不匹配，已删除下载文件')
        raise UpdaterError('安装包校验失败（哈希不匹配），已删除，请到发布页手动下载')
    return target, asset, verdict


def _silent_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------- 安装
def _bat_quote(text):
    return '"' + str(text).replace('"', '') + '"'


def write_install_script(installer_path, app_exe=None, delay_seconds=2):
    """生成一个「等程序退出 → 静默装 → 重新启动」的批处理，返回路径。

    用批处理而不是直接 ``Popen`` 串命令，是为了：路径里有空格也不会出错；
    出问题时用户能打开这个 .bat 看到完整命令。

    ``app_exe`` 默认由 ``restart_exe_after_update()`` 决定：已安装版重启
    当前 exe（安装目录可能是用户自选的非默认位置），便携版重启安装器目标
    目录里的新程序；不再是当前进程的 ``sys.executable`` 一刀切。
    """
    installer_path = os.path.abspath(installer_path)
    app_exe = os.path.abspath(app_exe or restart_exe_after_update())
    script = '\r\n'.join([
        '@echo off',
        'rem Generated by ClassManager: wait for exit, silent install, restart',
        f'timeout /t {int(delay_seconds)} /nobreak >nul',
        f'{_bat_quote(installer_path)} /SILENT /CLOSEAPPLICATIONS /NORESTART',
        f'start "" {_bat_quote(app_exe)}',
        '',
    ])
    path = os.path.join(update_dir(), 'install-update.bat')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # 只用 ASCII：批处理的编码跟着 cmd 代码页走，中文注释在不同区域设置下会乱码
    with open(path, 'w', encoding='ascii', errors='replace', newline='\r\n') as f:
        f.write(script)
    log_update('install', f'已生成安装脚本：{path}（重启目标：{app_exe}）')
    return path


def launch_installer(installer_path, app_exe=None, delay_seconds=2):
    """后台拉起安装脚本（调用方随后应尽退出程序）。"""
    script = write_install_script(installer_path, app_exe, delay_seconds)
    flags = 0
    for name in ('DETACHED_PROCESS', 'CREATE_NEW_PROCESS_GROUP', 'CREATE_NO_WINDOW'):
        flags |= getattr(subprocess, name, 0)
    try:
        subprocess.Popen([script], creationflags=flags, close_fds=True)
    except OSError as e:
        _log_exception('install-failed', f'无法启动安装程序：{e}')
        raise UpdaterError(f'无法启动安装程序：{e}') from e
    log_update('install', f'已启动安装脚本：{script}')
    return script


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
