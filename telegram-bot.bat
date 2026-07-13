@echo off
call "%~dp0_ensure.bat" || exit /b 1
cd /d "%~dp0app"
echo Starting the Telegram control bot ...
call ".venv\Scripts\activate.bat"
python reply_bot.py
pause
