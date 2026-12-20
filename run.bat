@echo off
REM ============================================================
REM  Nemo-Note launcher (Windows)
REM  Double-click this file to start the app.
REM  Keep this window open while using the app; closing it
REM  stops the local server.
REM ============================================================
setlocal
cd /d "%~dp0"

REM ------------------------------------------------------------
REM  Find Python. Prefer the virtual environments created by
REM  setup.bat. Error handling uses goto labels on purpose:
REM  parenthesized if-blocks with parentheses in echo text are
REM  a classic source of batch breakage on Windows.
REM ------------------------------------------------------------
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "nemo-note\Scripts\python.exe" set "PY=nemo-note\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"

if not defined PY goto :venv_missing
if not exist "scripts\run.py" goto :runpy_missing

REM Make sure the environment really works. A venv copied from
REM another computer, or whose base Python was removed or updated,
REM still "exists" but fails to start - give a clear remedy
REM instead of a raw interpreter error.
"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 goto :venv_broken

"%PY%" scripts\run.py
set "RC=%ERRORLEVEL%"

echo.
echo Server stopped (exit code %RC%).
pause
exit /b %RC%

:venv_missing
echo [X] Virtual environment not found.
echo     Run setup.bat first (double-click it), then run run.bat again.
echo.
pause
exit /b 1

:runpy_missing
echo [X] scripts\run.py not found.
echo     Please run this file from inside the Nemo-Note project folder.
echo.
pause
exit /b 1

:venv_broken
echo [X] The Python environment is broken or incomplete.
echo     It may have been copied from another computer, or its base
echo     Python was removed or updated.
echo     Delete the environment folder (.venv), then run setup.bat again.
echo.
pause
exit /b 1
