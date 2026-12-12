@echo off
cd /d "%~dp0"
echo Close ClipBot first. Rolling back the last update...
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY set "PY=python"
%PY% rollback.py
pause
