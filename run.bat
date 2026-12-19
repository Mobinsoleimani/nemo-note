@echo off
REM ============================================================
REM  Nemo-Note launcher (Windows)
REM  Double-click this file to start the app.
REM  Keep this window open while using the app; closing it
REM  stops the local server.
REM ============================================================
setlocal
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "nemo-note\Scripts\python.exe" set "PY=nemo-note\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"

if not defined PY (
  echo [X] Virtual environment not found.
  echo     Run setup.bat first (double-click it), then run run.bat again.
  echo.
  pause
  exit /b 1
)

if not exist "scripts\run.py" (
  echo [X] scripts\run.py not found.
  echo     Please run this file from inside the Nemo-Note project folder.
  echo.
  pause
  exit /b 1
)

"%PY%" scripts\run.py
set "RC=%ERRORLEVEL%"

echo.
echo Server stopped (exit code %RC%).
pause
exit /b %RC%