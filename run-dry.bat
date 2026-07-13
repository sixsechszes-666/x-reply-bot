@echo off
call "%~dp0_ensure.bat" || exit /b 1
cd /d "%~dp0app"
echo DRY-RUN: finds tweets and generates replies, posts nothing.
call ".venv\Scripts\activate.bat"
python run.py run
pause
