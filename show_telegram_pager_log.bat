@echo off
setlocal

set "PROJECT_ROOT=%~dp0"
set "LOG_FILE=%PROJECT_ROOT%logs\telegram_pager.log"

if not exist "%LOG_FILE%" (
  echo Log file not found yet: %LOG_FILE%
  pause
  exit /b 0
)

notepad "%LOG_FILE%"
