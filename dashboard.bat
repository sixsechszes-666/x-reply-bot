@echo off
call "%~dp0_ensure.bat" || exit /b 1
cd /d "%~dp0app"
echo Starting the dashboard at http://127.0.0.1:8766 ...
call ".venv\Scripts\activate.bat"
python dashboard.py
pause
