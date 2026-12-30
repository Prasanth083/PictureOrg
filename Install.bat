@echo off
setlocal
cd /d "%~dp0"

set "PYTHON=py -3"
%PYTHON% -c "import sys,sysconfig; sys.exit(0 if sys.version_info >= (3,10) and int(sysconfig.get_config_var('Py_GIL_DISABLED') or 0) == 0 else 1)" >nul 2>&1
if errorlevel 1 (
    set "PYTHON=python"
    python -c "import sys,sysconfig; sys.exit(0 if sys.version_info >= (3,10) and int(sysconfig.get_config_var('Py_GIL_DISABLED') or 0) == 0 else 1)" >nul 2>&1
    if errorlevel 1 goto python_missing
)

%PYTHON% -m venv .venv
if errorlevel 1 goto failed

".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto failed

".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed

echo.
echo Setup complete. Run Run.bat to start PictureOrg.
pause
exit /b 0

:python_missing
echo Standard Python 3.10 or newer is required.
echo Install the regular GIL-enabled Python build, not a free-threaded 3.13t build.
pause
exit /b 1

:failed
echo Setup failed. Check the error above, your Python version, and internet access.
pause
exit /b 1
