@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
python "%~dp0演示\start_demo.py" %*
if errorlevel 1 pause
