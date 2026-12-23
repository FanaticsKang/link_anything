@echo off
setlocal
cd /d "%~dp0"
if not defined LINK_DATA set "LINK_DATA=%USERPROFILE%\.link_anything\data"
set "LINK_WORKSPACE=1"
set "PYTHONUTF8=1"
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0link\cli.py" tray
) else (
    start "" pyw.exe -3.12 "%~dp0link\cli.py" tray
)
