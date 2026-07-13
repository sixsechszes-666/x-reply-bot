@echo off
setlocal
rem Runs INSIDE Windows Sandbox at logon (launched by sandbox_test.wsb).
rem Copies the read-only mapped source to a writable folder - EXCLUDING the
rem host's .venv / node_modules / profiles so this is a true clean first-run
rem install test - then runs install.bat.
set "SRC=C:\bot-src"
set "DST=%USERPROFILE%\Desktop\x-reply-bot"

rem --- networking ---------------------------------------------------------
rem Routes the sandbox through host Clash (enable "Allow LAN", listen 0.0.0.0:7897).
rem PROXY is baked in: blank = auto-detect host IP (sandbox default gateway):7897.
rem   * Using TUN / direct internet?  set "PROXY=none"  to skip the proxy.
rem   * Fixed proxy?                   set "PROXY=http://1.2.3.4:7897"
set "PROXY="

if /i "%PROXY%"=="none" (echo Networking: direct / TUN - no proxy. & goto :net_done)
if not "%PROXY%"=="" goto :net_apply
for /f "usebackq delims=" %%g in (`powershell -NoProfile -Command "$g=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0')[0].NextHop; if($g){'http://'+$g+':7897'}"`) do set "PROXY=%%g"
:net_apply
set "HTTPS_PROXY=%PROXY%"
set "HTTP_PROXY=%PROXY%"
echo Networking: proxy %PROXY%
:net_done

echo.
echo === copying project (excluding heavy/host-specific dirs) ===
robocopy "%SRC%" "%DST%" /E /NFL /NDL /NJH /NJS /R:1 /W:1 ^
  /XD ".venv" "node_modules" "profiles" ".git" "__pycache__" ^
  /XF ".setup_ok" >nul

cd /d "%DST%"
echo === setup (auto-installs Python, Node, deps, browser) ===
call "%DST%\_ensure.bat" -Force
if errorlevel 1 goto :eof

echo.
echo === install done - launch the bot now? ===
call "%DST%\sandbox_run.cmd"
