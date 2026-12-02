@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Uploads hub\receiver.py to the receiver slot (default 19) over Bluetooth. Does not start it.
rem Optional: upload_receiver.bat --hub AA:BB:CC:DD:EE:FF   or   --hub COM3 (USB, experimental)
pushd "%~dp0\.."
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto root_failed
if not exist ".venv" goto not_installed
if not exist ".venv\Scripts\python.exe" goto invalid_venv
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if not "%ERRORLEVEL%"=="0" goto invalid_venv
echo Close the FLL Drive Recorder app and the LEGO SPIKE App first.
echo Turn the hub on and press its Bluetooth button.
".venv\Scripts\python.exe" -m app.hub_tools upload %*
set "RESULT=%ERRORLEVEL%"
goto cleanup
:not_installed
echo Install first with scripts\install.bat.
set "RESULT=1"
goto cleanup
:invalid_venv
echo The existing .venv needs a working Python 3.11 or newer interpreter.
echo Repair: close the app, back up and move .venv aside, then rerun scripts\install.bat.
echo Install Python 3.11 or newer first if needed. No environment was replaced.
set "RESULT=1"
:cleanup
popd
goto finish
:root_failed
echo Could not open the project directory.
:finish
pause
exit /b %RESULT%
