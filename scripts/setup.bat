@echo off
REM Nemo-Note setup launcher (Windows) - same as the setup.bat in the project folder.
setlocal
cd /d "%~dp0.."

where powershell >nul 2>&1
if errorlevel 1 (
  echo [X] PowerShell was not found on this system.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\setup.ps1" %*
set "RC=%ERRORLEVEL%"

echo.
pause
exit /b %RC%
