@echo off
cd /d "%~dp0"
if exist "screenshot.png" (
    ".venv\Scripts\python.exe" "tools\template_cropper.py" "screenshot.png"
) else (
    ".venv\Scripts\python.exe" "tools\template_cropper.py"
)
pause
