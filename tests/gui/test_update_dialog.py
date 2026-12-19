"""更新窗口的双入口、失败提示与「不静默安装」的确认流程。

所有外部动作都替换为记录器：测试不联网、不创建或启动真实安装器，
也不读取真实用户目录。
"""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QDialog

from ui.window import update_dialog


@pytest.fixture
def release():
    return {
        'version': '9.9.9',
        'published_at': '2026-12-10T12:00:00Z',
        'body': '修复若干问题',
        'page_url': 'https://example.invalid/releases/9.9.9',
        'assets': [{
            'name': 'ClassManager-Setup-9.9.9.exe',
            'size': 2048,
        }],
    }


@pytest.fixture
def make_dialog(qtbot, release):
    def make(can_auto_install):
        dialog = update_dialog.UpdateDialog(
            release, '1.0.0', can_auto_install=can_auto_install)
        qtbot.addWidget(dialog)
        return dialog

    return make


@pytest.mark.parametrize('can_auto_install', [False, True])
def test_keeps_auto_install_and_release_page_entrances(
        make_dialog, release, monkeypatch, can_auto_install):
    opened = []
    monkeypatch.setattr(
        update_dialog.QDesktopServices, 'openUrl',
        lambda url: opened.append(url.toString()))

    dialog = make_dialog(can_auto_install)

    assert dialog.install_btn.text() == '下载并自动安装'
    assert dialog.install_btn.isEnabled()
    assert dialog.page_btn.text() == '打开发布页'
    assert dialog.page_btn.isEnabled()
    dialog.page_btn.click()
    assert opened == [release['page_url']]

    if can_auto_install:
        assert release['assets'][0]['name'] in dialog.status_l.text()


def test_portable_mode_explains_install_destination(make_dialog):
    dialog = make_dialog(can_auto_install=False)

    status = dialog.status_l.text()
    assert r'%LOCALAPPDATA%\ClassManager' in status
    assert '不会原地修改当前便携文件' in status
    assert '自动安装' in status


def test_portable_mode_primary_button_starts_download(
        make_dialog, monkeypatch):
    class WorkerStub(QObject):
        progress = Signal(int, int)
        finished = Signal(str, str, object)
        failed = Signal(str)

        instances = []

        def __init__(self, release):
            super().__init__()
            self.release = release
            self.run_calls = 0
            self.instances.append(self)

        def run(self):
            self.run_calls += 1

    class ImmediateThread:
        def __init__(self, target, daemon):
            self.target = target
            self.daemon = daemon
            self.started = False

        def start(self):
            self.started = True
            self.target()

    def unexpected_page_open(_url):
        raise AssertionError('自动安装按钮不应提前打开发布页')

    monkeypatch.setattr(update_dialog, '_DownloadWorker', WorkerStub)
    monkeypatch.setattr(
        update_dialog, 'threading', SimpleNamespace(Thread=ImmediateThread))
    monkeypatch.setattr(
        update_dialog.QDesktopServices, 'openUrl', unexpected_page_open)
    dialog = make_dialog(can_auto_install=False)

    dialog.install_btn.click()

    assert len(WorkerStub.instances) == 1
    worker = WorkerStub.instances[0]
    assert worker.release is dialog.release
    assert worker.run_calls == 1
    assert dialog._thread.started
    assert dialog._thread.daemon
    assert dialog.status_l.text() == '正在下载…'


def test_download_failure_keeps_manual_download_hint(make_dialog, monkeypatch):
    warnings = []

    class MessageBoxStub:
        @staticmethod
        def warning(*args):
            warnings.append(args)

    monkeypatch.setattr(update_dialog, 'QMessageBox', MessageBoxStub)
    dialog = make_dialog(can_auto_install=False)

    dialog._on_failed('网络中断')

    assert '下载失败：网络中断' in dialog.status_l.text()
    assert '可打开发布页手动下载' in dialog.status_l.text()
    assert not dialog.bar.isVisible()
    assert dialog.install_btn.isEnabled()
    assert dialog.page_btn.isEnabled()
    assert len(warnings) == 1
    assert warnings[0][1] == '下载失败'
    assert '网络中断' in warnings[0][2]
    assert '可打开发布页手动下载' in warnings[0][2]


def test_install_launch_failure_keeps_manual_download_hint(
        make_dialog, monkeypatch):
    warnings = []

    class MessageBoxStub:
        Yes = 1
        No = 0

        @classmethod
        def question(cls, *args):
            return cls.Yes

        @staticmethod
        def warning(*args):
            warnings.append(args)

    def fail_before_launch(_path, expected_version=None):
        raise OSError('无法启动更新程序')

    monkeypatch.setattr(update_dialog, 'QMessageBox', MessageBoxStub)
    monkeypatch.setattr(update_dialog.updater, 'launch_updater',
                        fail_before_launch)
    dialog = make_dialog(can_auto_install=True)
    dialog._installer_path = 'not-a-real-installer.exe'

    dialog._confirm_and_install('ClassManager-Setup-9.9.9.exe')

    assert '安装失败：无法启动更新程序' in dialog.status_l.text()
    assert '可打开发布页手动下载' in dialog.status_l.text()
    assert len(warnings) == 1
    assert warnings[0][1] == '安装失败'
    assert '可打开发布页手动下载' in warnings[0][2]


def test_confirm_and_install_launches_updater_not_silent_install(
        make_dialog, monkeypatch):
    """方案 D：确认后调 launch_updater（带期望版本），不再静默安装。"""
    questions = []
    launched = []
    timer = SimpleNamespace(calls=[])

    class MessageBoxStub:
        Yes = 1
        No = 0

        @classmethod
        def question(cls, *args):
            questions.append(args)
            return cls.Yes

        @staticmethod
        def warning(*args):
            raise AssertionError(f'不应出现失败提示：{args!r}')

    class TimerStub:
        def singleShot(self, *args):
            timer.calls.append(args)

    def fake_launch(path, expected_version=None):
        launched.append((path, expected_version))
        return 'ClassManagerUpdater.exe'

    monkeypatch.setattr(update_dialog, 'QMessageBox', MessageBoxStub)
    monkeypatch.setattr(update_dialog, 'QTimer', TimerStub())
    monkeypatch.setattr(update_dialog.updater, 'launch_updater', fake_launch)
    dialog = make_dialog(can_auto_install=True)
    dialog._installer_path = r'C:\Temp\ClassManager-Setup-9.9.9.exe'

    dialog._confirm_and_install('ClassManager-Setup-9.9.9.exe')

    assert launched == [
        (r'C:\Temp\ClassManager-Setup-9.9.9.exe', '9.9.9')]
    assert dialog.result() == QDialog.Accepted
    assert '正在退出' in dialog.status_l.text()
    assert timer.calls and timer.calls[0][0] == 150

    confirm_text = questions[0][2]
    assert '安装向导' in confirm_text
    assert '静默' not in confirm_text
