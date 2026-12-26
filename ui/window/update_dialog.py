"""「发现新版本」窗口，以及后台检查更新的小工具。

流程（方案 D，需要用户确认才会装）：
1. 后台查 GitHub Release → 有新版就打开本窗口
2. 用户点「下载并自动安装」→ 后台按镜像顺序下载 → 校验 SHA-256
3. 校验通过 → 拉起独立更新程序（ClassManagerUpdater.exe），由它等主程序
   退出后**正常打开安装包**（不再静默安装），随后程序退出

便携模式只提示安装目标；下载、校验和更新仍需用户确认。
"""

import threading

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox,
    QProgressBar, QPushButton, QTextBrowser, QVBoxLayout,
)

from core.release import human_size, releases_page_url
from services import updater


class UpdateChecker(QObject):
    """在子线程里查一次最新版本，结果通过信号回到界面线程。"""

    found = Signal(object, str)      # release_info, 当前版本
    failed = Signal(str)

    def __init__(self, parent=None, repo=None):
        super().__init__(parent)
        self._repo = repo
        self._thread = None

    def start(self, timeout=8.0):
        if self._thread is not None:
            return
        thread = threading.Thread(target=self._run, args=(timeout,), daemon=True)
        self._thread = thread
        thread.start()

    def _run(self, timeout):
        try:
            if self._repo:
                release = updater.fetch_latest_release(repo=self._repo, timeout=timeout)
            else:
                release = updater.fetch_latest_release(timeout=timeout)
        except Exception as e:                      # noqa: BLE001
            self._thread = None
            self.failed.emit(str(e))
            return
        current = updater.current_version()
        self._thread = None
        self.found.emit(release, current)


class _DownloadWorker(QObject):
    progress = Signal(int, int)
    finished = Signal(str, str, object)     # 路径, 资产名, 校验结果(True/None)
    failed = Signal(str)

    def __init__(self, release):
        super().__init__()
        self.release = release
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            path, asset, verdict = updater.prepare_installer(
                self.release,
                progress=lambda received, total: self.progress.emit(received, total),
                cancelled=lambda: self._cancelled,
            )
        except Exception as e:                      # noqa: BLE001
            self.failed.emit(str(e))
            return
        self.finished.emit(path, str(asset.get('name') or ''), verdict)


