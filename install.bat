@echo off
title X Reply & Follow Bot - Installer
rem One-time setup is now handled by setup.ps1, which also runs automatically on
rem first launch. This just invokes it with -Force so everything is (re)checked.
call "%~dp0_ensure.bat" -Force
echo.
echo Next:  dashboard.bat  (web UI)   or   telegram-bot.bat  (Telegram)
pause
