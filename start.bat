@echo off
setlocal

cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
    echo uv is not installed or is not in PATH.
    echo Install uv first, then run this file again.
    echo.
    pause
    exit /b 1
)

echo Starting Meeting Transcriber...
uv sync
if errorlevel 1 (
    echo.
    echo Failed to install or update project dependencies.
    pause
    exit /b 1
)

uv run python main.py gui
if errorlevel 1 (
    echo.
    echo Meeting Transcriber stopped with an error.
    pause
    exit /b 1
)
