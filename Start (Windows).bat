@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 space_organizer.py %*
  goto :eof
)
where python >nul 2>nul
if %errorlevel%==0 (
  python space_organizer.py %*
  goto :eof
)
echo.
echo Python is not installed. Get it free from https://www.python.org/downloads/
echo During install, tick "Add python.exe to PATH".
echo Or use SpaceOrganizer.exe, which needs no Python.
pause
