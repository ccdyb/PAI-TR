@echo off
setlocal
title PAI-TR stop
cd /d "%~dp0"
python -X utf8 -u "PAI-R\stop_signal.py"
if errorlevel 1 pause
