@echo off
rem Starts Animon Shiny Hunter. The first run installs what it needs (about 2 minutes).
setlocal
cd /d "%~dp0"
rem Gets the newest version from GitHub first. One line, because the update may replace this file.
set "REPO=cheezburper-hue/Ani-macro"
powershell -NoProfile -ExecutionPolicy Bypass -File update.ps1 -Repo "%REPO%" & if errorlevel 2 "%~f0" %*
rem Kept in the user folder: inside a deep project folder Windows' path limit breaks pip.
set "VENV=%USERPROFILE%\.animon-shiny-hunter"
if exist "%VENV%\ready.txt" fc /b requirements.txt "%VENV%\ready.txt" >nul 2>&1 && goto start

where python >nul 2>&1 || (
  echo Python was not found. Install Python 3.12 from python.org and tick "Add to PATH".
  pause & exit /b 1
)
echo Installing, please wait...
python -m venv "%VENV%" || (pause & exit /b 1)
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (
  echo Installation failed. Check your internet connection and run this again.
  pause & exit /b 1
)
copy /y requirements.txt "%VENV%\ready.txt" >nul

:start
if "%~1"=="test" (
  "%VENV%\Scripts\python.exe" -m unittest discover tests
  pause & exit /b
)
"%VENV%\Scripts\python.exe" main.py
if errorlevel 1 pause
