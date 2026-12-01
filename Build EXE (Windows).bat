@echo off
setlocal
title Building Space Organizer
cd /d "%~dp0"
echo.
echo  Building SpaceOrganizer.exe  (takes 1-3 minutes, needs internet once)
echo  ====================================================================
echo.

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo  Python is not installed. Get it free from https://www.python.org/downloads/
  echo  During install, tick "Add python.exe to PATH", then run this again.
  pause & exit /b 1
)

rem Build in a private virtual environment so nothing is added to your normal Python.
if not exist ".build-env\Scripts\python.exe" %PY% -m venv .build-env || goto :fail
".build-env\Scripts\python.exe" -m pip install --quiet --upgrade pip pyinstaller || goto :fail

echo  [1/2] Single-file exe...
".build-env\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --console ^
  --name SpaceOrganizer --distpath release --workpath .build-tmp --specpath .build-tmp ^
  space_organizer.py || goto :fail

echo  [2/2] Portable folder...
".build-env\Scripts\python.exe" -m PyInstaller --noconfirm --onedir --console ^
  --name SpaceOrganizer --distpath .build-tmp\onedir --workpath .build-tmp\w2 --specpath .build-tmp ^
  space_organizer.py || goto :fail
if exist "release\SpaceOrganizer-Portable" rmdir /s /q "release\SpaceOrganizer-Portable"
move ".build-tmp\onedir\SpaceOrganizer" "release\SpaceOrganizer-Portable" >nul
rem The "portable" marker makes the app keep its logs and reports next to itself.
echo This file makes Space Organizer keep its reports and undo logs in the "SpaceOrganizer-data" folder next to it.> "release\SpaceOrganizer-Portable\portable.txt"
copy /y README.md "release\SpaceOrganizer-Portable\README.md" >nul
powershell -NoProfile -Command "Compress-Archive -Force -Path 'release\SpaceOrganizer-Portable\*' -DestinationPath 'release\SpaceOrganizer-Portable.zip'"

rmdir /s /q .build-tmp 2>nul
echo.
echo  Done! Your files are in the "release" folder:
echo    release\SpaceOrganizer.exe            - single file, just double-click it
echo    release\SpaceOrganizer-Portable\      - portable folder (put it on a USB stick)
echo    release\SpaceOrganizer-Portable.zip   - the same folder, zipped for sharing
echo.
explorer release
pause
exit /b 0

:fail
echo.
echo  Build failed - see the messages above.
pause
exit /b 1
