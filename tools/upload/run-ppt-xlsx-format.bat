@echo off
cd /d "%~dp0"
chcp 65001 >nul

echo ==============================================
echo   patch-ppt-xlsx-format.py
echo   1) prefer weekly work result-2.xlsx
echo   2) keep 85%% / 8 instead of 0.85 / 8.0
echo ==============================================
echo.
echo STEP 1/2 : dry-run (match check only)
echo ----------------------------------------------
python patch-ppt-xlsx-format.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 2/2 : apply patches
echo ----------------------------------------------
set "CONFIRM="
set /p "CONFIRM=Press ENTER to apply, or type Q to quit: "
if /i "%CONFIRM%"=="Q" goto quit
if /i "%CONFIRM%"=="QUIT" goto quit

python patch-ppt-xlsx-format.py
if errorlevel 1 goto fail

echo.
echo [OK] Patched. Backup dir: tools\upload\.backup-all-*
echo      Then run: model\Project_Closing_PPT-tag0.0.1+python\gen_ppt.bat
pause
exit /b 0

:fail
echo.
echo [ERROR] Patch failed. Read the messages above, do not edit sources by hand.
echo         Nothing is written unless every patch matched.
pause
exit /b 1

:quit
echo.
echo Cancelled.
pause
exit /b 0
