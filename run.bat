@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Окружение .venv не найдено. Сначала запусти install.bat.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m app.main
