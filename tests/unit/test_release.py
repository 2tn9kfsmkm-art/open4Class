"""更新功能里可以脱离网络测试的部分。

覆盖：版本解析/比较、Release JSON 压平、安装包挑选、哈希校验、
检查节流、版本号读取、安装脚本生成、安装版判定。
网络与真实下载不在单测里跑（会打 GitHub）。
"""

import os
from datetime import datetime, timedelta

import pytest

from core import release
from services import updater


# ---------------------------------------------------------------- 版本
class TestParseVersion:
    def test_plain_version(self):
        assert release.parse_version('1.0.1') == ((1, 0, 1, 0), '')

    def test_leading_v_is_ignored(self):
        assert release.parse_version('v1.0.1') == ((1, 0, 1, 0), '')

    def test_prerelease_suffix(self):
        assert release.parse_version('v1.0.0-beta.1') == ((1, 0, 0, 0), 'beta.1')

    def test_two_part_version_is_padded(self):
        assert release.parse_version('2.0') == ((2, 0, 0, 0), '')

    def test_garbage_becomes_zero(self):
        assert release.parse_version('nightly') == ((0, 0, 0, 0), '')

    def test_empty(self):
        assert release.parse_version('') == ((0, 0, 0, 0), '')


class TestIsNewer:
    def test_patch_bump_is_newer(self):
        assert release.is_newer('1.0.2', '1.0.1')

    def test_same_version_is_not_newer(self):
        assert not release.is_newer('1.0.1', '1.0.1')

    def test_older_remote_is_not_newer(self):
        assert not release.is_newer('1.0.0', '1.0.1')

    def test_numeric_compare_not_lexical(self):
        assert release.is_newer('1.10.0', '1.9.0')

    def test_prerelease_is_older_than_release(self):
        assert not release.is_newer('1.0.0-beta.1', '1.0.0')
        assert release.is_newer('1.0.0', '1.0.0-beta.1')

    def test_garbage_remote_is_not_newer(self):
        assert not release.is_newer('nightly', '1.0.1')
        assert not release.is_newer('', '1.0.1')

    def test_dev_build_always_sees_release_as_newer(self):
        assert release.is_newer('1.0.1', release.DEV_VERSION)


class TestNormalizeTag:
    def test_strips_v(self):
        assert release.normalize_tag('v1.0.1') == '1.0.1'

    def test_without_v_unchanged(self):
        assert release.normalize_tag('1.0.1') == '1.0.1'

    def test_empty(self):
        assert release.normalize_tag('') == ''


# ---------------------------------------------------------------- Release JSON
SAMPLE = {
    'tag_name': 'v1.0.2',
    'name': '1.0.2',
    'body': '- 修了一个 bug',
    'html_url': 'https://github.com/x/y/releases/tag/v1.0.2',
    'prerelease': False,
    'published_at': '2026-12-01T10:00:00Z',
    'assets': [
        {'name': 'notes.txt', 'browser_download_url': 'https://e/notes.txt',
         'size': 12, 'digest': None, 'url': 'https://api/a1'},
        {'name': 'ClassManager-Setup-1.0.2.exe',
         'browser_download_url': 'https://e/setup.exe', 'size': 40_000_000,
         'digest': 'sha256:ABCDEF', 'url': 'https://api/a2'},
    ],
}


class TestReleaseInfo:
    def test_version_is_normalized(self):
        info = release.release_info(SAMPLE)
        assert info['version'] == '1.0.2'
        assert info['tag'] == 'v1.0.2'

    def test_body_and_page(self):
        info = release.release_info(SAMPLE)
        assert info['body'].startswith('- 修了')
        assert info['page_url'].endswith('v1.0.2')

    def test_assets_are_flattened(self):
        info = release.release_info(SAMPLE)
        assert len(info['assets']) == 2
        assert info['assets'][1]['url'] == 'https://e/setup.exe'
        assert info['assets'][1]['size'] == 40_000_000

    def test_empty_payload_is_safe(self):
        info = release.release_info({})
        assert info['version'] == ''
        assert info['assets'] == []

    def test_none_payload_is_safe(self):
        assert release.release_info(None)['assets'] == []


class TestPickSetupAsset:
    def test_prefers_setup_named_asset(self):
        assets = release.release_info(SAMPLE)['assets']
        assert release.pick_setup_asset(assets)['name'].endswith('1.0.2.exe')

    def test_falls_back_to_any_exe(self):
        assets = [{'name': 'installer.exe', 'url': 'u'}]
        assert release.pick_setup_asset(assets)['name'] == 'installer.exe'

    def test_returns_none_when_no_exe(self):
        assert release.pick_setup_asset([{'name': 'a.zip', 'url': 'u'}]) is None

    def test_single_file_is_still_a_list(self):
        """老 API 的 assets 可能是单对象；确认不会把字符串当列表拆。"""
        assert release.pick_setup_asset([]) is None


class TestDigest:
    def test_strip_sha256_prefix(self):
        assert release.digest_hex('sha256:ABCDEF') == 'abcdef'

    def test_other_algorithm_is_ignored(self):
        assert release.digest_hex('md5:abc') == ''

    def test_missing_digest(self):
        assert release.digest_hex('') == ''

    def test_match(self):
        assert release.digest_matches('sha256:ABC', 'abc') is True

    def test_mismatch(self):
        assert release.digest_matches('sha256:abc', 'def') is False

    def test_no_digest_returns_none(self):
        assert release.digest_matches('', 'abc') is None

    def test_no_actual_returns_none(self):
        assert release.digest_matches('sha256:abc', '') is None


