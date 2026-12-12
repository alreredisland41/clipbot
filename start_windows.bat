@echo off
cd /d "%~dp0"

set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python isnt installed yet. Double-click setup_windows.bat first.
  pause
  exit /b
)

rem Install anything new that an update needs (quick when nothing is missing)
echo Checking ClipBots packages...
%PY% -m pip install -q --disable-pip-version-check -r requirements.txt

rem Keep the PC awake while ClipBot runs
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0

:loop
%PY% main.py
if %errorlevel%==3 (
  echo ClipBot updated itself - restarting...
  %PY% -m pip install -q --disable-pip-version-check -r requirements.txt
  goto loop
)
echo.
echo ClipBot stopped - restarting in 60 seconds. Close this window to quit.
timeout /t 60
goto loop
