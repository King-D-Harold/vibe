@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title AIS Collector - keep this window open
python src\collector.py
pause
