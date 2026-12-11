@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.10 or newer from https://www.python.org/downloads/
  echo During installation, tick "Add Python to PATH".
  pause
  exit /b 1
)

echo Installing the pinned Playwright version...
py -m pip install --upgrade pip
if errorlevel 1 goto failed
py -m pip install playwright==1.65.3
if errorlevel 1 goto failed

echo Installing the Chromium browser...
py -m playwright install chromium
if errorlevel 1 goto failed

echo.
echo Starting the Acast login helper...
py save_acast_session.py
pause
exit /b 0

:failed
echo.
echo Setup failed. Check the error above and try again.
pause
exit /b 1
