@echo off
setlocal
title Maildesk
cd /d "%~dp0"
if errorlevel 1 goto failed
if exist ".venv\Scripts\python.exe" goto dependencies

py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto fallback
py -3 -m venv .venv
if errorlevel 1 goto failed
goto dependencies

:fallback
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto missing
python -m venv .venv
if errorlevel 1 goto failed

:dependencies
".venv\Scripts\python.exe" -c "import flask, requests" >nul 2>&1
if not errorlevel 1 goto run
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed

:run
".venv\Scripts\python.exe" launch.py
if errorlevel 1 goto failed
exit /b 0

:missing
echo Install Python 3.10 or newer from https://www.python.org/downloads/

:failed
echo Maildesk could not start. See the message above or open README.txt.
pause
exit /b 1
