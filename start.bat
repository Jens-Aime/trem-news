@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo Python fehlt. Installiere es von https://www.python.org/downloads/ und starte diese Datei noch einmal.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo Die Installation hat nicht geklappt. Pruef deine Internetverbindung.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m journal.server --open
if errorlevel 1 pause
