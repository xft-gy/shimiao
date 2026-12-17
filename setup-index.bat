@echo off
cd /d "%~dp0"
python -B setup_index.py
if errorlevel 1 pause
