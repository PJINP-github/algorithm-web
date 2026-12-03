@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
python sync_result2_to_sqlite.py %*
echo.
pause
