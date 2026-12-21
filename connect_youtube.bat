@echo off
cd /d "%~dp0"
rem Use the same Python ClipBot runs on (prefer 3.12/3.13, not the newest)
set "PY="
for %%V in (3.12 3.13 3.11 3.10) do if not defined PY py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
if not defined PY py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
%PY% connect_youtube.py
pause
