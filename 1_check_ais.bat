@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
python src\check_ais.py --minutes %1
pause
