@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  .venv\Scripts\python.exe -B setup_search.py %*
) else (
  python -B setup_search.py %*
)
if errorlevel 1 (
  pause
  exit /b 1
)