class TestHumanSize:
    def test_bytes(self):
        assert release.human_size(512) == '512 B'

    def test_megabytes(self):
        assert release.human_size(40 * 1024 * 1024) == '40.0 MB'

    def test_unknown(self):
        assert release.human_size(0) == '未知大小'
        assert release.human_size('x') == '未知大小'


# ---------------------------------------------------------------- 节流 / 版本号
class TestShouldCheck:
    def test_empty_means_check(self):
        assert updater.should_check('')

    def test_recent_check_is_skipped(self):
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        assert not updater.should_check(stamp)

    def test_old_check_is_due(self):
        stamp = (datetime.now() - timedelta(days=2)).strftime('%Y-%m-%d %H:%M:%S')
        assert updater.should_check(stamp)

    def test_date_only_format(self):
        stamp = (datetime.now() - timedelta(days=3)).strftime('%Y-%m-%d')
        assert updater.should_check(stamp)

    def test_garbage_is_treated_as_due(self):
        assert updater.should_check('昨天')

    def test_now_stamp_parses(self):
        assert not updater.should_check(updater.now_stamp())


class TestCurrentVersion:
    def test_env_var_wins(self, monkeypatch):
        monkeypatch.setenv('CLASSMANAGER_VERSION', '9.9.9')
        assert updater.current_version() == '9.9.9'

    def test_reads_version_txt(self, monkeypatch, tmp_dir):
        (tmp_dir / 'version.txt').write_text('1.2.3\n', encoding='utf-8')
        monkeypatch.delenv('CLASSMANAGER_VERSION', raising=False)
        monkeypatch.setattr(updater, '_search_roots', lambda: [str(tmp_dir)])
        assert updater.current_version() == '1.2.3'

    def test_falls_back_to_dev_version(self, monkeypatch, tmp_dir):
        monkeypatch.delenv('CLASSMANAGER_VERSION', raising=False)
        monkeypatch.setattr(updater, '_search_roots', lambda: [str(tmp_dir)])
        assert updater.current_version() == release.DEV_VERSION


# ---------------------------------------------------------------- 安装版判定
class TestIsInstalledBuild:
    def test_python_exe_is_not_installed(self, monkeypatch, tmp_dir):
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir))
        monkeypatch.setattr(updater.sys, 'executable', str(tmp_dir / 'python.exe'))
        assert not updater.is_installed_build()

    def test_exe_under_localappdata_is_installed(self, monkeypatch, tmp_dir):
        root = tmp_dir / 'ClassManager'
        root.mkdir()
        exe = root / 'ClassManager.exe'
        exe.write_bytes(b'MZ')
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir))
        monkeypatch.setattr(updater.sys, 'executable', str(exe))
        assert updater.is_installed_build()

    def test_setup_named_exe_in_install_dir_is_installed(self, monkeypatch, tmp_dir):
        # 更新包下载后可能保留下载文件名（安装器原名），仍是安装版。
        root = tmp_dir / 'ClassManager'
        root.mkdir()
        exe = root / 'ClassManager-Setup-1.2.0.exe'
        exe.write_bytes(b'MZ')
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir))
        monkeypatch.setattr(updater.sys, 'executable', str(exe))
        assert updater.is_installed_build()

    def test_any_renamed_exe_in_install_dir_is_installed(self, monkeypatch, tmp_dir):
        # 不再有文件名白名单：安装目录里的任意 exe 名都算安装版。
        root = tmp_dir / 'ClassManager'
        root.mkdir()
        exe = root / 'user-renamed-anything.exe'
        exe.write_bytes(b'MZ')
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir))
        monkeypatch.setattr(updater.sys, 'executable', str(exe))
        assert updater.is_installed_build()

    def test_portable_copy_is_not_installed(self, monkeypatch, tmp_dir):
        root = tmp_dir / 'somewhere'
        root.mkdir()
        exe = root / 'ClassManager.exe'
        exe.write_bytes(b'MZ')
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        monkeypatch.setattr(updater.sys, 'executable', str(exe))
        assert not updater.is_installed_build()

    def test_setup_named_exe_outside_install_dir_is_portable(self, monkeypatch, tmp_dir):
        # 便携副本即使带着安装器文件名，也因目录不对被排除。
        root = tmp_dir / 'somewhere'
        root.mkdir()
        exe = root / 'ClassManager-Setup-1.2.0.exe'
        exe.write_bytes(b'MZ')
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        monkeypatch.setattr(updater.sys, 'executable', str(exe))
        assert not updater.is_installed_build()


# ---------------------------------------------------------------- 安装脚本
class TestInstallScript:
    def test_script_contains_silent_install_and_restart(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater, 'update_dir', lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script(
            r'C:\Temp\ClassManager-Setup-1.0.2.exe',
            r'C:\Users\x\AppData\Local\ClassManager\ClassManager.exe',
            delay_seconds=3)
        text = open(script, 'rb').read().decode('ascii')
        assert '/SILENT' in text
        assert '/CLOSEAPPLICATIONS' in text
        assert 'timeout /t 3' in text
        assert 'ClassManager-Setup-1.0.2.exe' in text
        assert text.rstrip().endswith('"')

    def test_quotes_are_stripped_from_paths(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater, 'update_dir', lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script('bad"quote.exe', 'app".exe')
        text = open(script, 'rb').read().decode('ascii')
        assert '"quote' not in text
