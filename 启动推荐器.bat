@echo off
chcp 65001 >nul
cd /d "%~dp0"

where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app.py
    exit /b 0
)

where pyw >nul 2>nul
if %errorlevel%==0 (
    start "" pyw -3 app.py
    exit /b 0
)

for %%D in ("%LocalAppData%\Programs\Python\Python313" "%LocalAppData%\Programs\Python\Python312" "%LocalAppData%\Programs\Python\Python311" "%LocalAppData%\Programs\Python\Python310") do (
    if exist "%%~D\pythonw.exe" (
        start "" "%%~D\pythonw.exe" app.py
        exit /b 0
    )
)

echo [提示] 未检测到 Python，请先双击运行 "首次使用前点我.bat"。
pause
exit /b 1
