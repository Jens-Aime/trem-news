@echo off
cd /d "%~dp0"
if not exist .venv py -3 -m venv .venv || python -m venv .venv
.venv\Scripts\python -m pip install -q -r requirements.txt
if errorlevel 1 (pause & exit /b 1)
start "" /b cmd /c "timeout /t 3 >nul & start http://localhost:8501"
.venv\Scripts\python -m journal.server
pause
