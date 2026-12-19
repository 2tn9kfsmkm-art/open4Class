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


# ---------------------------------------------------------------- 独立更新程序
# 方案 D：主程序退出后由独立的 ClassManagerUpdater.exe 正常打开安装包。
# 它必须由 build.ps1 编译并放进 build\main.dist，installer.iss 才会带上它。

def _build_ps1() -> str:
    return (ROOT / 'build.ps1').read_text(encoding='utf-8-sig')


def test_build_ps1_compiles_standalone_updater_exe():
    text = _build_ps1()
    assert 'updater_app.py' in text, 'build.ps1 必须编译独立更新程序 updater_app.py'
    assert 'ClassManagerUpdater.exe' in text
    assert '--onefile' in text, '更新程序应编成单文件，随主程序目录一起分发'
    assert '--windows-console-mode=disable' in text, '更新程序不允许弹黑框'
    assert '--windows-icon-from-ico' in text, '更新程序应有程序图标'


def test_build_ps1_builds_updater_after_main_program():
    text = _build_ps1()
    main_pos = text.find('"main.py"')
    updater_pos = text.find('updater_app.py')
    assert main_pos != -1 and updater_pos != -1
    assert main_pos < updater_pos, '必须先构建主程序，再构建 updater exe'


def test_build_ps1_copies_updater_into_main_dist():
    text = _build_ps1()
    # 目标目录必须是主程序构建产物目录：installer.iss 只收集 build\main.dist\*
    assert '$updaterDest = Join-Path $distDir "ClassManagerUpdater.exe"' in text
    copy_lines = [line.strip() for line in text.splitlines()
                  if line.strip().lower().startswith('copy-item')]
    assert copy_lines, 'build.ps1 必须把 updater exe 复制进 build\\main.dist'
    assert any('$updaterDest' in line for line in copy_lines), copy_lines
    assert '--output-dir=build\\updater' in text, (
        'updater 应输出到独立子目录，避免覆盖主程序 build 目录')


def test_updater_app_has_no_qt_dependency():
    source = (ROOT / 'updater_app.py').read_text(encoding='utf-8')
    assert 'PySide6' not in source
    assert 'PyQt' not in source
    assert 'import ctypes' in source, '更新程序用 ctypes 弹 Windows MessageBox'


def _ps_array_block(text: str, name: str) -> str:
    """取出 build.ps1 里 ``$name = @( ... )`` 的参数块。"""
    match = re.search(rf'\${re.escape(name)}\s*=\s*@\((.*?)\)', text, re.S)
    assert match, f'build.ps1 里找不到变量 {name} 的参数数组'
    return match.group(1)


def _ps_array_args(text: str, name: str) -> list[str]:
    """把参数块解析成参数列表（按逗号/换行拆分，忽略注释行）。"""
    lines = []
    for raw_line in _ps_array_block(text, name).splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        lines.append(line)
    args = []
    for token in ' '.join(lines).split(','):
        token = token.strip()
        if not token:
            continue
        if token.startswith('"') and token.endswith('"'):
            token = token[1:-1]
        args.append(token)
    return args


def test_updater_onefile_disables_zstd_compression():
    """Nuitka 4.3.5 onefile 的 zstd 压缩会报 Allocation error，改用无压缩。"""
    args = _ps_array_args(_build_ps1(), 'updaterNuitkaArgs')
    assert '--onefile' in args, 'updater 仍应是单文件 exe'
    assert '--onefile-no-compression' in args, (
        'Nuitka 4.3.5 的 onefile zstd 压缩在本机报 Allocation error，'
        'updater 必须加 --onefile-no-compression')
    assert args.index('--onefile') < args.index('--onefile-no-compression')


def test_updater_compression_workaround_is_documented():
    block = _ps_array_block(_build_ps1(), 'updaterNuitkaArgs')
    assert 'zstd' in block, '应在参数旁注释说明 zstd 压缩的问题'
    assert 'Allocation error' in block, '注释里应写明实际报错，方便后人判断能否移除'


def test_updater_other_build_flags_unchanged():
    args = _ps_array_args(_build_ps1(), 'updaterNuitkaArgs')
    for expected in ('updater_app.py', '--msvc=latest',
                     '--windows-console-mode=disable',
                     '--windows-icon-from-ico=resources\\icon.ico',
                     '--company-name=Shixi High School',
                     '--product-name=ClassManager Updater',
                     '--file-description=ClassManager Updater',
                     '--output-dir=build\\updater',
                     '--assume-yes-for-downloads',
                     '--remove-output'):
        assert expected in args, expected


def test_main_build_stays_standalone_without_onefile_flags():
    """主程序构建保持不变：仍是 standalone，不引入 onefile/压缩开关。"""
    args = _ps_array_args(_build_ps1(), 'nuitkaArgs')
    assert 'main.py' in args
    assert '--standalone' in args
    assert '--enable-plugin=pyside6' in args
    assert '--output-dir=build' in args
    assert '--onefile' not in args
    assert '--onefile-no-compression' not in args


# ---------------------------------------------------------------- GPL 许可证页
# 项目是 GPL-3.0-or-later：安装包必须展示许可证，用户接受后才能继续。

def _iss_setup_directives(text: str) -> dict:
    """把 installer.iss 的 [Setup] 段解析成 ``{指令: 值}``。"""
    directives = {}
    for line in _iss_section(text, 'Setup'):
        key, sep, value = line.partition('=')
        if sep:
            directives[key.strip()] = value.strip()
    return directives


def test_installer_requires_gpl_license_acceptance():
    directives = _iss_setup_directives(_iss_text())
    assert directives.get('LicenseFile') == 'LICENSE', (
        'installer.iss 的 [Setup] 必须写 LicenseFile=LICENSE，'
        'Inno 才会插入“必须接受 GPL 才能继续”的许可证页')
    # 相对路径：LICENSE 与 installer.iss 同级（Inno 按脚本所在目录解析）
    assert (ROOT / 'LICENSE').is_file(), 'LICENSE 文件缺失'


def test_license_file_is_gpl_v3():
    license_text = (ROOT / 'LICENSE').read_text(encoding='utf-8-sig')
    # GPL 全文的标题行是居中缩进的，去掉前导空白后以标准标题开头
    assert license_text.lstrip().startswith('GNU GENERAL PUBLIC LICENSE'), (
        'LICENSE 不是 GNU GPL 文本：安装包许可证页会显示错误内容')
    assert 'Version 3' in license_text[:200], 'LICENSE 应为 GPL v3 全文'