class UpdateDialog(QDialog):
    """版本说明 + 下载进度 + 安装按钮。"""

    def __init__(self, release, current, parent=None, can_auto_install=True):
        super().__init__(parent)
        self.release = release or {}
        self.current = current
        self.can_auto_install = can_auto_install
        self._worker = None
        self._thread = None
        self._installer_path = ''
        self._verdict = None

        self.setWindowTitle('发现新版本')
        self.setMinimumWidth(560)
        self._build_ui()
        self._fill()

    # ---------- 界面 ----------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        self.title_l = QLabel()
        self.title_l.setStyleSheet('font-size: 15pt; font-weight: bold;')
        layout.addWidget(self.title_l)

        self.sub_l = QLabel()
        self.sub_l.setStyleSheet('color: #666666;')
        layout.addWidget(self.sub_l)

        self.notes = QTextBrowser()
        self.notes.setMinimumHeight(180)
        self.notes.setOpenExternalLinks(True)
        layout.addWidget(self.notes, 1)

        self.status_l = QLabel('')
        self.status_l.setWordWrap(True)
        self.status_l.setStyleSheet('color: #666666;')
        layout.addWidget(self.status_l)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setVisible(False)
        layout.addWidget(self.bar)

        row = QHBoxLayout()
        row.addStretch(1)
        self.later_btn = QPushButton('稍后')
        self.page_btn = QPushButton('打开发布页')
        self.install_btn = QPushButton('下载并自动安装')
        self.install_btn.setProperty('primary', True)
        self.install_btn.setDefault(True)
        for btn in (self.later_btn, self.page_btn, self.install_btn):
            row.addWidget(btn)
        layout.addLayout(row)

        self.later_btn.clicked.connect(self.reject)
        self.page_btn.clicked.connect(self._open_page)
        self.install_btn.clicked.connect(self._start_download)

    def _fill(self):
        version = self.release.get('version') or '未知版本'
        self.title_l.setText(f'发现新版本 {version}')
        published = (self.release.get('published_at') or '')[:10]
        bits = [f'当前版本 {self.current}']
        if published:
            bits.append(f'发布于 {published}')
        self.sub_l.setText('　·　'.join(bits))

        body = (self.release.get('body') or '').strip()
        if body:
            self.notes.setMarkdown(body)
        else:
            self.notes.setPlainText('（这个版本没有写更新说明）')

        if not self.can_auto_install:
            self.status_l.setText(
                '自动安装会将程序安装到当前用户目录'
                '（%LOCALAPPDATA%\\ClassManager），不会原地修改当前便携文件。')
        else:
            asset = None
            assets = self.release.get('assets') or []
            for item in assets:
                if str(item.get('name', '')).lower().endswith('.exe'):
                    asset = item
                    break
            if asset:
                size = human_size(asset.get('size'))
                self.status_l.setText(
                    f'安装包 {asset.get("name")}（{size}），下载完成后会校验 SHA-256。')

    # ---------- 动作 ----------
    def _open_page(self):
        url = self.release.get('page_url') or releases_page_url()
        QDesktopServices.openUrl(QUrl(url))

    def _set_busy(self, busy):
        self.install_btn.setEnabled(not busy)
        self.page_btn.setEnabled(not busy)
        self.later_btn.setEnabled(not busy)
        self.bar.setVisible(busy)

    def _start_download(self):
        self._set_busy(True)
        self.status_l.setText('正在下载…')
        self.bar.setValue(0)

        self._worker = _DownloadWorker(self.release)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_downloaded)
        self._worker.failed.connect(self._on_failed)

        thread = threading.Thread(target=self._worker.run, daemon=True)
        self._thread = thread
        thread.start()

    def _on_progress(self, received, total):
        if total > 0:
            self.bar.setRange(0, 100)
            self.bar.setValue(int(received * 100 / total))
            self.status_l.setText(
                f'正在下载… {human_size(received)} / {human_size(total)}')
        else:
            self.bar.setRange(0, 0)
            self.status_l.setText(f'正在下载… {human_size(received)}')

    def _on_downloaded(self, path, asset_name, verdict):
        self._installer_path = path
        self._verdict = verdict
        self._set_busy(False)
        self.bar.setRange(0, 100)
        self.bar.setValue(100)

        if verdict is True:
            self.status_l.setText(f'校验通过：{asset_name}')
        elif verdict is None:
            self.status_l.setText(f'已下载：{asset_name}（发布方未提供哈希，跳过校验）')
            ans = QMessageBox.question(
                self, '确认安装',
                f'安装包 {asset_name} 没有可校验的哈希值。\n'
                '请确认它是从本项目的发布页下载的，是否继续安装？',
                QMessageBox.Yes | QMessageBox.No)
            if ans != QMessageBox.Yes:
                self.status_l.setText('已取消安装，安装包保留在临时目录。')
                return

        self._confirm_and_install(asset_name)

    def _confirm_and_install(self, asset_name):
        ans = QMessageBox.question(
            self, '开始安装',
            f'将退出程序，然后打开安装包 {asset_name} 的安装向导，'
            '请按提示完成安装。\n'
            '安装只覆盖程序目录，班级数据（%APPDATA%\\ClassManager）不受影响。',
            QMessageBox.Yes | QMessageBox.No)
        if ans != QMessageBox.Yes:
            self.status_l.setText('已取消安装，安装包保留在临时目录。')
            return
        try:
            updater.launch_updater(
                self._installer_path,
                expected_version=self.release.get('version'))
        except Exception as e:                      # noqa: BLE001
            hint = '可打开发布页手动下载。'
            self.status_l.setText(f'安装失败：{e}；{hint}')
            QMessageBox.warning(self, '安装失败', f'{e}\n{hint}')
            return
        self.status_l.setText('正在退出，更新程序会在程序退出后打开安装向导…')
        self.accept()
        QTimer.singleShot(150, self._quit_app)

    def _quit_app(self):
        parent = self.parent()
        quit_app = getattr(parent, 'quit_app', None)
        if callable(quit_app):
            quit_app()
        else:
            QApplication.quit()

    def _on_failed(self, message):
        self._set_busy(False)
        self.bar.setVisible(False)
        hint = '可打开发布页手动下载。'
        self.status_l.setText(f'下载失败：{message}；{hint}')
        QMessageBox.warning(self, '下载失败', f'{message}\n{hint}')
