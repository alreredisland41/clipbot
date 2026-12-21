@echo off
cd /d "%~dp0"
echo ==========================================
echo   ClipBot setup - this can take a while
echo ==========================================
echo.

rem ---- 1) Python (the real one, not the Microsoft Store shortcut) ----
set "PY="
for %%V in (3.12 3.13 3.11 3.10) do if not defined PY py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
if not defined PY py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Installing Python...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements --override "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1"
  if errorlevel 1 (
    echo.
    echo Couldn't install Python automatically.
    echo Get it from https://www.python.org/downloads/ and TICK "Add python.exe to PATH".
    pause
    exit /b
  )
  echo.
  echo Python is installed. CLOSE this window and double-click setup_windows.bat again.
  pause
  exit /b
)
echo Python found.

rem ---- 2) FFmpeg (video editing) ----
set "RESTART="
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo Installing FFmpeg...
  winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements
  set "RESTART=1"
) else (
  echo FFmpeg found.
)

rem ---- 3) ClipBot's Python packages ----
echo Installing ClipBot's packages...
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Something went wrong installing packages. Send a screenshot of the error above.
  pause
  exit /b
)

echo.
echo ==========================================
echo   Setup done!
echo   1. Edit config.yaml (add your streamers)
echo   2. Double-click start_windows.bat
if defined RESTART echo   (FFmpeg was just installed, so close this window first)
echo ==========================================
pause
