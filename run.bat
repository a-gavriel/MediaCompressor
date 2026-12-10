@echo off
setlocal
cd /d "%~dp0app"

where python >nul 2>nul
if errorlevel 1 goto nopython

if not exist .venv\Scripts\python.exe (
    echo Setting up for the first time, this can take a minute...
    python -m venv .venv
    if errorlevel 1 goto fail
)

.venv\Scripts\python -m pip install --quiet -r requirements.txt
if errorlevel 1 goto fail

.venv\Scripts\python main.py %*
if errorlevel 1 goto fail
exit /b 0

:nopython
echo Python was not found.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
exit /b 1

:fail
echo.
echo Something went wrong. Details may be in app\log.txt
pause
exit /b 1
