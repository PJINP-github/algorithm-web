@echo off
chcp 65001 >nul
setlocal

echo [INFO] Rust Portal 临时目录清理
echo.

rem 1) 清系统临时目录
if exist "%TEMP%\algorithm-web" (
    rd /s /q "%TEMP%\algorithm-web" 2>nul
    if exist "%TEMP%\algorithm-web" (
        echo [WARN] 未能完全清理 %TEMP%\algorithm-web（可能被占用）
    ) else (
        echo [OK]   已清理 %TEMP%\algorithm-web
    )
) else (
    echo [SKIP] %TEMP%\algorithm-web 不存在
)

rem 2) 清项目内历史遗留的 .portal_tmp
set "PORTAL_ROOT=%~dp0..\.."
pushd "%PORTAL_ROOT%" 2>nul
if not errorlevel 1 (
    for /d /r "model" %%d in (.portal_tmp) do (
        rd /s /q "%%d" 2>nul
    )
    echo [OK]   已清理 model\**\.portal_tmp（若有残留）
    popd
)

echo.
echo [DONE] 清理完成
endlocal
