@echo off
setlocal
title PAI-TR One-Click Setup
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup.ps1" %*
set "setup_exit=%errorlevel%"
echo.
pause
exit /b %setup_exit%
