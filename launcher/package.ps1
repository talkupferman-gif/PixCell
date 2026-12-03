# Builds launcher\dist\PixCell-Windows.zip: PixCell.exe plus the installer and README.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$exe = "dist\PixCell.exe"
if (-not (Test-Path $exe) -or (Get-Item $exe).LastWriteTime -lt (Get-Item pixcell_launcher.py).LastWriteTime) {
    & .\build.ps1
}

$stage = "dist\package"
Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
New-Item -ItemType Directory $stage | Out-Null
Copy-Item $exe $stage
Copy-Item "package\*" $stage

$zip = "dist\PixCell-Windows.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "$stage\*" -DestinationPath $zip
Write-Host "Built $PSScriptRoot\$zip"
