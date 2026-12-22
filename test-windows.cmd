@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup-windows.cmd first.
    exit /b 1
)
".venv\Scripts\python.exe" -m tools.run_browser_test %*
exit /b %errorlevel%
