@echo off
REM ============================================================
REM  Nemo-Note setup launcher (Windows)
REM  Double-click this file to install everything.
REM ============================================================
setlocal
cd /d "%~dp0"

where powershell >nul 2>&1
if errorlevel 1 (
  echo [X] PowerShell was not found on this system.
  echo     PowerShell is included by default in Windows 10 and 11.
  echo.
  pause
  exit /b 1
)

if not exist "scripts\setup.ps1" (
  echo [X] scripts\setup.ps1 not found.
  echo     Please run this file from inside the Nemo-Note project folder.
  echo.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\setup.ps1" %*
set "RC=%ERRORLEVEL%"

echo.
pause
exit /b %RC%
