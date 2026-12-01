@echo off
setlocal
cd /d "%~dp0\.."
echo ============================================================
echo  FLL Drive Recorder - one-time install
echo ============================================================
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto havepy
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
:havepy
if not defined PY (
  echo Python was not found.
  echo Install Python 3.12 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" in the installer. Then run this again.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo Python 3.10 or newer is needed. Install Python 3.12 from python.org.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creating a private Python environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 ( echo Could not create .venv & pause & exit /b 1 )
)
echo Installing packages (needs internet, about 1 minute) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
if errorlevel 1 ( echo Package install failed. Check your internet connection. & pause & exit /b 1 )
echo.
echo Running the self-tests (simulator only, no robot needed) ...
".venv\Scripts\python.exe" -m pytest -q
echo.
echo Install finished. Start the app with scripts\run.bat
pause
