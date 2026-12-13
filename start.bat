@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [BandoriBotV2] Python virtual environment was not found.
    echo Expected: %~dp0.venv\Scripts\python.exe
    echo.
    echo Create it with:
    echo   python -m venv .venv
    echo   .venv\Scripts\python.exe -m pip install -e ".[test]"
    echo.
    pause
    exit /b 1
)

echo [BandoriBotV2] Starting WebUI at http://127.0.0.1:8765
echo Press Ctrl+C to stop the server.
echo.

".venv\Scripts\python.exe" -m core.http %*
set "exit_code=%ERRORLEVEL%"

if not "%exit_code%"=="0" (
    echo.
    echo [BandoriBotV2] Server exited with code %exit_code%.
    pause
)

endlocal & exit /b %exit_code%
