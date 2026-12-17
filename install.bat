@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo === Установка Voice Transcriber ===
echo.

set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%LOCALAPPDATA%\uv;%PATH%"

where uv >nul 2>nul
if %errorlevel% neq 0 (
    echo Устанавливаю менеджер пакетов uv...
    powershell -NoProfile -ExecutionPolicy ByPass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; irm https://astral.sh/uv/install.ps1 | iex"
)

where uv >nul 2>nul
if %errorlevel% neq 0 (
    echo.
    echo Ошибка: не удалось установить uv. Проверь подключение к интернету и попробуй запустить install.bat еще раз.
    pause
    exit /b 1
)

echo Устанавливаю Python 3.12 и зависимости (первый раз займет ~1-2 минуты)...
set "UV_LINK_MODE=copy"
uv sync --python 3.12
if %errorlevel% neq 0 (
    echo.
    echo Ошибка установки. Проверь интернет и попробуй запустить install.bat еще раз.
    pause
    exit /b 1
)

echo.
echo Готово! Теперь запускай VoiceTranscriber.exe (его можно закрепить на панели задач).
pause
