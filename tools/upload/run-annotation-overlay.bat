@echo off
cd /d "%~dp0"
chcp 65001 >nul

echo ==============================================
echo   Annotation overlay patches (detail_*.zip only)
echo   1) patch-annotation-overlay.py
echo      draw small boxes / outer box / calib box,
echo      block review page until all boxes ready
echo   2) patch-overlay-label-index.py
echo      label format "N:state conf", base image fallback,
echo      main-image onerror fallback
echo   3) patch-overlay-item-idx.py
echo      N comes from detail.json result_items[].idx
echo      (NOT a render-time auto counter)
echo   4) patch-overlay-calib-conflict.py
echo      keep overlay image even when config enables
echo      Draw_a_calibration_box_in_OpenCV
echo   5) patch-overlay-image-mode.py
echo      Annotation_Image_Mode: default / overlay / plain
echo   6) patch-overlay-image-mode-coord.py
echo      keep calibration coords in original pixel space
echo      while the default base image is upscaled
echo   7) patch-overlay-warm-parallel.py
echo      4-thread pre-render (17s to 7s for 224 images)
echo   8) patch-gray-problem-image.py
echo      gray_problem_image: strictly black-and-white base images
echo      are judged "problem image" at once, sorted last,
echo      no ONNX inference, no box drawing
echo      (strict: any real color patch - yellow nameplate, red/amber
echo      lamp row, bright LCD - means a normal color photo, not gray)
echo      solid color blocks (red buttons, indicator lamps) are detected
echo      after eroding the red/green box lines, so a gray cabinet with
echo      red buttons stays a normal color photo
echo   9) patch-overlay-label-font.py
echo      label font size follows box width / image width,
echo      text anchored at the box top-right corner
echo  10) patch-overlay-mode-default-persist.py
echo      default main image = overlay (original + 3 boxes),
echo      user's mode choice survives state refresh
echo  11) patch-gray-algo-exclude.py
echo      gray_problem_image.include_algo_types (whitelist):
echo      only light_pgdzsd_mn / light_pgxzsd_mn get the gray
echo      check, every other algo type keeps the original flow
echo  12) patch-gray-exclude-reset.py
echo      tolerant list parsing (top-level ok), startup log of
echo      the effective lists, and release of auto-marked
echo      problem images for algo types outside the whitelist
echo ==============================================
echo.

echo STEP 1/24 : dry-run patch-annotation-overlay.py
echo ----------------------------------------------
python patch-annotation-overlay.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 2/24 : dry-run patch-overlay-label-index.py
echo ----------------------------------------------
python patch-overlay-label-index.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 3/24 : dry-run patch-overlay-item-idx.py
echo ----------------------------------------------
python patch-overlay-item-idx.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 4/24 : dry-run patch-overlay-calib-conflict.py
echo ----------------------------------------------
python patch-overlay-calib-conflict.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 5/24 : dry-run patch-overlay-image-mode.py
echo ----------------------------------------------
python patch-overlay-image-mode.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 6/24 : dry-run patch-overlay-image-mode-coord.py
echo ----------------------------------------------
python patch-overlay-image-mode-coord.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 7/24 : dry-run patch-overlay-warm-parallel.py
echo ----------------------------------------------
python patch-overlay-warm-parallel.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 8/24 : dry-run patch-gray-problem-image.py
echo ----------------------------------------------
python patch-gray-problem-image.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 9/24 : dry-run patch-overlay-label-font.py
echo ----------------------------------------------
python patch-overlay-label-font.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 10/24 : dry-run patch-overlay-mode-default-persist.py
echo ----------------------------------------------
python patch-overlay-mode-default-persist.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 11/24 : dry-run patch-gray-algo-exclude.py
echo ----------------------------------------------
python patch-gray-algo-exclude.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 12/24 : dry-run patch-gray-exclude-reset.py
echo ----------------------------------------------
python patch-gray-exclude-reset.py --dry-run
if errorlevel 1 goto fail

echo.
echo STEP 13/24 : apply patches (order matters, do not reshuffle)
echo ----------------------------------------------
set "CONFIRM="
set /p "CONFIRM=Press ENTER to apply, or type Q to quit: "
if /i "%CONFIRM%"=="Q" goto quit
if /i "%CONFIRM%"=="QUIT" goto quit

echo.
echo STEP 14/24 : patch-annotation-overlay.py
python patch-annotation-overlay.py
if errorlevel 1 goto fail

echo.
echo STEP 15/24 : patch-overlay-label-index.py
python patch-overlay-label-index.py
if errorlevel 1 goto fail

echo.
echo STEP 16/24 : patch-overlay-item-idx.py
python patch-overlay-item-idx.py
if errorlevel 1 goto fail

echo.
echo STEP 17/24 : patch-overlay-calib-conflict.py
python patch-overlay-calib-conflict.py
if errorlevel 1 goto fail

echo.
echo STEP 18/24 : patch-overlay-image-mode.py
python patch-overlay-image-mode.py
if errorlevel 1 goto fail

echo.
echo STEP 19/24 : coord + warm-parallel
python patch-overlay-image-mode-coord.py
if errorlevel 1 goto fail
python patch-overlay-warm-parallel.py
if errorlevel 1 goto fail

echo.
echo STEP 20/24 : patch-gray-problem-image.py
python patch-gray-problem-image.py
if errorlevel 1 goto fail

echo.
echo STEP 21/24 : patch-overlay-label-font.py
python patch-overlay-label-font.py
if errorlevel 1 goto fail

echo.
echo STEP 22/24 : patch-overlay-mode-default-persist.py
python patch-overlay-mode-default-persist.py
if errorlevel 1 goto fail

echo.
echo STEP 23/24 : patch-gray-algo-exclude.py
python patch-gray-algo-exclude.py
if errorlevel 1 goto fail

echo.
echo STEP 24/24 : patch-gray-exclude-reset.py
python patch-gray-exclude-reset.py
if errorlevel 1 goto fail

echo.
echo [OK] Patched. Backup dir: tools\upload\.backup-all-*
echo      Then restart the review tool and re-import the package.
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
