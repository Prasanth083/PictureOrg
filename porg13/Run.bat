@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Run Install.bat first to install PictureOrg dependencies.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" app.py
echo.
pause
