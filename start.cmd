@echo off
rem The only launcher on this machine: starts the tray of THIS checkout with the real data root.
rem cli.py resolves its data root next to the code copy, so LINK_DATA is pinned here.
set "LINK_DATA=%USERPROFILE%\.link_anything\data"
cd /d "%~dp0"
start "" "C:\Users\kang\AppData\Local\Programs\Python\Python312\pythonw.exe" "%~dp0link\cli.py" tray
