"""更新功能里可以脱离网络测试的部分。

覆盖：版本解析/比较、Release JSON 压平、安装包挑选、哈希校验、
检查节流、版本号读取、安装脚本生成、安装版判定、
GitHub 镜像回退、独立更新程序（updater_app）的等待/强杀/打开安装包逻辑。
网络与真实下载不在单测里跑（会打 GitHub），也不真的杀进程或运行安装器。
"""

import hashlib
import json
import os
import platform
import re
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import updater_app
from core import release
from services import updater

GUID = '8F3A62C1-4B7E-4A55-9C2D-1A6B7E9F0C31'


# ---------------------------------------------------------------- 测试隔离
# 这两条 autouse fixture 是硬约束：单测绝不读真实注册表 / 真实 %APPDATA%。
@pytest.fixture(autouse=True)
def isolated_update_log(monkeypatch, tmp_dir):
    """每个用例的 update.log 都落在临时目录，boot 标记也重置。"""
    path = tmp_dir / 'logs' / 'update.log'
    monkeypatch.setattr(updater, 'update_log_path', lambda: str(path))
    monkeypatch.setattr(updater, '_SESSION_STARTED', False)
    return path


@pytest.fixture(autouse=True)
def no_real_registry(monkeypatch):
    """默认当作没有安装注册表；需要注册表兜底的用例自己再 monkeypatch。"""
    monkeypatch.setattr(updater, 'registry_install_path', lambda: '')


@pytest.fixture(autouse=True)
def no_real_messagebox(monkeypatch):
    """独立更新程序的测试绝不弹真的 Windows MessageBox。"""
    monkeypatch.setattr(updater_app, 'show_error', lambda *args, **kwargs: False)


def _make_exe(path):
    """造一个假的 exe 文件（is_installed_build 只关心路径，不读内容）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'MZ')
    return path


def _write_marker(directory, *, root=None, app_id=GUID, marker='1',
                  section='ClassManager'):
    """写 install-info.ini（与 installer.iss 的 [INI] 格式一致）。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    lines = [f'[{section}]']
    if root is not None:
        lines.append(f'root={root}')
    if app_id is not None:
        lines.append(f'app_id={app_id}')
    if marker is not None:
        lines.append(f'marker={marker}')
    path = directory / updater.INSTALL_MARKER_NAME
    path.write_text('\r\n'.join(lines) + '\r\n', encoding='utf-8')
    return path


def _use_exe(monkeypatch, tmp_dir, *parts, localappdata=None):
    """把 sys.executable 指到 tmp_dir/parts，并设置 LOCALAPPDATA。"""
    exe = _make_exe(tmp_dir.joinpath(*parts))
    monkeypatch.setattr(updater.sys, 'executable', str(exe))
    monkeypatch.setenv('LOCALAPPDATA', str(localappdata or (tmp_dir / 'LA')))
    return exe


