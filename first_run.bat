@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1

echo [BandoriBotV2] First-run setup
echo.
if exist ".venv\Scripts\python.exe" goto check_venv

rem Prefer the Windows Python launcher, then fall back to Python on PATH.
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 goto create_with_launcher
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 goto create_with_python
echo [ERROR] Python 3.12 or newer was not found.
echo Install Python from https://www.python.org/downloads/windows/
echo Enable the Python launcher or add Python to PATH, then run this file again.
goto failed

:create_with_launcher
echo [1/3] Creating .venv ...
py -3 -m venv ".venv"
if errorlevel 1 goto failed
goto check_venv

:create_with_python
echo [1/3] Creating .venv ...
python -m venv ".venv"
if errorlevel 1 goto failed

:check_venv
".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
if errorlevel 1 goto invalid_venv
echo [2/3] Installing project dependencies (internet access may be needed) ...
".venv\Scripts\python.exe" -m pip install -e .
if errorlevel 1 goto failed

echo.
echo [3/3] Starting WebUI at http://127.0.0.1:8765
echo Keep this window open. Press Ctrl+C to stop.
echo For later runs, you can use start.bat.
echo.
".venv\Scripts\python.exe" -m core.http %*
set "run_exit_code=%ERRORLEVEL%"
if not "%run_exit_code%"=="0" goto server_failed
popd
endlocal & exit /b 0

:invalid_venv
echo [ERROR] The existing .venv is invalid or uses Python older than 3.12.
echo Rename .venv and run this file again to create a new environment.
goto failed

:server_failed
echo [ERROR] Server exited with code %run_exit_code%.
pause
popd
endlocal & exit /b %run_exit_code%

:failed
echo.
echo [ERROR] Setup failed. Check the error above and run this file again.
pause
popd
endlocal & exit /b 1
