@echo off
rem Uploads hub\receiver.py to the receiver slot (default 19) over Bluetooth. Does not start it.
rem Optional: upload_receiver.bat --hub AA:BB:CC:DD:EE:FF   or   --hub COM3 (USB, experimental)
cd /d "%~dp0\.."
if not exist ".venv\Scripts\python.exe" ( echo Run scripts\install.bat first. & pause & exit /b 1 )
echo Close the FLL Drive Recorder app and the LEGO SPIKE App first.
echo Turn the hub on and press its Bluetooth button.
".venv\Scripts\python.exe" -m app.hub_tools upload %*
pause
