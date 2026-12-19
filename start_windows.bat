@echo off
cd /d "%~dp0"

rem Pick a Python ClipBot's packages actually support. Newest isn't always best:
rem the captions engine has no installer for the very latest Python yet, so prefer 3.12/3.13/3.11.
set "PY="
for %%V in (3.12 3.13 3.11 3.10) do if not defined PY py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
if not defined PY py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python isnt installed yet. Double-click setup_windows.bat first.
  pause
  exit /b
)
echo Using %PY%

echo Checking ClipBots packages...
rem Core packages first, on their own, so ClipBot can always start even if a heavy
rem optional package (the captions engine) fails to build on this Python.
%PY% -m pip install -q --disable-pip-version-check pyyaml "opencv-python>=4.8,<5" yt-dlp numpy requests chat-downloader edge-tts anthropic google-api-python-client google-auth-oauthlib
rem Then everything, including the captions engine (faster-whisper). OK if this part fails.
%PY% -m pip install -q --disable-pip-version-check -r requirements.txt

rem Warn if the captions engine isn't available (usually means Python is too new)
%PY% -c "import faster_whisper" >nul 2>nul || echo NOTE: captions engine not installed - clips will have no captions. Install Python 3.12 from python.org, then rerun this.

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
