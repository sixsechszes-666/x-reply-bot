@echo off
rem Runs the self-healing environment setup. Called by every launcher so a fresh
rem machine auto-installs all dependencies on the first launch. Fast no-op once
rem everything is present (see app\.setup_ok).

rem --- Windows Sandbox proxy auto-route -----------------------------------
rem Inside Windows Sandbox (user WDAGUtilityAccount) the host Clash is NOT
rem reachable as 127.0.0.1, so the bot's PROXY (from .env) fails. Point PROXY +
rem HTTPS_PROXY at the host (the sandbox's default gateway) so EVERY launch path
rem works, unless the caller already set a proxy (e.g. sandbox_run.cmd).
if /i not "%USERNAME%"=="WDAGUtilityAccount" goto :run
if defined PROXY goto :run
for /f "usebackq delims=" %%g in (`powershell -NoProfile -Command "$g=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0')[0].NextHop; if($g){'http://'+$g+':7897'}"`) do set "PROXY=%%g"
if not defined PROXY goto :run
set "HTTPS_PROXY=%PROXY%"
set "HTTP_PROXY=%PROXY%"
echo [sandbox] routing through host proxy %PROXY%

:run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
if errorlevel 1 (
  echo.
  echo [X] Environment setup failed - see the messages above.
  pause
  exit /b 1
)
exit /b 0
