@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel%==0 (
    python dedup_tool.py
    pause
    exit /b 0
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 dedup_tool.py
    pause
    exit /b 0
)

for %%D in ("%LocalAppData%\Programs\Python\Python313" "%LocalAppData%\Programs\Python\Python312" "%LocalAppData%\Programs\Python\Python311" "%LocalAppData%\Programs\Python\Python310") do (
    if exist "%%~D\python.exe" (
        "%%~D\python.exe" dedup_tool.py
        pause
        exit /b 0
    )
)

echo [提示] 未检测到 Python，请先双击运行 "首次使用前点我.bat"。
pause
exit /b 1
