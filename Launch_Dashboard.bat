@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Failed to create .venv. Make sure Python 3.10+ is installed and on PATH.
        pause
        exit /b 1
    )
    echo Installing dependencies into .venv...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    ".venv\Scripts\python.exe" -m playwright install chromium
) else (
    ".venv\Scripts\python.exe" -c "import fastapi, uvicorn, playwright, openpyxl, bs4, httpx" >nul 2>&1
    if errorlevel 1 (
        echo Syncing missing dependencies in .venv...
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    )
)

call ".venv\Scripts\activate.bat"

if "%HOST%"=="" set "HOST=127.0.0.1"
if "%PORT%"=="" set "PORT=8000"

echo Starting India Job Hunting Agent Dashboard at http://127.0.0.1:%PORT% ...
start "" "http://127.0.0.1:%PORT%"
".venv\Scripts\python.exe" -m uvicorn src.web_app:app --host %HOST% --port %PORT%
if errorlevel 1 (
    echo.
    echo Server stopped with an error.
)
pause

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
