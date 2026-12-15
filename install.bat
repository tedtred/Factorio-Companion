@echo off
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto :nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)"
if errorlevel 1 goto :nopython

if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv
if errorlevel 1 goto :failed
echo Installing the companion service. This can take a minute...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -e ".[claude]"
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m factorio_companion setup %*
if errorlevel 1 goto :failed
echo.
pause
exit /b 0

:nopython
echo Python 3.11 or newer is needed. Install it from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH", then run install.bat again.
pause
exit /b 1

:failed
echo.
echo Setup did not finish. The message above says what went wrong.
pause
exit /b 1
