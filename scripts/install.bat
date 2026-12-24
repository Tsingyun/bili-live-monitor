@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ============================================
echo   Bili Live Monitor - First-time Setup
echo ============================================
echo.
python -V >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.10+ is not installed or not in PATH.
    echo Please install Python from https://www.python.org/downloads/
    echo and remember to check "Add python.exe to PATH".
    pause
    exit /b 1
)
python -X utf8 manage.py install
echo.
echo Setup finished. You can now close this window.
echo A desktop shortcut "B站直播监控助手" has been created.
pause
