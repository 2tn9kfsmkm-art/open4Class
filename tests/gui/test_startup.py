"""在独立进程中验证真实启动入口，避免重复创建 QApplication。"""

import os
from pathlib import Path
import subprocess
import sys


def test_startup_reaches_first_run_wizard(tmp_path):
    script = """
import main

main._acquire_mutex = lambda: True
main.bootstrap.is_initialized = lambda: False
main.bootstrap.infer_legacy_state = lambda: False

def check_startup():
    app = main.QApplication.instance()
    assert not app.windowIcon().isNull()
    assert app.styleSheet()
    print('wizard reached')
    return False

main.SetupWizard.run = staticmethod(check_startup)
main.main()
"""
    result = subprocess.run(
        [sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, 'APPDATA': str(tmp_path), 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert b'wizard reached' in result.stdout
