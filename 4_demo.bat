@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set FLEETBOARD_DEMO=1
set FLEETBOARD_DB=data\demo.db
set FLEETBOARD_FLEET=config\fleet.demo.csv
title Fleet Board - DEMO MODE
python src\seed_demo.py
start "" http://localhost:8080
python src\server.py --port 8080
pause
