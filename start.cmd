@echo off
rem Start the link_anything tray hidden (pythonw, no console window). Double-click this file.
cd /d "%~dp0"
start "" "C:\Users\kang\AppData\Local\Programs\Python\Python312\pythonw.exe" "%~dp0link\cli.py" tray
