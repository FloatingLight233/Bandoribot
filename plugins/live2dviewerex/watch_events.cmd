@echo off
"%~dp0..\..\.venv\Scripts\python.exe" "%~dp0watch_events.py" %*
if errorlevel 1 pause
