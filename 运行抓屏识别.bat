@echo off
cd /d "%~dp0"
echo [1/2] Capturing screen and cropping regions...
".venv\Scripts\python.exe" "core\screen_capture.py"
echo.
echo [2/2] Recognizing cards and numbers...
".venv\Scripts\python.exe" "core\card_recognizer.py"
echo.
pause
