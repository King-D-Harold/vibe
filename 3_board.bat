@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title Fleet Board Server
start "" http://localhost:8080
python src\server.py --port 8080
pause
