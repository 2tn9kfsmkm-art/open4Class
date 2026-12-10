"""打包脚本的编码约定。

`build.bat` 用 Windows PowerShell 5.1 执行 `build.ps1`。5.1 只有在文件带
UTF-8 BOM 时才按 UTF-8 读取，否则按系统 ANSI（简中为 GBK）解码 ——
中文字符会被解成乱码，甚至吃掉引号，报出

    Array index expression is missing or not valid.

（v1.0.2 打包时真踩过一次：`Write-Host "[build] ..."` 整行解析失败。）
"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
BOM = b'\xef\xbb\xbf'
APP_ID = '8F3A62C1-4B7E-4A55-9C2D-1A6B7E9F0C31'


def _has_non_ascii(data: bytes) -> bool:
    return any(byte > 127 for byte in data)


def _iss_text() -> str:
    return (ROOT / 'installer.iss').read_text(encoding='utf-8-sig')


def _iss_section(text: str, section: str) -> list[str]:
    """取出 .iss 里某个 [Section] 的行（忽略注释和空行）。"""
    current = None
    lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1].strip()
            continue
        if current == section and line and not line.startswith(';'):
            lines.append(line)
    return lines


def _iss_ini_entries(text: str) -> list[dict]:
    entries = []
    for line in _iss_section(text, 'INI'):
        entries.append(dict(re.findall(r'(\w+):\s*"([^"]*)"', line)))
    return entries


def test_build_ps1_is_utf8_with_bom():
    data = (ROOT / 'build.ps1').read_bytes()
    assert _has_non_ascii(data), 'build.ps1 不该退回纯 ASCII（说明内容被改动了）'
    assert data.startswith(BOM), (
        'build.ps1 含中文但没有 UTF-8 BOM：PowerShell 5.1 会按 GBK 解码并解析失败')


def test_all_powershell_scripts_with_non_ascii_have_bom():
    offenders = [
        path.name for path in ROOT.glob('*.ps1')
        if _has_non_ascii(path.read_bytes()) and not path.read_bytes().startswith(BOM)
    ]
    assert not offenders, f'这些脚本含非 ASCII 却缺少 BOM：{offenders}'


# ---------------------------------------------------------------- 安装标记
# 安装版判定依赖 installer.iss 在安装时写标记；便携包没有这些标记。

def test_installer_writes_install_marker_ini():
    entries = _iss_ini_entries(_iss_text())
    assert entries, 'installer.iss 缺少 [INI] 安装标记配置'
    for entry in entries:
        assert 'install-info.ini' in entry.get('Filename', ''), entry
        assert entry.get('Section') == 'ClassManager', entry

    keys = {entry.get('Key'): entry.get('String') for entry in entries}
    assert keys.get('marker') == '1'
    assert keys.get('app_id') == APP_ID
    assert '{app}' in keys.get('root', '')


def test_installer_writes_registry_marker():
    lines = _iss_section(_iss_text(), 'Registry')
    assert lines, 'installer.iss 缺少 [Registry] 安装标记配置'
    install_lines = [line for line in lines if 'InstallPath' in line]
    app_id_lines = [line for line in lines if 'AppId' in line]
    assert install_lines and app_id_lines
    for line in lines:
        assert 'HKCU' in line
        assert r'Software\ClassManager' in line
        assert 'uninsdeletekey' in line, f'卸载时应删除安装标记：{line}'
    assert '{app}' in install_lines[0]
    assert APP_ID in app_id_lines[0]


def test_install_marker_is_not_prebaked_into_portable_build():
    # build.ps1 负责生成便携包内容；install-info.ini 只能由安装器写。
    build_ps1 = (ROOT / 'build.ps1').read_text(encoding='utf-8-sig')
    assert 'install-info.ini' not in build_ps1
