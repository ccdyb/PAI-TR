@echo off
setlocal DisableDelayedExpansion
title PAI-TR Document Translator
if "%~1"=="" (
    python -B -X utf8 -u "%~dp0PAI-TR\documents\translate.py"
) else (
    python -B -X utf8 -u "%~dp0PAI-TR\documents\translate.py" "%~f1"
)
set "translation_exit=%errorlevel%"
pause
exit /b %translation_exit%
