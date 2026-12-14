@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

title Bloxels Revival Server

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

:: Check aiohttp and install requirements if missing
%PY_CMD% -c "import aiohttp" >nul 2>&1
if not %errorlevel%==0 (
    echo Installing Python dependencies from server\requirements.txt...
    %PY_CMD% -m pip install -r server\requirements.txt
    if not %errorlevel%==0 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

:: Show detected LAN IPv4 addresses to help configure patch_apk.bat
echo ============================================================
echo   Bloxels Builder Revival Server
echo ============================================================
echo Detected local IPv4 address(es):
%PY_CMD% -c "import socket; ips=sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET) if not a[4][0].startswith('127.')}); print('  ' + (', '.join(ips) if ips else 'Unable to auto-detect (run ipconfig)'))"
echo.

if "%~1"=="" (
    set "SERVER_ARGS=--host 0.0.0.0 --port 5000"
) else (
    set "SERVER_ARGS=%*"
)

echo Starting: %PY_CMD% -u server\server.py %SERVER_ARGS%
echo Press Ctrl+C to stop the server.
echo ============================================================
echo.

%PY_CMD% -u server\server.py %SERVER_ARGS%
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Server exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
