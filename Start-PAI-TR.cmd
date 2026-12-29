@echo off
setlocal
title PAI-TR local translation
cd /d "%~dp0"
python -X utf8 -u "PAI-R\run.py"
if errorlevel 1 pause
