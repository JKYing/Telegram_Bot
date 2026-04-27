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

if not exist "%PROJECT_ROOT%output" mkdir "%PROJECT_ROOT%output"

echo Ensuring Telegram pager bot is running...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*telegram_pager_bot.py*' }; if (-not $p) { Start-Process -WindowStyle Minimized -FilePath python -ArgumentList 'telegram_pager_bot.py' -WorkingDirectory '%PROJECT_ROOT%' }"

echo Running LinkedIn jobs scraper...
python "%PROJECT_ROOT%linkedin_jobs_scraper.py" --output-dir "%PROJECT_ROOT%output"

if errorlevel 1 (
  echo.
  echo Run failed. Please review the error details above.
  pause
  exit /b 1
)

echo.
echo Run completed. Results are saved in the output folder.
pause