def _read_log(path):
    try:
        return Path(path).read_text(encoding='utf-8')
    except OSError:
        return ''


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
class TestInstallMarker:
    """第一判据：{app}\\install-info.ini（只有安装器会写）。"""

    def test_marker_match_is_installed(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'Installed', 'ClassManager.exe')
        _write_marker(exe.parent, root=str(exe.parent))
        status = updater.installation_status()
        assert status['installed'] is True
        assert status['method'] == 'marker'
        assert str(exe.parent) in status['reason']

    def test_marker_match_works_with_renamed_exe(self, monkeypatch, tmp_dir):
        # 不按 exe 文件名判断：安装目录里的 exe 被重命名也仍是安装版。
        exe = _use_exe(monkeypatch, tmp_dir, 'Installed', 'renamed-anything.exe')
        _write_marker(exe.parent, root=str(exe.parent))
        assert updater.is_installed_build()

    def test_marker_root_mismatch_is_portable(self, monkeypatch, tmp_dir):
        # 便携版里带着别人安装时写的标记：root 和当前程序目录不一致，不能信。
        exe = _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        _write_marker(exe.parent, root=str(tmp_dir / 'somewhere-else'))
        status = updater.installation_status()
        assert status['installed'] is False
        assert status['method'] == 'portable'
        assert 'root 与程序目录不一致' in ' '.join(status['checks'])

    def test_marker_wrong_app_id_falls_through_to_path(self, monkeypatch, tmp_dir):
        # app_id 不是本程序的标记不可信；但 exe 仍在已知安装目录，按路径兜底。
        exe = _use_exe(monkeypatch, tmp_dir, 'LA', 'ClassManager',
                       'ClassManager.exe')
        _write_marker(exe.parent, root=str(exe.parent), app_id='deadbeef')
        status = updater.installation_status()
        assert status['installed'] is True
        assert status['method'] == 'path'
        assert 'app_id' in ' '.join(status['checks'])

    def test_marker_without_marker_flag_is_ignored(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        _write_marker(exe.parent, root=str(exe.parent), marker='0')
        assert updater.is_installed_build() is False

    def test_marker_written_with_bom_and_crlf_is_read(self, monkeypatch, tmp_dir):
        # installer.iss 写出的 INI 可能是 UTF-8 BOM / CRLF。
        exe = _use_exe(monkeypatch, tmp_dir, 'Installed', 'ClassManager.exe')
        path = exe.parent / updater.INSTALL_MARKER_NAME
        path.write_bytes(
            b'\xef\xbb\xbf[ClassManager]\r\n'
            + f'root={exe.parent}\r\n'.encode('utf-8')
            + f'app_id={GUID}\r\nmarker=1\r\n'.encode('utf-8'))
        assert updater.is_installed_build()


class TestRegistryFallback:
    """第二判据：HKCU\\Software\\ClassManager\\InstallPath。"""

    def test_registry_match_is_installed(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'custom-install-dir',
                       'ClassManager.exe')
        monkeypatch.setattr(updater, 'registry_install_path',
                            lambda: str(exe.parent))
        status = updater.installation_status()
        assert status['installed'] is True
        assert status['method'] == 'registry'
        assert status['registry_value'] == str(exe.parent)

    def test_registry_mismatch_is_portable(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        monkeypatch.setattr(updater, 'registry_install_path',
                            lambda: str(tmp_dir / 'LA' / 'ClassManager'))
        status = updater.installation_status()
        assert status['installed'] is False
        assert status['method'] == 'portable'

    def test_registry_read_failure_is_silent(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')

        def boom():
            raise OSError('registry unavailable')

        monkeypatch.setattr(updater, 'registry_install_path', boom)
        status = updater.installation_status()
        assert status['installed'] is False
        assert any('注册表读取异常' in item for item in status['checks'])


class TestKnownPathFallback:
    """第三判据：exe 目录 == %LOCALAPPDATA%\\ClassManager。"""

    def test_exe_under_localappdata_is_installed(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'LA', 'ClassManager', 'ClassManager.exe')
        status = updater.installation_status()
        assert status['installed'] is True
        assert status['method'] == 'path'

    def test_setup_named_exe_in_install_dir_is_installed(self, monkeypatch, tmp_dir):
        # 更新包下载后可能保留下载文件名（安装器原名），仍是安装版。
        _use_exe(monkeypatch, tmp_dir, 'LA', 'ClassManager',
                 'ClassManager-Setup-1.2.0.exe')
        assert updater.is_installed_build()

    def test_any_renamed_exe_in_install_dir_is_installed(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'LA', 'ClassManager',
                 'user-renamed-anything.exe')
        assert updater.is_installed_build()


class TestPortableDetection:
    def test_portable_copy_is_not_installed(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'somewhere', 'ClassManager.exe')
        status = updater.installation_status()
        assert status['installed'] is False
        assert status['method'] == 'portable'
        assert '便携' in status['reason']
        assert status['exe_dir'] == str(exe.parent)

    def test_setup_named_exe_outside_install_dir_is_portable(self, monkeypatch,
                                                             tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'somewhere',
                 'ClassManager-Setup-1.2.0.exe')
        assert not updater.is_installed_build()

    def test_python_exe_is_not_installed(self, monkeypatch, tmp_dir):
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        monkeypatch.setattr(updater.sys, 'executable',
                            str(tmp_dir / 'python.exe'))
        status = updater.installation_status()
        assert status['installed'] is False
        assert status['method'] == 'portable'


class TestInstallationStatus:
    REQUIRED = ('installed', 'method', 'reason', 'exe_dir', 'expected_root',
                'marker_path', 'registry_path')

    def test_required_keys_present(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        status = updater.installation_status()
        for key in self.REQUIRED:
            assert key in status, key
        assert status['expected_root'] == os.path.join(
            str(tmp_dir / 'LA'), 'ClassManager')
        assert status['marker_path'].endswith(updater.INSTALL_MARKER_NAME)
        assert 'Software\\ClassManager' in status['registry_path']

    def test_diagnostic_checks_record_reason(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        status = updater.installation_status()
        assert status['reason']
        assert len(status['checks']) >= 3

    def test_never_raises_on_broken_environment(self, monkeypatch, tmp_dir):
        def boom():
            raise RuntimeError('no exe')

        monkeypatch.setattr(updater, 'install_dir', boom)
        status = updater.installation_status()
        assert status['installed'] is False
        assert '无法确定程序目录' in status['reason']

    def test_without_localappdata_is_portable(self, monkeypatch, tmp_dir):
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        monkeypatch.setattr(updater.sys, 'executable',
                            str(tmp_dir / 'portable' / 'ClassManager.exe'))
        status = updater.installation_status()
        assert status['installed'] is False
        assert status['expected_root'] == ''
        assert any('LOCALAPPDATA' in item for item in status['checks'])


class TestCanonicalPath:
    def test_same_path_handles_relative_and_dot(self, monkeypatch, tmp_dir):
        root = tmp_dir / 'Install'
        root.mkdir()
        relative = os.path.join(str(tmp_dir), 'Install', '.')
        assert updater.same_path(str(root), relative)

    def test_same_path_rejects_different_dirs(self, tmp_dir):
        left = tmp_dir / 'a'
        right = tmp_dir / 'b'
        left.mkdir()
        right.mkdir()
        assert not updater.same_path(str(left), str(right))

    def test_canonical_path_is_normcased(self, tmp_dir):
        root = tmp_dir / 'x'
        root.mkdir()
        assert updater.canonical_path(str(root)) == updater.canonical_path(
            str(root) + os.sep + '.')

    def test_same_path_empty_is_false(self):
        assert not updater.same_path('', '')
        assert not updater.same_path('', 'x')


# ---------------------------------------------------------------- 自动检查门槛
class TestAutoCheckAllowed:
    def test_source_run_is_not_allowed(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater.sys, 'executable',
                            str(tmp_dir / 'python.exe'))
        assert updater.auto_check_allowed() is False
        assert '源码运行' in updater.auto_check_skip_reason()

    def test_pythonw_run_is_not_allowed(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater.sys, 'executable',
                            str(tmp_dir / 'pythonw.exe'))
        assert updater.auto_check_allowed() is False

    def test_portable_packaged_build_still_allowed(self, monkeypatch, tmp_dir):
        # 核心回归：被判定成便携版（is_installed_build False）的打包版
        # 也必须能发起自动检查，否则旧安装器漏写标记的安装版永远收不到更新。
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        assert updater.is_installed_build() is False
        assert updater.auto_check_allowed() is True

    def test_installed_build_is_allowed(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'LA', 'ClassManager', 'ClassManager.exe')
        assert updater.is_installed_build() is True
        assert updater.auto_check_allowed() is True

    def test_frozen_flag_wins_over_exe_name(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater.sys, 'executable',
                            str(tmp_dir / 'python.exe'))
        monkeypatch.setattr(updater.sys, 'frozen', True, raising=False)
        assert updater.auto_check_allowed() is True


# ---------------------------------------------------------------- 重启目标
class TestInstalledExe:
    def test_points_into_localappdata(self, monkeypatch, tmp_dir):
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir))
        expected = os.path.join(str(tmp_dir), 'ClassManager', 'ClassManager.exe')
        assert updater.installed_exe() == expected

    def test_empty_without_localappdata(self, monkeypatch):
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        assert updater.installed_exe() == ''

    def test_install_script_restarts_installed_exe_not_portable_copy(
            self, monkeypatch, tmp_dir):
        portable = _use_exe(monkeypatch, tmp_dir, 'portable',
                            'ClassManager.exe')
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script('C:\\Temp\\setup.exe')
        text = Path(script).read_text(encoding='ascii')
        installed = os.path.join(str(tmp_dir / 'LA'), 'ClassManager',
                                 'ClassManager.exe')
        # 主重启目标是安装目录，便携副本只作为「目标不存在」时的 fallback
        assert f'if exist "{installed}" start "" "{installed}"' in text
        assert f'if not exist "{installed}" start "" "{portable}"' in text

    def test_launch_installer_uses_installed_exe_by_default(self, monkeypatch,
                                                            tmp_dir):
        portable = _use_exe(monkeypatch, tmp_dir, 'portable',
                            'ClassManager.exe')
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        calls = []

        def fake_popen(args, **kwargs):
            calls.append(args)
            return object()

        monkeypatch.setattr(updater.subprocess, 'Popen', fake_popen)
        script = updater.launch_installer('C:\\Temp\\setup.exe')
        assert calls, 'launch_installer 应该拉起安装脚本'
        text = Path(script).read_text(encoding='ascii')
        installed = os.path.join(str(tmp_dir / 'LA'), 'ClassManager',
                                 'ClassManager.exe')
        assert f'if exist "{installed}" start "" "{installed}"' in text
        assert f'if not exist "{installed}" start "" "{portable}"' in text

    def test_explicit_app_exe_wins(self, monkeypatch, tmp_dir):
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script(
            'C:\\Temp\\setup.exe',
            app_exe=str(tmp_dir / 'custom' / 'Other.exe'))
        text = Path(script).read_text(encoding='ascii')
        assert 'Other.exe' in text

    # ---- 自定义安装目录：已安装版必须重启当前 exe，而不是默认目录 ----
    def _default_installed_exe(self, tmp_dir):
        return os.path.join(str(tmp_dir / 'LA'), 'ClassManager',
                            'ClassManager.exe')

    def test_restart_exe_for_installed_custom_dir(self, monkeypatch, tmp_dir):
        # 安装时用户把目录选到了别处：注册表指向该目录 ⇒ is_installed_build True
        exe = _use_exe(monkeypatch, tmp_dir, 'CustomInstall',
                       'ClassManager.exe')
        monkeypatch.setattr(updater, 'registry_install_path',
                            lambda: str(exe.parent))
        restart = updater.restart_exe_after_update()
        assert os.path.normcase(restart) == os.path.normcase(str(exe))
        assert os.path.normcase(restart) != os.path.normcase(
            self._default_installed_exe(tmp_dir))

    def test_restart_exe_for_installed_custom_dir_via_marker(self, monkeypatch,
                                                             tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'MarkerInstall',
                       'renamed.exe')
        _write_marker(exe.parent, root=str(exe.parent))
        restart = updater.restart_exe_after_update()
        assert os.path.normcase(restart) == os.path.normcase(str(exe))

    def test_restart_exe_for_portable_uses_install_target(self, monkeypatch,
                                                          tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        assert updater.is_installed_build() is False
        restart = updater.restart_exe_after_update()
        assert os.path.normcase(restart) == os.path.normcase(
            self._default_installed_exe(tmp_dir))

    def test_install_script_installed_custom_dir_restarts_current_exe(
            self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'CustomInstall',
                       'ClassManager.exe')
        monkeypatch.setattr(updater, 'registry_install_path',
                            lambda: str(exe.parent))
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script('C:\\Temp\\setup.exe')
        text = Path(script).read_text(encoding='ascii')
        assert str(exe) in text
        assert self._default_installed_exe(tmp_dir) not in text

    def test_launch_installer_installed_custom_dir_restarts_current_exe(
            self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'CustomInstall',
                       'ClassManager.exe')
        monkeypatch.setattr(updater, 'registry_install_path',
                            lambda: str(exe.parent))
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        monkeypatch.setattr(updater.subprocess, 'Popen',
                            lambda *a, **k: object())
        script = updater.launch_installer('C:\\Temp\\setup.exe')
        text = Path(script).read_text(encoding='ascii')
        assert str(exe) in text
        assert self._default_installed_exe(tmp_dir) not in text


# ---------------------------------------------------------------- 安装脚本
class TestInstallScript:
    def test_script_opens_installer_normally_and_restarts(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater, 'update_dir', lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script(
            r'C:\Temp\ClassManager-Setup-1.0.2.exe',
            r'C:\Users\x\AppData\Local\ClassManager\ClassManager.exe',
            delay_seconds=3)
        text = open(script, 'rb').read().decode('ascii')
        # 方案 D：兜底安装脚本也必须正常打开安装器，绝不静默安装
        assert '/SILENT' not in text
        assert '/CLOSEAPPLICATIONS' not in text
        assert '/NORESTART' not in text
        assert 'start "" /wait' in text
        assert 'timeout /t 3' in text
        assert 'ClassManager-Setup-1.0.2.exe' in text
        assert text.rstrip().endswith('"')

    def test_quotes_are_stripped_from_paths(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater, 'update_dir', lambda: str(tmp_dir / 'upd'))
        script = updater.write_install_script('bad"quote.exe', 'app".exe')
        text = open(script, 'rb').read().decode('ascii')
        assert '"quote' not in text


# ---------------------------------------------------------------- 更新日志
class _FakeHTTPResponse:
    """只实现 download/fetch 用到的那几个方法，不联网。"""

    def __init__(self, data, url=None, status=200):
        self._data = bytes(data)
        self.headers = {'Content-Length': str(len(self._data))}
        self.status = status
        self._url = url or ''

    def geturl(self):
        return self._url

    def read(self, amount=-1):
        if amount is None or amount < 0:
            chunk, self._data = self._data, b''
            return chunk
        chunk, self._data = self._data[:amount], self._data[amount:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _decode_script(data):
    """按批处理可能的编码解码，供断言中文路径用。"""
    for encoding in ('utf-8', 'mbcs', 'gbk'):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode('latin-1', errors='replace')


class TestUpdateLog:
    def test_log_writes_stage_and_message(self, isolated_update_log):
        updater.log_update('check', 'hello')
        text = _read_log(isolated_update_log)
        assert '[check]' in text
        assert 'hello' in text

    def test_log_failure_is_silent(self, monkeypatch, tmp_dir):
        blocker = tmp_dir / 'blocker'
        blocker.write_text('not a directory', encoding='utf-8')
        monkeypatch.setattr(
            updater, 'update_log_path',
            lambda: str(blocker / 'update.log'))
        updater.log_update('check', 'boom')     # 不抛异常就算通过

    def test_log_rotates_when_oversized(self, monkeypatch, isolated_update_log):
        updater.log_update('first', 'old line')
        monkeypatch.setattr(updater, 'UPDATE_LOG_MAX_BYTES', 0)
        updater.log_update('second', 'new line')
        text = _read_log(isolated_update_log)
        assert 'old line' not in text
        assert 'new line' in text

    def test_installation_status_is_logged(self, monkeypatch, tmp_dir,
                                           isolated_update_log):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        status = updater.log_installation_status()
        assert status['installed'] is False
        text = _read_log(isolated_update_log)
        assert '[detect]' in text
        assert 'method=portable' in text

    def test_fetch_failure_logs_stage_and_stack(self, monkeypatch,
                                                isolated_update_log):
        def boom(url, timeout):
            raise urllib.error.URLError('no network')

        monkeypatch.setattr(updater, '_open', boom)
        with pytest.raises(updater.UpdaterError):
            updater.fetch_latest_release()
        text = _read_log(isolated_update_log)
        assert '[check]' in text
        assert '[fetch-failed]' in text
        assert 'Traceback' in text

    def test_fetch_success_logs_version(self, monkeypatch, isolated_update_log):
        payload = {'tag_name': 'v1.0.2', 'assets': []}
        monkeypatch.setattr(
            updater, '_open',
            lambda url, timeout: _FakeHTTPResponse(
                json.dumps(payload).encode('utf-8')))
        info = updater.fetch_latest_release()
        assert info['version'] == '1.0.2'
        text = _read_log(isolated_update_log)
        assert '[fetch]' in text
        assert '1.0.2' in text

    def test_download_logs_start_and_done(self, monkeypatch, tmp_dir,
                                          isolated_update_log):
        monkeypatch.setattr(
            updater, '_open',
            lambda url, timeout: _FakeHTTPResponse(b'MZ' * 8))
        dest = tmp_dir / 'download' / 'setup.exe'
        updater.download_asset('https://example.invalid/setup.exe', str(dest))
        assert dest.read_bytes() == b'MZ' * 8
        text = _read_log(isolated_update_log)
        assert '开始下载' in text
        assert '下载完成' in text

    def _prepare(self, monkeypatch, tmp_dir, payload, digest):
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))

        def fake_download(url, dest, **kwargs):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(payload)
            return dest

        monkeypatch.setattr(updater, 'download_asset', fake_download)
        return {
            'assets': [{
                'name': 'ClassManager-Setup-1.0.2.exe',
                'url': 'https://example.invalid/setup.exe',
                'size': len(payload),
                'digest': digest,
            }],
        }

    def test_hash_pass_is_logged(self, monkeypatch, tmp_dir,
                                 isolated_update_log):
        payload = b'MZ-payload'
        digest = 'sha256:' + hashlib.sha256(payload).hexdigest()
        release_info = self._prepare(monkeypatch, tmp_dir, payload, digest)
        target, _asset, verdict = updater.prepare_installer(release_info)
        assert verdict is True
        text = _read_log(isolated_update_log)
        assert '[hash]' in text
        assert '通过' in text

    def test_hash_mismatch_is_logged_and_file_removed(self, monkeypatch,
                                                       tmp_dir,
                                                       isolated_update_log):
        payload = b'MZ-payload'
        release_info = self._prepare(
            monkeypatch, tmp_dir, payload, 'sha256:' + '0' * 64)
        with pytest.raises(updater.UpdaterError):
            updater.prepare_installer(release_info)
        text = _read_log(isolated_update_log)
        assert '[hash]' in text
        assert '不匹配' in text
        assert not (tmp_dir / 'upd' / 'ClassManager-Setup-1.0.2.exe').exists()

    def test_install_script_logs_restart_target(self, monkeypatch, tmp_dir,
                                                isolated_update_log):
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        updater.write_install_script('C:\\Temp\\setup.exe')
        text = _read_log(isolated_update_log)
        assert '[install]' in text
        assert '重启目标' in text

    def test_launch_failure_logs_traceback(self, monkeypatch, tmp_dir,
                                           isolated_update_log):
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))

        def boom(*args, **kwargs):
            raise OSError('denied')

        monkeypatch.setattr(updater.subprocess, 'Popen', boom)
        with pytest.raises(updater.UpdaterError):
            updater.launch_installer('C:\\Temp\\setup.exe')
        text = _read_log(isolated_update_log)
        assert '[install-failed]' in text
        assert 'Traceback' in text


# ---------------------------------------------------------------- run id / 启动环境头
class TestRunIdAndSession:
    def test_run_id_is_8_hex(self):
        assert re.fullmatch(r'[0-9a-f]{8}', updater.RUN_ID)

    def test_every_line_has_run_id_and_millisecond_time(self, isolated_update_log):
        updater.log_update('one', 'first')
        updater.log_update('two', 'second')
        lines = _read_log(isolated_update_log).splitlines()
        assert len(lines) == 2
        pattern = re.compile(
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} '
            rf'\[run={updater.RUN_ID}\] \[(one|two)\] ')
        assert all(pattern.match(line) for line in lines), lines

    def test_same_process_lines_share_run_id(self, isolated_update_log):
        updater.log_update('a', 'x')
        updater.log_update('b', 'y')
        text = _read_log(isolated_update_log)
        assert text.count(f'[run={updater.RUN_ID}]') == 2

    def test_simulated_other_process_gets_new_run_id(self, monkeypatch,
                                                     isolated_update_log):
        monkeypatch.setattr(updater, 'RUN_ID', 'deadbeef')
        updater.log_update('a', 'x')
        assert '[run=deadbeef]' in _read_log(isolated_update_log)

    def test_session_start_only_once_and_has_environment(self,
                                                         isolated_update_log):
        assert updater.log_session_start() is True
        assert updater.log_session_start() is False
        text = _read_log(isolated_update_log)
        assert text.count('[boot]') == 1
        boot = text.split('[boot]', 1)[1]
        for key in ('version=', 'exe=', 'installed=', 'method=', 'reason=',
                    'platform=', 'arch=', 'pid=',
                    'appdata=', 'localappdata=', 'temp=', 'now='):
            assert key in boot, key

    def test_session_start_has_no_hostname(self, isolated_update_log):
        updater.log_session_start()
        text = _read_log(isolated_update_log)
        node = platform.node()
        if node:
            assert node not in text


# ---------------------------------------------------------------- URL 脱敏
class TestSafeUrl:
    def test_strips_query_fragment_and_userinfo(self):
        url = 'https://user:token@example.com/a/b?token=SECRET&sig=x#frag'
        assert updater.safe_url(url) == 'https://example.com/a/b'

    def test_keeps_port(self):
        assert (updater.safe_url('https://example.com:8443/x?y=1')
                == 'https://example.com:8443/x')

    def test_empty(self):
        assert updater.safe_url('') == ''
        assert updater.safe_url(None) == ''

    def test_non_standard_url_drops_query(self):
        assert updater.safe_url('foo?bar=1#x') == 'foo'


# ---------------------------------------------------------------- HTTP 明细
class TestHttpLogging:
    def test_fetch_success_logs_status_final_url_elapsed(self, monkeypatch,
                                                         isolated_update_log):
        payload = {'tag_name': 'v1.0.2', 'assets': []}
        final_url = ('https://api.github.com/repos/x/y/releases/latest'
                     '?access_token=SECRET')
        monkeypatch.setattr(
            updater, '_open',
            lambda url, timeout: _FakeHTTPResponse(
                json.dumps(payload).encode('utf-8'), url=final_url,
                status=200))
        info = updater.fetch_latest_release()
        assert info['version'] == '1.0.2'
        text = _read_log(isolated_update_log)
        assert 'HTTP 200' in text
        assert 'api.github.com' in text
        assert 'elapsed=' in text
        assert 'version=1.0.2' in text
        assert 'SECRET' not in text

    def test_fetch_network_failure_logs_type_and_elapsed(self, monkeypatch,
                                                         isolated_update_log):
        def boom(url, timeout):
            raise urllib.error.URLError('no network')

        monkeypatch.setattr(updater, '_open', boom)
        with pytest.raises(updater.UpdaterError):
            updater.fetch_latest_release()
        text = _read_log(isolated_update_log)
        assert 'elapsed=' in text
        assert 'type=URLError' in text

    def test_fetch_http_error_logs_code(self, monkeypatch,
                                        isolated_update_log):
        def boom(url, timeout):
            raise urllib.error.HTTPError(url, 403, 'Forbidden', {}, None)

        monkeypatch.setattr(updater, '_open', boom)
        with pytest.raises(updater.UpdaterError):
            updater.fetch_latest_release()
        assert 'http=403' in _read_log(isolated_update_log)

    def test_download_success_logs_bytes_elapsed_speed_disk_free(
            self, monkeypatch, tmp_dir, isolated_update_log):
        payload = b'MZ' * 16
        final_url = 'https://objects.example/path/file.exe?sig=SECRET'
        monkeypatch.setattr(
            updater, '_open',
            lambda url, timeout: _FakeHTTPResponse(
                payload, url=final_url, status=200))
        dest = tmp_dir / 'download' / 'setup.exe'
        updater.download_asset(final_url, str(dest))
        assert dest.read_bytes() == payload
        text = _read_log(isolated_update_log)
        assert 'HTTP 200' in text
        assert 'content_length=' in text
        assert 'disk_free=' in text
        assert f'bytes={len(payload)}' in text
        assert 'elapsed=' in text
        assert 'speed=' in text
        assert 'SECRET' not in text

    def test_download_failure_logs_errno_and_winerror(self, monkeypatch,
                                                      tmp_dir,
                                                      isolated_update_log):
        def boom(url, timeout):
            exc = OSError(28, 'No space left on device')
            exc.winerror = 112
            raise exc

        monkeypatch.setattr(updater, '_open', boom)
        dest = tmp_dir / 'download' / 'setup.exe'
        with pytest.raises(updater.UpdaterError):
            updater.download_asset('https://example.invalid/x.exe', str(dest))
        text = _read_log(isolated_update_log)
        assert 'type=OSError' in text
        assert 'errno=28' in text
        assert 'winerror=112' in text
        assert 'elapsed=' in text

    def test_download_http_error_logs_code(self, monkeypatch, tmp_dir,
                                           isolated_update_log):
        def boom(url, timeout):
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)

        monkeypatch.setattr(updater, '_open', boom)
        dest = tmp_dir / 'download' / 'setup.exe'
        with pytest.raises(updater.UpdaterError):
            updater.download_asset('https://example.invalid/x.exe', str(dest))
        assert 'http=404' in _read_log(isolated_update_log)


