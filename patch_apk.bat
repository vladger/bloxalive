@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

title Bloxels Revival APK Patcher

:: Locate Python 3
set "PY_CMD="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 --version >nul 2>&1
    if %errorlevel%==0 set "PY_CMD=py -3"
)
if not defined PY_CMD (
    where python >nul 2>&1
    if %errorlevel%==0 set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [ERROR] Python 3.9+ was not found in PATH.
    echo Install Python from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

:: If caller passed flags (e.g. --host ...), forward all args directly
echo %* | findstr /C:"--host" >nul 2>&1
if %errorlevel%==0 (
    %PY_CMD% patcher\patch_apk.py %*
    exit /b %errorlevel%
)

:: Interactive mode (supports double-click or drag-and-drop of an APK)
echo ============================================================
echo   Bloxels Builder APK Patcher
echo ============================================================
echo.

set "APK_PATH=%~1"
if not defined APK_PATH (
    set /p "APK_PATH=Path to original Bloxels Builder APK (or drag & drop here): "
)
:: Strip surrounding quotes if pasted/dropped
set "APK_PATH=%APK_PATH:"=%"

if not exist "%APK_PATH%" (
    echo [ERROR] APK file not found: "%APK_PATH%"
    pause
    exit /b 1
)

set "DEFAULT_IP=127.0.0.1"
for /f "delims=" %%I in ('%PY_CMD% -c "import socket; ips=sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET) if not a[4][0].startswith('127.')}); print(ips[0] if ips else '127.0.0.1')"') do set "DEFAULT_IP=%%I"

set "HOST="
set /p "HOST=Server host/LAN IP [default: %DEFAULT_IP%]: "
if not defined HOST set "HOST=%DEFAULT_IP%"

set "PORT="
set /p "PORT=Server port [default: 5000]: "
if not defined PORT set "PORT=5000"

set "SCHEME="
set /p "SCHEME=URL scheme (http/https) [default: http]: "
if not defined SCHEME set "SCHEME=http"

echo.
echo Running patcher...
%PY_CMD% patcher\patch_apk.py "%APK_PATH%" --host "%HOST%" --port "%PORT%" --scheme "%SCHEME%"
set "EXIT_CODE=%errorlevel%"

echo.
if "%EXIT_CODE%"=="0" (
    echo Done!
) else (
    echo [ERROR] Patcher failed with code %EXIT_CODE%.
)
pause
exit /b %EXIT_CODE%
