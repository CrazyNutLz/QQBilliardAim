@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "QQBilliardAim_v16.exe" (
  start "" "%~dp0QQBilliardAim_v16.exe" --demo --auto-close 15000
  exit /b 0
)
python "%~dp0tools\live_overlay_app.py" --demo --auto-close 15000
