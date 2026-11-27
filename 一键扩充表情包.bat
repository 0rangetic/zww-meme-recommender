@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 张维为语录推荐器 - 一键扩充表情包

echo ==================================================
echo   张维为语录推荐器 - 在线一键扩充表情包 (OCR校验)
echo ==================================================
echo.

set "PY_CMD="
where python >nul 2>nul
if %errorlevel%==0 (
    python --version >nul 2>nul
    if %errorlevel%==0 set "PY_CMD=python"
)
if not "%PY_CMD%"=="" goto :ready

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 --version >nul 2>nul
    if %errorlevel%==0 set "PY_CMD=py -3"
)
if not "%PY_CMD%"=="" goto :ready

for %%D in ("%LocalAppData%\Programs\Python\Python313" "%LocalAppData%\Programs\Python\Python312" "%LocalAppData%\Programs\Python\Python311" "%LocalAppData%\Programs\Python\Python310") do (
    if exist "%%~D\python.exe" (
        set "PY_CMD="%%~D\python.exe""
        goto :ready
    )
)

echo [错误] 未检测到 Python，请先双击运行 "首次使用前点我.bat"。
if not "%~1"=="--no-pause" pause
exit /b 1

:ready
set "LIMIT=0"
if "%~1"=="--no-pause" goto :run_fetch

echo 请选择拉取模式（直接回车默认全量拉取）：
echo   [1] 全量拉取剩余全部张维为表情包
echo   [2] 仅拉取 60 张
set /p "CHOICE=请输入选项 (1/2，默认1): "
if "%CHOICE%"=="2" set "LIMIT=60"

:run_fetch
echo.
echo [开始] 正在执行在线拉取、去重与 OCR 校验入库 (limit=%LIMIT%)...
%PY_CMD% fetch_memes.py --limit %LIMIT%
if not %errorlevel%==0 (
    echo.
    echo [错误] 拉取过程出现异常，请检查网络或依赖是否正常。
    if not "%~1"=="--no-pause" pause
    exit /b 1
)

echo.
echo ==================================================
echo   扩充完成！
echo   若推荐器已在运行，请右键右下角托盘图标点击“重新加载语录库”。
echo ==================================================
if not "%~1"=="--no-pause" pause
