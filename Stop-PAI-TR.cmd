@echo off
setlocal
title PAI-TR stop
cd /d "%~dp0"
call "%~dp0scripts\find-python.cmd" PYTHON_EXE
if errorlevel 1 (
    pause
    exit /b 1
)
"%PYTHON_EXE%" -X utf8 -u "PAI-R\stop_signal.py"
if errorlevel 1 pause
