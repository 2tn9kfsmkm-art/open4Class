"""打包脚本的编码约定。

`build.bat` 用 Windows PowerShell 5.1 执行 `build.ps1`。5.1 只有在文件带
UTF-8 BOM 时才按 UTF-8 读取，否则按系统 ANSI（简中为 GBK）解码 ——
中文字符会被解成乱码，甚至吃掉引号，报出

    Array index expression is missing or not valid.

（v1.0.2 打包时真踩过一次：`Write-Host "[build] ..."` 整行解析失败。）
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOM = b'\xef\xbb\xbf'


def _has_non_ascii(data: bytes) -> bool:
    return any(byte > 127 for byte in data)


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
