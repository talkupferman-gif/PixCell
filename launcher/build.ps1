# Builds launcher\dist\PixCell.exe and PixCellDevLauncher.exe (same binary; mode
# is chosen from the executable name). Backend stays on the cluster.
# Requires a Python install with tkinter. PyInstaller is installed if missing.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m pip install --quiet pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Could not install PyInstaller" }

$icon = @()
if (Test-Path "pixcell.ico") { $icon = @("--icon", "pixcell.ico") }

python -m PyInstaller --noconfirm --clean --onefile --noconsole --name PixCell @icon pixcell_launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Copy-Item -Force "dist\PixCell.exe" "dist\PixCellDevLauncher.exe"
Write-Host "Built $PSScriptRoot\dist\PixCell.exe"
Write-Host "Built $PSScriptRoot\dist\PixCellDevLauncher.exe"
