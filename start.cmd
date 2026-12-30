@echo off
setlocal
cd /d "%~dp0"
if not defined LINK_DATA set "LINK_DATA=%USERPROFILE%\.link_anything\data"
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0.venv\Lib\site-packages"
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" -B "%~dp0link\cli.py" tray
) else (
    start "" pyw.exe -3.12 -B "%~dp0link\cli.py" tray
)
