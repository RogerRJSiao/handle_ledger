@echo off
cd /d "%~dp0"

python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>nul
if errorlevel 1 goto no_python

python -X utf8 -m deploy.setup_env
pause
exit /b

:no_python
echo Python 3.9 or later was not found.
echo Install it from https://www.python.org/downloads/ and check "Add python.exe to PATH".
pause
exit /b 1
