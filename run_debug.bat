@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Окружение .venv не найдено. Сначала запусти install.bat.
    pause
    exit /b 1
)
set "TRANSCRIBER_DEBUG=1"
".venv\Scripts\python.exe" -m app.main
pause
