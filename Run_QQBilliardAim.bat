@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "QQBilliardAim_v16.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~dp0QQBilliardAim_v16.exe' -WorkingDirectory '%~dp0' -Verb RunAs"
  exit /b 0
)
echo [INFO] QQBilliardAim_v16.exe not found, launching Python source...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath 'python' -ArgumentList 'tools\live_overlay_app.py' -WorkingDirectory '%~dp0' -Verb RunAs"
exit /b 0
