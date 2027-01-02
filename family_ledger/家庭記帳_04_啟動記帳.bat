@echo off
cd /d "%~dp0"

".venv\Scripts\python.exe" -c "import gspread, openpyxl" >nul 2>nul
if errorlevel 1 goto no_env

call ".venv\Scripts\activate.bat"
".venv\Scripts\python.exe" -X utf8 manage.py run
pause
exit /b

:no_env
python -X utf8 -m deploy.setup_env not-ready
if errorlevel 1 echo Environment is not ready. Run the setup .bat file in this folder first.
pause
exit /b 1
