@echo off
cd /d "%~dp0"
echo ClipBot PC checkup - close ClipBot first. This can take a couple of minutes.
echo.
set "PY="
for %%V in (3.12 3.13 3.11 3.10) do if not defined PY py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
if not defined PY py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python is not installed. Run setup_windows.bat first.
  pause
  exit /b
)
%PY% doctor.py
echo.
pause
