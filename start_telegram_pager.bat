@echo off
setlocal

set "PROJECT_ROOT=%~dp0"
cd /d "%PROJECT_ROOT%"

if not exist "%PROJECT_ROOT%launch_telegram_pager_hidden.vbs" (
  echo Hidden launcher not found.
  pause
  exit /b 1
)

wscript "%PROJECT_ROOT%launch_telegram_pager_hidden.vbs"
exit /b 0
