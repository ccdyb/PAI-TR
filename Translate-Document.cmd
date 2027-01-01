@echo off
setlocal DisableDelayedExpansion
title PAI-TR Document Translator
call "%~dp0scripts\find-python.cmd" PYTHON_EXE
if errorlevel 1 (
    pause
    exit /b 1
)
if "%~1"=="" (
    "%PYTHON_EXE%" -B -X utf8 -u "%~dp0PAI-TR\documents\translate.py"
) else (
    "%PYTHON_EXE%" -B -X utf8 -u "%~dp0PAI-TR\documents\translate.py" "%~f1"
)
set "translation_exit=%errorlevel%"
pause
exit /b %translation_exit%
