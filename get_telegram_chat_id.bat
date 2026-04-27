@echo off
setlocal

set "PROJECT_ROOT=%~dp0"
cd /d "%PROJECT_ROOT%"

where python >nul 2>nul
if errorlevel 1 (
  echo Python is not installed or not available in PATH.
  pause
  exit /b 1
)

echo Checking recent Telegram bot updates...
python "%PROJECT_ROOT%telegram_setup_helper.py" --mode updates

echo.
pause
