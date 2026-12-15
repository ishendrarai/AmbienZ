@echo off
REM ============================================================
REM  AmbienZ — One-click EXE builder for Windows
REM  Run this script in the same folder as AmbienZ.py
REM ============================================================

echo [1/4] Checking Python...
python --version >nul 2>&1
IF ERRORLEVEL 1 (
    echo ERROR: Python not found. Install from https://python.org
    pause & exit /b 1
)

echo [2/4] Checking dependencies...
python -c "import PyInstaller, PySide6, cv2, numpy, mss, soundcard" >nul 2>&1
IF ERRORLEVEL 1 (
    echo Installing missing dependencies...
    pip install pyinstaller PySide6 opencv-python-headless numpy mss soundcard
) ELSE (
    echo All dependencies already installed.
)

echo [3/4] Building EXE (this may take 1-3 minutes)...
python -m PyInstaller AmbienZ.spec --clean --noconfirm

echo [4/4] Done!
IF EXIST "dist\AmbienZ.exe" (
    echo.
    echo  SUCCESS: dist\AmbienZ.exe is ready!
    echo  Copy it anywhere and run — no Python needed.
) ELSE (
    echo  Something went wrong. Check the output above for errors.
)

if "%NO_PAUSE%"=="" pause
