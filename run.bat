@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [首次运行] 正在创建虚拟环境...
    py -3 -m venv .venv
    echo [首次运行] 正在安装依赖，请稍候...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "%~dp0app.py"
    exit /b 0
)

echo 未找到 pythonw.exe，使用普通 Python 启动...
".venv\Scripts\python.exe" "%~dp0app.py"
if errorlevel 1 pause
exit /b %errorlevel%
