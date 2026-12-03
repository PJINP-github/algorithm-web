@echo off
cd /d "%~dp0"

:loop
cls
echo ==============================================
echo   codeLook.py
echo ==============================================
echo.

:: 检查并清空 segments 目录里的旧 txt
set "SEG_DIR=%~dp0segments"
if exist "%SEG_DIR%\*.txt" (
    echo [CLEAN] Found existing txt in segments, clearing...
    del /q "%SEG_DIR%\*.txt" >nul 2>nul
    if errorlevel 1 (
        echo [CLEAN] WARN: some files could not be deleted ^(in use?^)
    ) else (
        echo [CLEAN] Done.
    )
) else (
    echo [CLEAN] No existing txt segments, skip.
)
echo.

python codeLook.py %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo [OK] Snapshot generated.
    echo Output dir: tools\codeLook\segments\seg-*.txt
) else (
    echo [ERROR] Snapshot failed. Check the log above.
)

echo.
echo ==============================================
echo   Press ENTER to run again, or type Q to quit.
echo ==============================================
set "CHOICE="
set /p "CHOICE=^> "
if /i "%CHOICE%"=="Q" goto :eof
if /i "%CHOICE%"=="QUIT" goto :eof
goto loop