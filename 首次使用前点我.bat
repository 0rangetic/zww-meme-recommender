@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 张维为语录推荐器 - 首次环境配置

echo ==================================================
echo   张维为语录推荐器 - 首次使用前置环境检查与安装
echo ==================================================
echo.

call :find_python
if not "%PY_CMD%"=="" goto :found_py

echo [1/4] 未检测到 Python，正在尝试通过 Windows winget 自动安装 Python 3.12...
where winget >nul 2>nul
if not %errorlevel%==0 goto :manual_py
winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
call :find_python
if not "%PY_CMD%"=="" goto :found_py

if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
    set "PY_CMD="%LocalAppData%\Programs\Python\Python312\python.exe""
    goto :found_py
)

echo.
echo [提示] Python 已安装，请关闭本窗口后重新双击一次本脚本以刷新环境变量。
if not "%~1"=="--no-pause" pause
exit /b 0

:manual_py
echo.
echo [提示] 未能自动安装 Python，将为你打开官网下载页面。
echo 请下载安装 Python 3.10~3.13，安装界面务必勾选左下角 Add Python to PATH ！
echo 安装完成后，再次双击本脚本即可。
start "" "https://www.python.org/downloads/"
if not "%~1"=="--no-pause" pause
exit /b 1

:found_py
for /f "delims=" %%v in ('%PY_CMD% --version 2^>^&1') do set "PY_VER=%%v"
echo [1/4] 已检测到 %PY_VER% [%PY_CMD%]
echo.

echo [2/4] 正在检查 pip 工具...
%PY_CMD% -m pip --version >nul 2>nul
if not %errorlevel%==0 (
    %PY_CMD% -m ensurepip --default-pip >nul 2>nul
)

echo [3/4] 正在安装运行依赖 (PySide6、本地OCR、拼音与匹配库)...
%PY_CMD% -m pip install -r requirements.txt
if %errorlevel%==0 goto :verify_mods

echo.
echo [提示] 默认源安装较慢或受限，正在尝试国内清华镜像源...
%PY_CMD% -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if %errorlevel%==0 goto :verify_mods

echo.
echo [提示] 正在尝试用户目录安装模式 (--user)...
%PY_CMD% -m pip install --user -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if not %errorlevel%==0 (
    echo.
    echo [错误] 依赖安装失败，请检查网络连接后重试。
    if not "%~1"=="--no-pause" pause
    exit /b 1
)

:verify_mods
echo.
echo [4/4] 正在校验核心模块与系统运行库...
%PY_CMD% -c "import PySide6, rapidocr_onnxruntime, pypinyin, rapidfuzz, imagehash, PIL, win32clipboard, send2trash; print('OK')" >nul 2>nul
if %errorlevel%==0 goto :all_ok

echo [提示] 模块加载失败，正在尝试补充安装微软 VC++ 运行库...
where winget >nul 2>nul
if %errorlevel%==0 (
    winget install -e --id Microsoft.VCRedist.2015+.x64 --accept-source-agreements --accept-package-agreements >nul 2>nul
)
%PY_CMD% -c "import PySide6, rapidocr_onnxruntime, pypinyin, rapidfuzz, imagehash, PIL, win32clipboard, send2trash; print('OK')"
if not %errorlevel%==0 (
    echo [错误] 部分模块校验未通过，请确认 Python 版本为 3.10~3.13 后重试。
    if not "%~1"=="--no-pause" pause
    exit /b 1
)

:all_ok
echo OK
echo.
echo ==================================================
echo   全部前置环境配置完成！
echo   现在可以双击 "启动推荐器.bat" 开始使用了。
echo   聊天时按 Alt+Z 呼出，空格发图，Shift+空格发字。
echo ==================================================
if not "%~1"=="--no-pause" pause
exit /b 0

:find_python
set "PY_CMD="
where python >nul 2>nul
if %errorlevel%==0 (
    python --version >nul 2>nul
    if %errorlevel%==0 (
        set "PY_CMD=python"
        exit /b 0
    )
)
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 --version >nul 2>nul
    if %errorlevel%==0 (
        set "PY_CMD=py -3"
        exit /b 0
    )
)
for %%D in ("%LocalAppData%\Programs\Python\Python313" "%LocalAppData%\Programs\Python\Python312" "%LocalAppData%\Programs\Python\Python311" "%LocalAppData%\Programs\Python\Python310") do (
    if exist "%%~D\python.exe" (
        set "PY_CMD="%%~D\python.exe""
        exit /b 0
    )
)
exit /b 1
