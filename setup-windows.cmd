@echo off
setlocal
cd /d "%~dp0"
where py.exe >nul 2>&1
if errorlevel 1 (
    echo Install 64-bit Python 3.12 with the Python Launcher for Windows, then run this again.
    exit /b 1
)
py.exe -3.12 tools\setup_windows.py %*
exit /b %errorlevel%
