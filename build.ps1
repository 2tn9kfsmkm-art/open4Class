# Build ClassManager with Nuitka (standalone).
# Usage:  .\build.ps1            -> version from latest git tag
#         .\build.ps1 0.40.0     -> explicit version

param([string]$Version = "", [string]$Compiler = "auto")

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if (-not $Version) {
    try {
        $tag = (git describe --tags --abbrev=0) 2>$null
        if ($tag) { $Version = $tag.TrimStart('v') }
    } catch { }
}
if (-not $Version) { $Version = "0.0.0" }
Write-Host "[build] version: $Version"

# Windows 版本资源只认数字：1.0.0-beta.1 -> 1.0.0.0
$numeric = [regex]::Match($Version, '^\d+(\.\d+){0,3}').Value
if (-not $numeric) { $numeric = "1.0.0" }
$parts = $numeric.Split('.')
while ($parts.Count -lt 4) { $parts += '0' }
$fileVersion = ($parts[0..3] -join '.')
Write-Host "[build] file-version: $fileVersion"

# 程序靠同目录的 version.txt 知道自己是几版（自动更新用）；随包一起分发
Set-Content -Path (Join-Path $PSScriptRoot 'version.txt') -Value $Version -Encoding ascii -NoNewline

$pyMinor = (& python -c "import sys; print(sys.version_info.minor)").Trim()
Write-Host "[build] python 3.$pyMinor"
if ($pyMinor -ge 13 -and $Compiler -eq "mingw") {
    Write-Host "[build] Python 3.$pyMinor 不支持 MinGW，忽略该选项"
}

if (Test-Path build) { Remove-Item build -Recurse -Force }

# Qt 自带翻译（让取色器等系统对话框显示中文）
$transDir = (& python -c "from PySide6.QtCore import QLibraryInfo; print(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))").Trim()
Write-Host "[build] Qt translations: $transDir"

$nuitkaArgs = @(
    "-m", "nuitka", "main.py",
    "--standalone",
    "--enable-plugin=pyside6",
    # 编译器：zig 在本机编译本工程会崩；Python 3.13 又不支持 mingw64，故默认 msvc
    "--msvc=latest"
    "--windows-console-mode=disable",
    "--windows-icon-from-ico=resources\icon.ico",
    "--company-name=Shixi High School",
    "--product-name=ClassManager",
    "--file-description=ClassManager",
    "--file-version=$fileVersion",
    "--product-version=$fileVersion",
    "--include-data-dir=stylesheet=stylesheet",
    "--include-data-dir=resources=resources",
    # SQL 迁移是运行时读取的外部文件，必须打进包
    "--include-data-dir=data\migrations=data\migrations",
    "--include-data-files=version.txt=version.txt",
    "--include-data-files=$transDir\qtbase_zh_CN.qm=translations/qtbase_zh_CN.qm",
    "--include-data-files=$transDir\qt_zh_CN.qm=translations/qt_zh_CN.qm",
    "--output-dir=build",
    "--assume-yes-for-downloads",
    "--nofollow-import-to=pytest",
    "--remove-output"
)

Write-Host "[build] compiling with MSVC (需要 VS 2022 Build Tools)..."
& python @nuitkaArgs
if ($LASTEXITCODE -ne 0) { Write-Host "[build] FAILED"; exit 1 }

$distDir = Join-Path $PSScriptRoot "build\main.dist"
$exe = Join-Path $distDir "ClassManager.exe"
if ((Test-Path (Join-Path $distDir "main.exe")) -and -not (Test-Path $exe)) {
    Rename-Item (Join-Path $distDir "main.exe") "ClassManager.exe"
}

# 独立更新程序：主程序退出后由它正常打开安装包（不静默）。
# 用 --onefile 编成单文件，再拷进 build\main.dist，installer.iss 的
# "build\main.dist\*" 就会把它一起打进安装包。
Write-Host "[build] compiling updater (ClassManagerUpdater.exe)..."
$updaterNuitkaArgs = @(
    "-m", "nuitka", "updater_app.py",
    # Nuitka 4.3.5 的 onefile 默认用 zstd 压缩，在本机报 "Allocation error"
    # （系统内存只用了约一半，不是内存耗尽）；--onefile-no-compression 实测
    # 可稳定产出约 22.9MB 的单文件 exe。体积大一点换打包成功率。
    "--onefile",
    "--onefile-no-compression",
    "--msvc=latest",
    "--windows-console-mode=disable",
    "--windows-icon-from-ico=resources\icon.ico",
    "--company-name=Shixi High School",
    "--product-name=ClassManager Updater",
    "--file-description=ClassManager Updater",
    "--file-version=$fileVersion",
    "--product-version=$fileVersion",
    "--output-dir=build\updater",
    "--assume-yes-for-downloads",
    "--nofollow-import-to=pytest",
    "--remove-output"
)
& python @updaterNuitkaArgs
if ($LASTEXITCODE -ne 0) { Write-Host "[build] updater FAILED"; exit 1 }

$updaterSrc = Join-Path $PSScriptRoot "build\updater\updater_app.exe"
if (-not (Test-Path $updaterSrc)) {
    Write-Host "[build] updater exe not found: $updaterSrc"
    exit 1
}
$updaterDest = Join-Path $distDir "ClassManagerUpdater.exe"
Copy-Item -Path $updaterSrc -Destination $updaterDest -Force

Write-Host "[build] done: $exe"
Write-Host "[build] updater: $updaterDest"
