@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-PixCell.ps1" %*
echo.
pause
