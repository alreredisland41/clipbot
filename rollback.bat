@echo off
cd /d "%~dp0"
echo Close ClipBot first. Rolling back the last update...
set "PY="
for %%V in (3.12 3.13 3.11 3.10) do if not defined PY py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
if not defined PY py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY set "PY=python"
%PY% rollback.py
pause