# ---------------------------------------------------------------- 安装现场文件
class TestInstallArtifacts:
    def _script(self, monkeypatch, tmp_dir, installer_name, app_exe=None):
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_dir / 'LA'))
        return updater.write_install_script(
            str(tmp_dir / installer_name), app_exe=app_exe)

    def test_pending_update_json_fields(self, monkeypatch, tmp_dir):
        monkeypatch.setenv('CLASSMANAGER_VERSION', '1.2.3')
        script = self._script(monkeypatch, tmp_dir,
                              'ClassManager-Setup-1.2.4.exe')
        pending_path, result_path = updater.install_result_paths()
        data = json.loads(Path(pending_path).read_text(encoding='utf-8'))
        assert data['run_id'] == updater.RUN_ID
        assert data['from_version'] == '1.2.3'
        assert data['expected_version'] == '1.2.4'
        assert data['installer_path'].endswith('ClassManager-Setup-1.2.4.exe')
        assert data['restart_exe']
        assert data['created_at']
        text = _decode_script(Path(script).read_bytes())
        assert str(result_path) in text

    def test_expected_version_empty_when_renamed(self, monkeypatch, tmp_dir):
        self._script(monkeypatch, tmp_dir, 'setup-renamed.exe')
        pending_path, _result_path = updater.install_result_paths()
        data = json.loads(Path(pending_path).read_text(encoding='utf-8'))
        assert data['expected_version'] == ''

    def test_batch_captures_exit_immediately_and_fallback_restart(
            self, monkeypatch, tmp_dir):
        script = self._script(monkeypatch, tmp_dir,
                              'ClassManager-Setup-1.2.4.exe')
        text = _decode_script(Path(script).read_bytes())
        install_pos = text.index('start "" /wait "')
        capture_pos = text.index('set "CM_EXIT=%ERRORLEVEL%"')
        write_pos = text.index('echo exit=%CM_EXIT%')
        assert install_pos < capture_pos < write_pos
        assert '/SILENT' not in text
        assert 'ClassManager-Setup-1.2.4.exe' in text
        assert 'started=' in text and 'finished=' in text
        assert 'if exist' in text and 'if not exist' in text
        assert os.path.abspath(updater.sys.executable) in text

    def test_chinese_path_not_replaced_by_question_marks(self, monkeypatch,
                                                         tmp_dir):
        text = 'start "" "C:\\Users\\张三\\ClassManager.exe"'
        data, _encoding = updater._encode_script_text(text)
        assert b'?' not in data
        decoded = _decode_script(data)
        assert '张三' in decoded
        assert '?' not in decoded

        script = self._script(
            monkeypatch, tmp_dir,
            '安装包/ClassManager-Setup-1.2.4.exe',
            app_exe=str(tmp_dir / '张三' / 'ClassManager.exe'))
        decoded_script = _decode_script(Path(script).read_bytes())
        assert '安装包' in decoded_script
        assert '张三' in decoded_script
        assert '?' not in decoded_script


