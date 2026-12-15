# 打包为单文件 exe（输出 dist\MouseBatteryTray.exe）
# 依赖：python -m pip install pyinstaller
Set-Location (Split-Path -Parent $PSScriptRoot)
python -m PyInstaller --noconfirm --clean MouseBatteryTray.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 构建失败（退出码 $LASTEXITCODE），请确认已执行: python -m pip install pyinstaller"
}
Write-Host "构建完成: dist\MouseBatteryTray.exe"
