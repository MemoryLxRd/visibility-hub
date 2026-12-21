@echo off
cd /d "%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "dev\start_dev.ps1"
timeout /t 4 /nobreak >nul
start "" "http://127.0.0.1:3000"
