@echo off
REM Double-click to run the app on this computer.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Creating Python environment...
  python -m venv .venv
  if errorlevel 1 (
    echo Python was not found. Install it from python.org and tick "Add Python to PATH".
    pause
    exit /b 1
  )
)
echo Installing packages...
.venv\Scripts\python.exe -m pip install -q -r requirements.txt
if "%F2E_API_KEY%"=="" set F2E_API_KEY=local-dev-only-please-change
echo.
echo App key: %F2E_API_KEY%
echo Opening http://127.0.0.1:8000/  (keep this window open; close it to stop the app)
start "" cmd /c "timeout /t 4 >nul & start http://127.0.0.1:8000/"
.venv\Scripts\python.exe -m uvicorn backend.api.main:app --port 8000
pause
