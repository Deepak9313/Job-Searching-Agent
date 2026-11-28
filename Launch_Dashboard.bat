@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment and installing dependencies...
    python -m venv .venv
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

echo Starting India Job Hunting Agent Dashboard at http://127.0.0.1:8000 ...
start "" "http://127.0.0.1:8000"
".venv\Scripts\uvicorn.exe" src.web_app:app --host 127.0.0.1 --port 8000
pause
