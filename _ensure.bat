@echo off
rem Runs the self-healing environment setup. Called by every launcher so a fresh
rem machine auto-installs all dependencies on the first launch. Fast no-op once
rem everything is present (see app\.setup_ok).

:run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
if errorlevel 1 (
  echo.
  echo [X] Environment setup failed - see the messages above.
  pause
  exit /b 1
)
exit /b 0
