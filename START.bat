@echo off
setlocal EnableExtensions
cd /d "%~dp0"

title StayHub One-Click Launcher

echo ============================================================
echo   StayHub - Campus Housing Discovery ^& Route Intelligence
echo ============================================================
echo.

REM Activate local Python virtual environment if present
if exist ".venv\Scripts\activate.bat" (
    echo [StayHub] Activating .venv...
    call ".venv\Scripts\activate.bat"
) else if exist "venv\Scripts\activate.bat" (
    echo [StayHub] Activating venv...
    call "venv\Scripts\activate.bat"
) else if exist "backend\.venv\Scripts\activate.bat" (
    echo [StayHub] Activating backend\.venv...
    call "backend\.venv\Scripts\activate.bat"
)

where python >nul 2>nul
if errorlevel 1 (
    echo [StayHub] ERROR: Python 3.10+ was not found in PATH.
    echo Install Python from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
    echo [StayHub] ERROR: Node.js was not found in PATH.
    echo Install Node.js LTS from https://nodejs.org/ and retry.
    pause
    exit /b 1
)

python "%~dp0run.py" %*
set EXIT_CODE=%ERRORLEVEL%

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [StayHub] Launcher exited with error code %EXIT_CODE%.
    echo "%*" | findstr /I /C:"--no-browser" /C:"--check" >nul
    if errorlevel 1 pause
)

exit /b %EXIT_CODE%
