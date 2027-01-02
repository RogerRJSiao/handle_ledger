@echo off
cd /d "%~dp0"

".venv\Scripts\python.exe" -c "" >nul 2>nul
if errorlevel 1 goto no_env

".venv\Scripts\python.exe" -X utf8 -m deploy.deploy_guide
pause
exit /b

:no_env
python -X utf8 -m deploy.setup_env not-ready
if errorlevel 1 echo Environment is not ready. Run the setup .bat file in this folder first.
pause
exit /b 1
