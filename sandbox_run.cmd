@echo off
setlocal
cd /d "%~dp0"
rem Launch the bot INSIDE Windows Sandbox. Sets PROXY to the host Clash (reached
rem via the sandbox's default gateway) so the bot's X / Telegram / duck.ai traffic
rem works - the bot reads PROXY (trust_env=False), and a real PROXY env is NOT
rem overridden by .env, so the .env's 127.0.0.1 value is ignored here.
rem   * Using TUN / direct?  set "PROXY=none"  below.
rem   * Fixed proxy?         set "PROXY=http://1.2.3.4:7897"
set "PROXY="

if /i "%PROXY%"=="none" (set "PROXY=" & goto :run)
if not "%PROXY%"=="" goto :run
for /f "usebackq delims=" %%g in (`powershell -NoProfile -Command "$g=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0')[0].NextHop; if($g){'http://'+$g+':7897'}"`) do set "PROXY=%%g"
:run
if "%PROXY%"=="" (echo Bot networking: direct / TUN.) else (echo Bot proxy: %PROXY%)
echo.
echo ============================================
echo   Run which?
echo     [1] Telegram control bot   (telegram-bot.bat)
echo     [2] Web dashboard          (dashboard.bat)
echo ============================================
set "RUN="
set /p "RUN=Choose (1/2, Enter = cancel): "
if "%RUN%"=="1" (call "%~dp0telegram-bot.bat" & goto :eof)
if "%RUN%"=="2" (call "%~dp0dashboard.bat"     & goto :eof)
echo Cancelled.
