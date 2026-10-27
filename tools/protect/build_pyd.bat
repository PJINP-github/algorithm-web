@echo off
REM Compile .py to .pyd and verify import.
REM Usage: build_pyd.bat <file.py or dir> [--no-test] [--keep-py] [--quiet]
setlocal
cd /d "%~dp0"

if "%~1"=="" (
    echo Usage: build_pyd.bat ^<file.py or dir^> [--no-test] [--keep-py] [--quiet]
    pause
    exit /b 2
)

python "%~dp0build_pyd.py" %*
set EXITCODE=%ERRORLEVEL%
echo.
echo Exit code: %EXITCODE%
pause
endlocal
exit /b %EXITCODE%