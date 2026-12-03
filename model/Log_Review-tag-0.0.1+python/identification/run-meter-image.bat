@echo off
chcp 65001 >nul
cd /d "%~dp0"

REM 检查 Python 是否可用
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装并配置环境变量。
    pause
    exit /b 1
)

REM 检查日志文件是否存在
if not exist "points-log.txt" (
    echo [错误] 找不到 points-log.txt，请将其放在本脚本同目录下。
    pause
    exit /b 1
)

REM 运行 Python 脚本
python plot_meter_image.py points-log.txt

echo.
echo 脚本执行完毕。
pause