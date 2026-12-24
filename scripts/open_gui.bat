@echo off
cd /d "%~dp0.."
if not exist ".venv\Scripts\pythonw.exe" (
    echo Please run scripts\install.bat first.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -X utf8 -m app.main --gui
exit
