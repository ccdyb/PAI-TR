@echo off
set "_PAI_OUT_VAR=%~1"
if not defined _PAI_OUT_VAR set "_PAI_OUT_VAR=PYTHON_EXE"
set "%_PAI_OUT_VAR%="

rem 1. Prefer py launcher with explicit Python 3.12
set "_PAI_PY_LAUNCHER="
for /f "delims=" %%P in ('where py 2^>nul') do if not defined _PAI_PY_LAUNCHER set "_PAI_PY_LAUNCHER=%%P"
if not defined _PAI_PY_LAUNCHER if exist "%LocalAppData%\Programs\Python\Launcher\py.exe" set "_PAI_PY_LAUNCHER=%LocalAppData%\Programs\Python\Launcher\py.exe"
if not defined _PAI_PY_LAUNCHER if exist "%SystemRoot%\py.exe" set "_PAI_PY_LAUNCHER=%SystemRoot%\py.exe"
if defined _PAI_PY_LAUNCHER call :try_py_launcher "%_PAI_PY_LAUNCHER%"
if defined %_PAI_OUT_VAR% goto :found

rem 2. Check python on PATH (must be 3.12, ignore WindowsApps Store alias)
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined %_PAI_OUT_VAR% call :check_python "%%P"
)
if defined %_PAI_OUT_VAR% goto :found

rem 3. Fallback to common Python 3.12 install locations
if not defined %_PAI_OUT_VAR% call :check_python "%LocalAppData%\Programs\Python\Python312\python.exe"
if not defined %_PAI_OUT_VAR% call :check_python "%ProgramFiles%\Python312\python.exe"
if not defined %_PAI_OUT_VAR% call :check_python "C:\Program Files\Python312\python.exe"
if not defined %_PAI_OUT_VAR% call :check_python "C:\Python312\python.exe"
if defined %_PAI_OUT_VAR% goto :found

set "_PAI_PY_LAUNCHER="
set "_PAI_VER="
set "_PAI_OUT_VAR="
echo [PAI-TR] Python 3.12 not found. Please run Setup-PAI-TR.cmd or install Python 3.12: https://www.python.org/downloads/windows/
exit /b 1

:try_py_launcher
set "_PAI_VER="
for /f "delims=" %%V in ('call "%~1" -3.12 --version 2^>nul') do if not defined _PAI_VER set "_PAI_VER=%%V"
if not defined _PAI_VER exit /b 1
set "_PAI_VER=%_PAI_VER:"=%"
if not "%_PAI_VER:~0,12%"=="Python 3.12." exit /b 1
for /f "delims=" %%E in ('call "%~1" -3.12 -S -c "import sys; print(sys.executable)" 2^>nul') do (
    if exist "%%E" set "%_PAI_OUT_VAR%=%%E"
)
exit /b 0

:check_python
if not exist "%~1" exit /b 1
echo "%~1" | findstr /i /c:"\Microsoft\WindowsApps\python" >nul 2>&1 && exit /b 1
set "_PAI_VER="
for /f "delims=" %%V in ('call "%~1" --version 2^>nul') do if not defined _PAI_VER set "_PAI_VER=%%V"
if not defined _PAI_VER exit /b 1
set "_PAI_VER=%_PAI_VER:"=%"
if not "%_PAI_VER:~0,12%"=="Python 3.12." exit /b 1
set "%_PAI_OUT_VAR%=%~1"
exit /b 0

:found
set "_PAI_PY_LAUNCHER="
set "_PAI_VER="
set "_PAI_OUT_VAR="
exit /b 0
