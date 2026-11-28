@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment and installing dependencies...
    python -m venv .venv
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

echo Running India Job Hunting Agent...
".venv\Scripts\python.exe" scripts\run_headless.py %*

if exist "output\latest_india_jobs.xlsx" (
    echo Opening output folder with latest_india_jobs.xlsx...
    start "" "output"
)
pause
