@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Run Install.bat first to install PictureOrg dependencies.
    pause
    exit /b 1
)

set "PO_PYTHON=%CD%\.venv\Scripts\python.exe"
set "PO_FIREWALL_SCRIPT=%CD%\Enable-WiFiAccess.ps1"

REM Request one-time administrator approval to allow Private LAN devices only.
REM If UAC is cancelled or firewall configuration fails, the server still starts;
REM Windows may block other devices until the rule is added manually.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$rule = Get-NetFirewallRule -DisplayName 'PictureOrg Wi-Fi Access' -ErrorAction SilentlyContinue; if ($rule) { exit 0 }; try { $psArgs = @('-NoProfile','-ExecutionPolicy','Bypass','-File', ('"' + $env:PO_FIREWALL_SCRIPT + '"'), '-PythonPath', ('"' + $env:PO_PYTHON + '"')); $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList $psArgs; exit $p.ExitCode } catch { Write-Host 'Firewall permission was not granted. LAN access may be blocked.'; exit 1 }"
if errorlevel 1 (
    echo.
    echo WARNING: Windows Firewall was not configured.
    echo PictureOrg will still start for local use. Other devices may not connect.
    echo You can allow TCP port 41731 on Private networks in Windows Defender Firewall.
    echo.
)

".venv\Scripts\python.exe" app.py
