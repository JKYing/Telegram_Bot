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

schtasks /Create /TN "GetjobUSBotPager" /SC ONLOGON /RL LIMITED /F /TR "\"C:\Python312\python.exe\" \"D:\New project\telegram_pager_bot.py\""

if errorlevel 1 (
  echo Failed to register startup task.
  pause
  exit /b 1
)

echo Startup task created: GetjobUSBotPager
pause
