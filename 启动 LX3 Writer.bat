@echo off
chcp 65001 >nul
cd /d "%~dp0"
start "" pythonw.exe "%~dp0app.pyw"
if errorlevel 1 (
  echo 没找到 pythonw.exe，请先安装 Python 3.10+ 并勾选 "Add to PATH"
  echo 然后运行 安装依赖.bat
  pause
)
