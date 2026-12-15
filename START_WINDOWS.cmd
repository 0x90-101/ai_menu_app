@echo off
cd /d "%~dp0." || exit /b 1
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || goto failed
)
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto failed
.venv\Scripts\python.exe local_server.py
:failed
pause
