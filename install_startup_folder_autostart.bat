@echo off
setlocal

set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "SOURCE_FILE=%~dp0launch_telegram_pager_hidden.vbs"
set "TARGET_FILE=%STARTUP_DIR%\GetjobUSBotPager.vbs"

if not exist "%SOURCE_FILE%" (
  echo Source file not found: %SOURCE_FILE%
  pause
  exit /b 1
)

copy /Y "%SOURCE_FILE%" "%TARGET_FILE%" >nul

if errorlevel 1 (
  echo Failed to copy startup launcher.
  pause
  exit /b 1
)

echo Startup launcher installed:
echo %TARGET_FILE%
pause
