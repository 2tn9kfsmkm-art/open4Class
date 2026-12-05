"""更新相关的纯函数：版本比较、Release JSON 解析、安装包挑选、哈希比对。

这里**不联网、不读文件、不碰 Qt**，只做字符串和字典运算，便于单测
（`tests/unit/test_release.py`）。真正的网络与安装动作在 `services/updater.py`。
"""

import re

REPO = '2tn9kfsmkm-art/open4Class'
LATEST_API = 'https://api.github.com/repos/{repo}/releases/latest'
RELEASES_PAGE = 'https://github.com/{repo}/releases/latest'

# 源码运行时不知道自己是几版；打包时会把真实版本写进 version.txt
DEV_VERSION = '0.0.0-dev'

_SETUP_RE = re.compile(r'^ClassManager-Setup-(?P<ver>\d[\w.\-]*)\.exe$', re.I)
_VER_RE = re.compile(r'^[vV]?(?P<nums>\d+(?:\.\d+)*)(?:[-+](?P<pre>.+))?$')


def parse_version(text):
    """把 ``v1.0.1`` / ``1.0.0-beta.1`` 拆成 ``((1,0,1,0), '')`` / ``((1,0,0,0), 'beta.1')``。

    Args:
        text: 版本字符串，可带前导 ``v``，也可带 ``-beta.1`` 这类预发布后缀。
    Returns:
        ``(四段数字元组, 预发布后缀)``；解析不出来时返回 ``((0,0,0,0), '')``。
    """
    m = _VER_RE.match(str(text or '').strip())
    if not m:
        return ((0, 0, 0, 0), '')
    nums = [int(part) for part in m.group('nums').split('.') if part.isdigit()]
    nums = (nums + [0, 0, 0, 0])[:4]
    pre = (m.group('pre') or '').strip().lower()
    return (tuple(nums), pre)


def version_key(text):
    """给 ``parse_version`` 的结果包一层，使其可直接比较。

    预发布版本小于同号正式版：1.0.0-beta.1 < 1.0.0。
    """
    nums, pre = parse_version(text)
    return (nums, 0 if pre else 1, pre)


def is_newer(remote, local):
    """``remote`` 是否比 ``local`` 新。任一解析失败时返回 False（宁可不提示）。"""
    if not remote or not local:
        return False
    if parse_version(remote)[0] == (0, 0, 0, 0):
        return False
    return version_key(remote) > version_key(local)


def normalize_tag(tag):
    """``v1.0.1`` → ``1.0.1``（展示用，去掉前导 v）。"""
    text = str(tag or '').strip()
    return text[1:] if text[:1] in ('v', 'V') else text


def release_info(data):
    """把 GitHub ``/releases/latest`` 的 JSON 压成程序要用的形状。

    Args:
        data: API 原始字典。
    Returns:
        ``{'version', 'tag', 'name', 'body', 'page_url', 'prerelease',
        'published_at', 'assets': [{'name','url','size','digest','page_url'}]}``
    """
    tag = str((data or {}).get('tag_name') or '')
    body = str((data or {}).get('body') or '')
    assets = []
    for item in (data or {}).get('assets') or []:
        if not isinstance(item, dict):
            continue
        assets.append({
            'name': str(item.get('name') or ''),
            'url': str(item.get('browser_download_url') or ''),
            'size': int(item.get('size') or 0),
            'digest': str(item.get('digest') or ''),
            'page_url': str(item.get('url') or ''),
        })
    return {
        'version': normalize_tag(tag),
        'tag': tag,
        'name': str((data or {}).get('name') or ''),
        'body': body,
        'page_url': str((data or {}).get('html_url') or ''),
        'prerelease': bool((data or {}).get('prerelease')),
        'published_at': str((data or {}).get('published_at') or ''),
        'assets': assets,
    }


def is_setup_asset(name):
    """文件名是否是 ``ClassManager-Setup-x.y.z.exe``。"""
    return bool(_SETUP_RE.match(str(name or '')))


def pick_setup_asset(assets):
    """从资产列表里挑安装包：优先 ``ClassManager-Setup-*.exe``，否则任意 exe。"""
    assets = list(assets or [])
    for asset in assets:
        if is_setup_asset(asset.get('name')):
            return asset
    for asset in assets:
        if str(asset.get('name') or '').lower().endswith('.exe'):
            return asset
    return None


def digest_hex(digest):
    """``'sha256:ABC'`` → ``'abc'``；不是 sha256 或为空时返回 ``''``。"""
    text = str(digest or '').strip()
    if not text:
        return ''
    algo, _, value = text.partition(':')
    if algo.lower() != 'sha256' or not value:
        return ''
    return value.strip().lower()


def digest_matches(digest, actual_sha256):
    """校验下载文件的哈希。

    Returns:
        True 校验通过；False 不匹配；None 表示发布方没给哈希（调用方决定是否放行）。
    """
    expected = digest_hex(digest)
    actual = str(actual_sha256 or '').strip().lower()
    if not expected or not actual:
        return None
    return expected == actual


def human_size(num_bytes):
    """``45678901`` → ``"43.6 MB"``。"""
    try:
        size = float(num_bytes)
    except (TypeError, ValueError):
        return '未知大小'
    if size <= 0:
        return '未知大小'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{size:.1f} {unit}' if unit != 'B' else f'{int(size)} B'
        size /= 1024
    return '未知大小'


def releases_page_url(repo=REPO):
    return RELEASES_PAGE.format(repo=repo)
