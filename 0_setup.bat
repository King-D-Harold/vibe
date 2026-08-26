@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
echo Installing dependencies...
python -m pip install -r requirements.txt
echo.
echo Done. Next: put your API key in config\.env, and vessels in config\fleet.csv
pause
