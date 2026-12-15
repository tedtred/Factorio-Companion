@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto :notinstalled
title Factorio Companion
echo Factorio Companion is running. Leave this window open while you play.
echo Press Ctrl+C to stop it.
echo.
".venv\Scripts\python.exe" -m factorio_companion %*
echo.
pause
exit /b %errorlevel%

:notinstalled
echo Run install.bat first.
pause
exit /b 1