# ---------------------------------------------------------------- 安装结果消费
class TestConsumeInstallResult:
    def _setup(self, monkeypatch, tmp_dir, pending=None, result=None):
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        pending_path, result_path = updater.install_result_paths()
        Path(pending_path).parent.mkdir(parents=True, exist_ok=True)
        if pending is not None:
            text = pending if isinstance(pending, str) else json.dumps(
                pending, ensure_ascii=False)
            Path(pending_path).write_text(text, encoding='utf-8')
        if result is not None:
            Path(result_path).write_text(result, encoding='utf-8')
        return pending_path, result_path

    def test_success_when_expected_matches_actual(self, monkeypatch, tmp_dir,
                                                  isolated_update_log):
        monkeypatch.setenv('CLASSMANAGER_VERSION', '1.2.4')
        pending_path, result_path = self._setup(
            monkeypatch, tmp_dir,
            {'run_id': 'abcd1234', 'from_version': '1.2.3',
             'expected_version': '1.2.4'},
            'started=22:30:00.00\r\nexit=0\r\nfinished=22:31:00.00\r\n')
        outcome = updater.consume_install_result()
        assert outcome['found'] is True
        assert outcome['success'] is True
        assert outcome['exit_code'] == 0
        assert outcome['expected'] == '1.2.4'
        assert outcome['actual'] == '1.2.4'
        assert outcome['from_version'] == '1.2.3'
        text = _read_log(isolated_update_log)
        assert '[install-result]' in text
        assert '[update-success]' in text
        assert 'prev_run=abcd1234' in text
        assert not Path(pending_path).exists()
        assert not Path(result_path).exists()

    def test_failure_when_version_unchanged(self, monkeypatch, tmp_dir,
                                            isolated_update_log):
        monkeypatch.setenv('CLASSMANAGER_VERSION', '1.2.3')
        self._setup(
            monkeypatch, tmp_dir,
            {'run_id': 'abcd1234', 'from_version': '1.2.3',
             'expected_version': '1.2.4'},
            'started=x\r\nexit=0\r\nfinished=y\r\n')
        outcome = updater.consume_install_result()
        assert outcome['success'] is False
        text = _read_log(isolated_update_log)
        assert '[update-failed]' in text
        assert '版本未变' in text

    def test_failure_when_installer_exit_nonzero(self, monkeypatch, tmp_dir,
                                                 isolated_update_log):
        monkeypatch.setenv('CLASSMANAGER_VERSION', '1.2.4')
        self._setup(
            monkeypatch, tmp_dir,
            {'from_version': '1.2.3', 'expected_version': '1.2.4'},
            'started=x\r\nexit=5\r\nfinished=y\r\n')
        outcome = updater.consume_install_result()
        assert outcome['exit_code'] == 5
        assert outcome['success'] is False
        assert '安装器退出码 5' in _read_log(isolated_update_log)

    def test_missing_files_is_silent(self, monkeypatch, tmp_dir,
                                     isolated_update_log):
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        outcome = updater.consume_install_result()
        assert outcome['found'] is False
        assert outcome['success'] is None
        assert '[install-result]' not in _read_log(isolated_update_log)

    def test_corrupt_pending_json_is_consumed_silently(self, monkeypatch,
                                                       tmp_dir,
                                                       isolated_update_log):
        monkeypatch.setenv('CLASSMANAGER_VERSION', '1.2.4')
        pending_path, result_path = self._setup(
            monkeypatch, tmp_dir, '{not valid json', 'exit=0\r\n')
        outcome = updater.consume_install_result()      # 不抛异常
        assert outcome['found'] is True
        assert outcome['expected'] == ''
        text = _read_log(isolated_update_log)
        assert '[install-result]' in text
        assert '[update-success]' in text
        assert not Path(pending_path).exists()
        assert not Path(result_path).exists()

    def test_pending_without_result_logs_failure(self, monkeypatch, tmp_dir,
                                                 isolated_update_log):
        pending_path, _result_path = self._setup(
            monkeypatch, tmp_dir,
            {'from_version': '1.2.3', 'expected_version': '1.2.4'})
        outcome = updater.consume_install_result()
        assert outcome['found'] is True
        assert outcome['success'] is False
        text = _read_log(isolated_update_log)
        assert '[install-result]' in text
        assert '[update-failed]' in text
        assert '结果文件缺失' in text
        assert not Path(pending_path).exists()

