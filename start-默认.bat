@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo [BandoriBotV2] Run first_run.bat to install dependencies.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m core.launch --console --core-id default %*
set "rc=%ERRORLEVEL%"
if not "%rc%"=="0" (
    echo [BandoriBotV2] Launch failed, exit code %rc%.
)
if not defined BANDORI_NO_PAUSE pause
exit /b %rc%
