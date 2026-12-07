@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0\.."
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto root_failed
echo ============================================================
echo  FLL Drive Recorder - one-time install
echo ============================================================
if exist ".venv" goto checkvenv
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if "%ERRORLEVEL%"=="0" set "PY=py -3"
if defined PY goto createvenv
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if "%ERRORLEVEL%"=="0" set "PY=python"
if not defined PY goto missing_python
:createvenv
echo Creating a private Python environment in .venv ...
%PY% -m venv .venv
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto creation_failed
:checkvenv
if not exist ".venv\Scripts\python.exe" goto invalid_venv
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if not "%ERRORLEVEL%"=="0" goto invalid_venv
echo Installing packages (needs internet, about 1 minute) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto package_failed
".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto package_failed
echo.
echo Checking this computer's setup ...
".venv\Scripts\python.exe" launcher.py --check
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto check_failed
echo.
echo Running the self-tests (simulator only, no robot needed) ...
".venv\Scripts\python.exe" -m pytest -q
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" goto tests_failed
echo.
echo Install finished. Start the app with scripts\run.bat
goto cleanup
:missing_python
echo Python 3.11 or newer was not found via py -3 or python.
echo Install it from https://www.python.org/downloads/ and enable Add python.exe to PATH.
set "RESULT=1"
goto cleanup
:invalid_venv
echo The existing .venv needs a working Python 3.11 or newer interpreter.
echo Repair: close the app, back up and move .venv aside, then rerun scripts\install.bat.
echo Install Python 3.11 or newer first if needed. No environment was replaced.
set "RESULT=1"
goto cleanup
:creation_failed
echo Could not create .venv. Check Python's venv support and directory permissions.
echo Back up and move any partial .venv aside before retrying.
goto cleanup
:package_failed
echo Package install failed. Review the errors above.
goto cleanup
:check_failed
echo The setup check found a problem. Fix the FAIL lines above, then rerun scripts\install.bat.
goto cleanup
:tests_failed
echo Self-tests failed. Review the errors above.
:cleanup
popd
goto finish
:root_failed
echo Could not open the project directory.
:finish
pause
exit /b %RESULT%
