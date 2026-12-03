@echo off
setlocal
cd /d "%~dp0"
python portal_entry.py %*
endlocal