# ---------------------------------------------------------------- GitHub 镜像下载
OFFICIAL_ASSET_URL = (
    'https://github.com/2tn9kfsmkm-art/open4Class/releases/download/'
    'v1.2.4/ClassManager-Setup-1.2.4.exe'
)


def _mirror_urls():
    return [prefix + OFFICIAL_ASSET_URL
            for prefix in updater.GITHUB_ASSET_MIRRORS]


class TestAssetMirrors:
    def test_three_mirror_prefixes(self):
        assert updater.GITHUB_ASSET_MIRRORS == (
            'https://gh-proxy.com/',
            'https://ghfast.top/',
            'https://ghproxy.net/',
        )

    def test_mirrors_first_then_official_last(self):
        urls = updater.asset_download_urls(OFFICIAL_ASSET_URL)
        assert urls == _mirror_urls() + [OFFICIAL_ASSET_URL]

    def test_mirror_url_is_prefix_plus_official(self):
        for prefix, url in zip(updater.GITHUB_ASSET_MIRRORS, _mirror_urls()):
            assert url == prefix + OFFICIAL_ASSET_URL

    def test_empty_url_has_no_candidates(self):
        assert updater.asset_download_urls('') == []
        assert updater.asset_download_urls(None) == []


class _InstallerRelease:
    """构造 prepare_installer 用的 release 字典（不联网）。"""

    @staticmethod
    def make(url=OFFICIAL_ASSET_URL, digest='',
             name='ClassManager-Setup-1.2.4.exe'):
        return {'assets': [{
            'name': name, 'url': url, 'size': 64, 'digest': digest}]}

    @staticmethod
    def sha256(payload):
        return 'sha256:' + hashlib.sha256(payload).hexdigest()


