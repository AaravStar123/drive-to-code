@echo off
rem Starts the receiver slot (default 19) on the hub. The app normally does this for you.
cd /d "%~dp0\.."
if not exist ".venv\Scripts\python.exe" ( echo Run scripts\install.bat first. & pause & exit /b 1 )
".venv\Scripts\python.exe" -m app.hub_tools start %*
pause
