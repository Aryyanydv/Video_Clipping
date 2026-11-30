@echo off
setlocal
cd /d "%~dp0"

if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe" (
    set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
)

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Install Python 3.10 or newer and enable "Add Python to PATH".
    pause
    exit /b 1
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo WARNING: FFmpeg was not found on PATH. ClipForge will start, but video processing will not work until FFmpeg is installed.
)
where ffprobe >nul 2>nul
if errorlevel 1 (
    echo WARNING: FFprobe was not found on PATH. Install FFmpeg and add its bin folder to PATH.
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating a local Python environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Could not create the virtual environment.
        pause
        exit /b 1
    )
)

echo Installing or updating ClipForge dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed. Check your internet connection and try again.
    pause
    exit /b 1
)

echo.
echo Starting ClipForge at http://127.0.0.1:5000
echo Press Ctrl+C to stop the server.
echo.
".venv\Scripts\python.exe" app.py
if errorlevel 1 (
    echo ClipForge stopped with an error.
    pause
)
endlocal