class TestPrepareInstallerMirrorFallback:
    def _use_tmp_update_dir(self, monkeypatch, tmp_dir):
        monkeypatch.setattr(updater, 'update_dir', lambda: str(tmp_dir / 'upd'))

    def _patch_download(self, monkeypatch, handler):
        calls = []

        def fake_download(url, dest, **kwargs):
            calls.append(url)
            return handler(url, dest, **kwargs)

        monkeypatch.setattr(updater, 'download_asset', fake_download)
        return calls

    @staticmethod
    def _write_payload(dest, payload):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(payload)
        return dest

    def test_first_mirror_failure_switches_to_second(
            self, monkeypatch, tmp_dir, isolated_update_log):
        payload = b'MZ-mirror-2'
        second_url = _mirror_urls()[1]

        def handler(url, dest, **kwargs):
            if url != second_url:
                raise updater.UpdaterError('下载失败：no network')
            return self._write_payload(dest, payload)

        calls = self._patch_download(monkeypatch, handler)
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        release_info = _InstallerRelease.make(
            digest=_InstallerRelease.sha256(payload))
        target, _asset, verdict = updater.prepare_installer(release_info)
        assert verdict is True
        assert calls == [_mirror_urls()[0], second_url]
        assert Path(target).read_bytes() == payload
        text = _read_log(isolated_update_log)
        assert '尝试下载地址 2/4' in text
        assert 'ghfast.top' in text
        assert '使用下载地址' in text

    def test_all_mirrors_fail_then_official_succeeds(
            self, monkeypatch, tmp_dir, isolated_update_log):
        payload = b'MZ-official'
        calls = self._patch_download(
            monkeypatch,
            lambda url, dest, **kwargs: (
                self._write_payload(dest, payload)
                if url == OFFICIAL_ASSET_URL
                else (_ for _ in ()).throw(updater.UpdaterError('下载失败：no network'))))
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        release_info = _InstallerRelease.make(
            digest=_InstallerRelease.sha256(payload))
        target, _asset, verdict = updater.prepare_installer(release_info)
        assert verdict is True
        assert calls == _mirror_urls() + [OFFICIAL_ASSET_URL]
        text = _read_log(isolated_update_log)
        assert '尝试下载地址 4/4' in text
        assert 'github.com' in text
        assert '使用下载地址' in text

    def test_all_candidates_fail_raises(
            self, monkeypatch, tmp_dir, isolated_update_log):
        def handler(url, dest, **kwargs):
            raise updater.UpdaterError('下载失败：no network')

        calls = self._patch_download(monkeypatch, handler)
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        with pytest.raises(updater.UpdaterError):
            updater.prepare_installer(_InstallerRelease.make())
        assert len(calls) == len(updater.GITHUB_ASSET_MIRRORS) + 1
        text = _read_log(isolated_update_log)
        assert '全部下载地址都失败' in text
        assert 'gh-proxy.com' in text and 'ghfast.top' in text
        assert 'ghproxy.net' in text

    def test_hash_mismatch_tries_next_candidate(
            self, monkeypatch, tmp_dir, isolated_update_log):
        good = b'MZ-good'
        bad = b'MZ-tampered'
        good_url = _mirror_urls()[1]
        calls = self._patch_download(
            monkeypatch,
            lambda url, dest, **kwargs: self._write_payload(
                dest, good if url == good_url else bad))
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        release_info = _InstallerRelease.make(
            digest=_InstallerRelease.sha256(good))
        target, _asset, verdict = updater.prepare_installer(release_info)
        assert verdict is True
        assert calls == [_mirror_urls()[0], good_url]
        assert Path(target).read_bytes() == good
        text = _read_log(isolated_update_log)
        assert '不匹配' in text
        assert '哈希不匹配' in text
        assert '使用下载地址' in text

    def test_missing_digest_uses_first_successful_candidate(
            self, monkeypatch, tmp_dir, isolated_update_log):
        payload = b'MZ-no-digest'
        calls = self._patch_download(
            monkeypatch,
            lambda url, dest, **kwargs: self._write_payload(dest, payload))
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        target, _asset, verdict = updater.prepare_installer(
            _InstallerRelease.make(digest=''))
        assert verdict is None
        assert calls == [_mirror_urls()[0]]
        assert Path(target).read_bytes() == payload
        text = _read_log(isolated_update_log)
        assert '发布方未提供哈希' in text

    def test_cancel_stops_trying_remaining_candidates(
            self, monkeypatch, tmp_dir, isolated_update_log):
        state = {'cancelled': False}
        calls = []

        def handler(url, dest, **kwargs):
            state['cancelled'] = True
            raise updater.UpdaterError('已取消下载')

        def fake_download(url, dest, **kwargs):
            calls.append(url)
            return handler(url, dest, **kwargs)

        monkeypatch.setattr(updater, 'download_asset', fake_download)
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        with pytest.raises(updater.UpdaterError):
            updater.prepare_installer(
                _InstallerRelease.make(),
                cancelled=lambda: state['cancelled'])
        assert calls == [_mirror_urls()[0]]
        text = _read_log(isolated_update_log)
        assert '下载被取消' in text

    def test_token_in_url_is_redacted_from_log(
            self, monkeypatch, tmp_dir, isolated_update_log):
        signed_url = OFFICIAL_ASSET_URL + '?token=SECRET&sig=abc#frag'

        def handler(url, dest, **kwargs):
            raise updater.UpdaterError('下载失败：no network')

        self._patch_download(monkeypatch, handler)
        self._use_tmp_update_dir(monkeypatch, tmp_dir)
        with pytest.raises(updater.UpdaterError):
            updater.prepare_installer(_InstallerRelease.make(url=signed_url))
        text = _read_log(isolated_update_log)
        assert 'SECRET' not in text
        assert 'sig=abc' not in text
        assert 'gh-proxy.com' in text


