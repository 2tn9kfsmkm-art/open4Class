"""在线更新：查 GitHub Release、下载安装包、校验哈希、拉起安装器。

分工：
- ``core/release.py``：纯函数（版本比较、挑资产、哈希比对）
- 本模块：网络、文件、进程——所有失败都转成 ``UpdaterError``，上层只处理文案

设计约束（与项目其它部分一致）：
- 不引入新依赖，用标准库 urllib；TLS 默认校验（不关证书）
- 只在「安装版」上允许自动更新；源码运行的开发副本直接引导到发布页
- 下载必须校验 SHA-256（发布方给了才有得校；没给时由上层提示用户确认）
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from core.release import (
    DEV_VERSION,
    LATEST_API,
    REPO,
    digest_matches,
    pick_setup_asset,
    release_info,
)

USER_AGENT = (
    'ClassManager-Updater/1.0 '
    '(+https://github.com/2tn9kfsmkm-art/open4Class)'
)
CHECK_INTERVAL_HOURS = 24
UPDATE_DIR_NAME = 'ClassManager-update'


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


def is_installed_build():
    """是不是「装到用户目录里的正式版」——只有这种才允许自动更新。

    唯一判定依据是「当前进程的 exe 所在目录就是安装器目标目录」
    ``%LOCALAPPDATA%\\ClassManager``；不看 exe 文件名。更新包下载后可能
    保留安装器原名（如 ``ClassManager-Setup-1.2.0.exe``），也可能被用户
    重命名成任意名字，按文件名白名单判断会把安装版误判成便携版。
    源码运行（python main.py）和拷来拷去的便携版都因目录不匹配被排除。
    """
    root = installed_root()
    if not root:
        return False
    try:
        return os.path.normcase(install_dir()) == os.path.normcase(os.path.abspath(root))
    except OSError:
        return False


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
    try:
        with _open(url, timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdaterError('这个仓库还没有发布过版本') from e
        raise UpdaterError(f'获取版本信息失败（HTTP {e.code}）') from e
    except urllib.error.URLError as e:
        raise UpdaterError(f'网络不可用：{e.reason}') from e
    except TimeoutError as e:
        raise UpdaterError('连接 GitHub 超时') from e
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as e:
        raise UpdaterError('版本信息格式不对') from e
    return release_info(data)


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
        raise
    except urllib.error.URLError as e:
        _silent_remove(part)
        raise UpdaterError(f'下载失败：{e.reason}') from e
    except OSError as e:
        _silent_remove(part)
        raise UpdaterError(f'写入下载文件失败：{e}') from e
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
        raise UpdaterError('这个版本没有可下载的安装包')
    target = os.path.join(update_dir(), asset['name'])
    download_asset(asset['url'], target, progress=progress,
                   cancelled=cancelled)
    verdict = digest_matches(asset.get('digest'), sha256_file(target))
    if verdict is False:
        _silent_remove(target)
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
    """
    installer_path = os.path.abspath(installer_path)
    app_exe = os.path.abspath(app_exe or sys.executable)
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
        raise UpdaterError(f'无法启动安装程序：{e}') from e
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
