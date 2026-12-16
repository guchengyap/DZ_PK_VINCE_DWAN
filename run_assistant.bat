@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Please create the virtual environment and install requirements first.
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
python main.py %*
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" (
    echo.
    echo [ERROR] Assistant exited with code %EXITCODE%. See runtime_data\logs\assistant.log
    pause
)
endlocal & exit /b %EXITCODE%