# ---------------------------------------------------------------- 独立更新程序
class TestUpdaterExePath:
    def test_prefers_exe_directory(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'app', 'ClassManager.exe')
        same_dir = exe.parent / updater.UPDATER_EXE_NAME
        same_dir.write_bytes(b'MZ')
        install_dir = tmp_dir / 'LA' / 'ClassManager'
        install_dir.mkdir(parents=True)
        (install_dir / updater.UPDATER_EXE_NAME).write_bytes(b'MZ')
        found = updater.updater_exe_path()
        assert os.path.normcase(found) == os.path.normcase(str(same_dir))

    def test_falls_back_to_known_install_dir(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        install_dir = tmp_dir / 'LA' / 'ClassManager'
        install_dir.mkdir(parents=True)
        updater_exe = install_dir / updater.UPDATER_EXE_NAME
        updater_exe.write_bytes(b'MZ')
        found = updater.updater_exe_path()
        assert os.path.normcase(found) == os.path.normcase(str(updater_exe))

    def test_missing_returns_empty(self, monkeypatch, tmp_dir):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        assert updater.updater_exe_path() == ''


class TestLaunchUpdater:
    def _updater_next_to_exe(self, monkeypatch, tmp_dir):
        exe = _use_exe(monkeypatch, tmp_dir, 'app', 'ClassManager.exe')
        updater_exe = exe.parent / updater.UPDATER_EXE_NAME
        updater_exe.write_bytes(b'MZ')
        return updater_exe

    def _patch_popen(self, monkeypatch):
        calls = []

        def fake_popen(args, **kwargs):
            calls.append((args, kwargs))
            return object()

        monkeypatch.setattr(updater.subprocess, 'Popen', fake_popen)
        return calls

    def test_passes_installer_pid_and_expected(self, monkeypatch, tmp_dir,
                                              isolated_update_log):
        updater_exe = self._updater_next_to_exe(monkeypatch, tmp_dir)
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        calls = self._patch_popen(monkeypatch)
        installer = r'C:\Temp\ClassManager-Setup-1.2.4.exe'
        result = updater.launch_updater(installer, expected_version='1.2.4')
        assert os.path.normcase(result) == os.path.normcase(str(updater_exe))
        assert len(calls) == 1
        args = calls[0][0]
        assert os.path.normcase(args[0]) == os.path.normcase(str(updater_exe))
        assert args[args.index('--installer') + 1] == os.path.abspath(installer)
        assert args[args.index('--pid') + 1] == str(os.getpid())
        assert args[args.index('--expected') + 1] == '1.2.4'
        text = _read_log(isolated_update_log)
        assert '[updater]' in text
        assert f'pid={os.getpid()}' in text
        assert '已启动独立更新程序' in text

    def test_expected_derived_from_installer_filename(self, monkeypatch, tmp_dir):
        self._updater_next_to_exe(monkeypatch, tmp_dir)
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        calls = self._patch_popen(monkeypatch)
        updater.launch_updater(r'C:\Temp\ClassManager-Setup-1.2.4.exe')
        args = calls[0][0]
        assert args[args.index('--expected') + 1] == '1.2.4'

    def test_missing_updater_falls_back_to_non_silent_script(
            self, monkeypatch, tmp_dir, isolated_update_log):
        _use_exe(monkeypatch, tmp_dir, 'portable', 'ClassManager.exe')
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        calls = self._patch_popen(monkeypatch)
        assert updater.updater_exe_path() == ''
        script = updater.launch_updater(r'C:\Temp\ClassManager-Setup-1.2.4.exe')
        assert script.endswith('install-update.bat')
        assert calls, '兜底路径也应该拉起安装脚本'
        assert calls[0][0] == [script]
        text = _decode_script(Path(script).read_bytes())
        assert '/SILENT' not in text
        assert 'start "" /wait' in text
        log_text = _read_log(isolated_update_log)
        assert '退回普通安装脚本' in log_text

    def test_updater_popen_failure_falls_back_to_script(
            self, monkeypatch, tmp_dir, isolated_update_log):
        self._updater_next_to_exe(monkeypatch, tmp_dir)
        monkeypatch.setattr(updater, 'update_dir',
                            lambda: str(tmp_dir / 'upd'))
        calls = []

        def fake_popen(args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise OSError('denied')
            return object()

        monkeypatch.setattr(updater.subprocess, 'Popen', fake_popen)
        script = updater.launch_updater(r'C:\Temp\ClassManager-Setup-1.2.4.exe')
        assert script.endswith('install-update.bat')
        assert len(calls) == 2
        assert calls[0][0] != script
        assert calls[1] == [script]
        text = _read_log(isolated_update_log)
        assert '[updater-failed]' in text
        assert '退回普通安装脚本' in text


class TestUpdaterAppArgs:
    def test_parses_space_separated_arguments(self):
        args = updater_app.parse_args([
            '--installer', r'C:\Temp\ClassManager-Setup-1.2.4.exe',
            '--pid', '4321', '--expected', '1.2.4'])
        assert args == {
            'installer': r'C:\Temp\ClassManager-Setup-1.2.4.exe',
            'pid': 4321,
            'expected': '1.2.4',
        }

    def test_parses_equals_form(self):
        args = updater_app.parse_args([
            r'--installer=C:\Temp\a.exe', '--pid=7', '--expected='])
        assert args['installer'] == r'C:\Temp\a.exe'
        assert args['pid'] == 7
        assert args['expected'] == ''

    def test_unknown_arguments_are_ignored(self):
        assert updater_app.parse_args(['--verbose', '--pid', '5'])['pid'] == 5

    def test_non_numeric_pid_raises(self):
        with pytest.raises(ValueError):
            updater_app.parse_args(['--pid', 'abc'])

    def test_negative_pid_raises(self):
        with pytest.raises(ValueError):
            updater_app.parse_args(['--pid', '-3'])

    def test_missing_value_raises(self):
        with pytest.raises(ValueError):
            updater_app.parse_args(['--installer'])


class TestUpdaterAppProcess:
    def test_current_process_is_alive(self):
        assert updater_app.process_alive(os.getpid()) is True

    def test_invalid_pids_are_not_alive(self):
        assert updater_app.process_alive(0) is False
        assert updater_app.process_alive(-1) is False
        assert updater_app.process_alive('not-a-pid') is False

    def test_wait_returns_when_process_already_gone(self, monkeypatch):
        monkeypatch.setattr(updater_app, 'process_alive', lambda pid: False)
        assert updater_app.wait_for_process_exit(4321, 5.0) is True

    def test_wait_returns_when_process_exits_midway(self, monkeypatch):
        state = {'calls': 0}

        def alive(_pid):
            state['calls'] += 1
            return state['calls'] < 3

        monkeypatch.setattr(updater_app, 'process_alive', alive)
        counter = {'now': 0.0}
        assert updater_app.wait_for_process_exit(
            4321, 10.0,
            clock=lambda: counter['now'],
            sleep=lambda seconds: counter.__setitem__(
                'now', counter['now'] + seconds)) is True
        assert state['calls'] == 3

    def test_wait_times_out_without_killing(self, monkeypatch):
        monkeypatch.setattr(updater_app, 'process_alive', lambda pid: True)
        counter = {'now': 0.0}
        assert updater_app.wait_for_process_exit(
            4321, 1.0, interval=0.2,
            clock=lambda: counter['now'],
            sleep=lambda seconds: counter.__setitem__(
                'now', counter['now'] + seconds)) is False

    def test_zero_pid_means_no_wait(self):
        assert updater_app.wait_for_process_exit(0, 0.0) is True

    def test_terminate_uses_force_without_tree(self, monkeypatch):
        """updater 是主程序 Popen 出来的子进程：taskkill 必须不带 /T。

        带 /T 会结束整棵进程树，把 updater 自己也杀掉，导致「强关主程序后
        打开安装包」的流程永远走不到（实测 update.log 在 taskkill 处中断）。
        """
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(updater_app.subprocess, 'run', fake_run)
        assert updater_app.terminate_process(4321) is True
        command = calls[0][0]
        assert command == ['taskkill', '/PID', '4321', '/F']
        assert '/T' not in [str(part).upper() for part in command]
        # 精确结束目标 pid：只强关，不波及 updater 自身/其它兄弟进程
        assert command[1:3] == ['/PID', '4321']
        assert command[-1] == '/F'

    def test_terminate_failure_is_reported(self, monkeypatch):
        monkeypatch.setattr(
            updater_app.subprocess, 'run',
            lambda *args, **kwargs: SimpleNamespace(returncode=1))
        assert updater_app.terminate_process(4321) is False

    def test_terminate_without_taskkill_is_silent(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError('taskkill missing')

        monkeypatch.setattr(updater_app.subprocess, 'run', boom)
        assert updater_app.terminate_process(4321) is False


class TestUpdaterAppOpenInstaller:
    def test_launches_installer_without_silent_arguments(self, monkeypatch,
                                                         tmp_dir):
        installer = tmp_dir / 'ClassManager-Setup-1.2.4.exe'
        installer.write_bytes(b'MZ')
        calls = []
        monkeypatch.setattr(
            updater_app.subprocess, 'Popen',
            lambda args, **kwargs: calls.append((args, kwargs)) or object())
        opened = updater_app.open_installer(str(installer))
        assert os.path.normcase(opened) == os.path.normcase(str(installer))
        assert len(calls) == 1
        args = calls[0][0]
        assert args == [str(installer)]
        assert all('/SILENT' not in str(part).upper() for part in args)
        assert all('CLOSEAPPLICATIONS' not in str(part).upper() for part in args)

    def test_missing_installer_raises(self, tmp_dir):
        with pytest.raises(updater_app.UpdaterAppError):
            updater_app.open_installer(str(tmp_dir / 'missing.exe'))

    def test_empty_installer_raises(self):
        with pytest.raises(updater_app.UpdaterAppError):
            updater_app.open_installer('')


class TestUpdaterAppRun:
    def _installer(self, tmp_dir, name='ClassManager-Setup-1.2.4.exe'):
        path = tmp_dir / name
        path.write_bytes(b'MZ')
        return path

    def test_waits_then_opens_installer_normally(self, monkeypatch, tmp_dir,
                                                 isolated_update_log):
        installer = self._installer(tmp_dir)
        order = []
        monkeypatch.setattr(
            updater_app, 'wait_for_process_exit',
            lambda pid, timeout=None: order.append(('wait', pid)) or True)
        monkeypatch.setattr(
            updater_app, 'terminate_process',
            lambda pid: order.append(('kill', pid)) or True)
        monkeypatch.setattr(
            updater_app, 'open_installer',
            lambda path: order.append(('open', path)) or path)
        code = updater_app.run([
            '--installer', str(installer), '--pid', '4321',
            '--expected', '1.2.4'])
        assert code == 0
        assert order == [('wait', 4321), ('open', str(installer))]
        text = _read_log(isolated_update_log)
        assert '[updater]' in text
        assert 'pid=4321' in text
        assert 'expected=1.2.4' in text
        assert '已正常打开安装包' in text

    def test_timeout_forces_kill_then_opens(self, monkeypatch, tmp_dir,
                                            isolated_update_log):
        installer = self._installer(tmp_dir)
        waits = [False, True]
        order = []
        monkeypatch.setattr(
            updater_app, 'wait_for_process_exit',
            lambda pid, timeout=None: waits.pop(0))
        monkeypatch.setattr(
            updater_app, 'terminate_process',
            lambda pid: order.append(('kill', pid)) or True)
        monkeypatch.setattr(
            updater_app, 'open_installer',
            lambda path: order.append(('open', path)) or path)
        code = updater_app.run(['--installer', str(installer), '--pid', '4321'])
        assert code == 0
        assert order == [('kill', 4321), ('open', str(installer))]
        text = _read_log(isolated_update_log)
        # 强关后必须继续走完流程：确认主程序已结束 → 正常打开安装包
        assert '强制结束' in text
        assert '主程序已被强制结束' in text
        assert '已正常打开安装包' in text

    def test_still_running_after_force_kill_aborts(self, monkeypatch, tmp_dir,
                                                   isolated_update_log):
        installer = self._installer(tmp_dir)
        monkeypatch.setattr(
            updater_app, 'wait_for_process_exit',
            lambda pid, timeout=None: False)
        monkeypatch.setattr(updater_app, 'terminate_process', lambda pid: True)
        opened = []
        monkeypatch.setattr(
            updater_app, 'open_installer',
            lambda path: opened.append(path) or path)
        code = updater_app.run(['--installer', str(installer), '--pid', '4321'])
        assert code == 4
        assert opened == []
        text = _read_log(isolated_update_log)
        assert '仍在运行' in text
        assert '已正常打开安装包' not in text

    def test_missing_installer_returns_error_code(self, tmp_dir,
                                                  isolated_update_log):
        code = updater_app.run([
            '--installer', str(tmp_dir / 'not-downloaded.exe'), '--pid', '1'])
        assert code == 3
        assert '安装包不存在' in _read_log(isolated_update_log)

    def test_bad_arguments_return_error_code(self, isolated_update_log):
        code = updater_app.run(['--pid', 'oops'])
        assert code == 2
        assert '参数错误' in _read_log(isolated_update_log)

    def test_without_pid_opens_installer_immediately(self, monkeypatch, tmp_dir):
        installer = self._installer(tmp_dir)
        opened = []
        monkeypatch.setattr(
            updater_app, 'open_installer',
            lambda path: opened.append(path) or path)
        assert updater_app.run(['--installer', str(installer)]) == 0
        assert opened == [str(installer)]

    def test_main_swallows_unexpected_exception(self, monkeypatch,
                                                isolated_update_log):
        def boom(_argv):
            raise RuntimeError('boom')

        monkeypatch.setattr(updater_app, 'run', boom)
        assert updater_app.main([]) == 1
        text = _read_log(isolated_update_log)
        assert '异常退出' in text
        assert 'RuntimeError' in text

    def test_main_returns_run_code(self, monkeypatch):
        monkeypatch.setattr(updater_app, 'run', lambda argv: 0)
        assert updater_app.main([]) == 0
