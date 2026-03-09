@echo off
setlocal

set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

if not exist "main.py" (
  echo [ERROR] main.py not found in %SCRIPT_DIR%
  exit /b 1
)

if not exist "config.json" (
  echo [ERROR] config.json not found in %SCRIPT_DIR%
  exit /b 1
)

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found in PATH.
  exit /b 1
)

echo [INFO] Checking required Python modules...
python -c "import PyQt6, PyInstaller" >nul 2>nul
if errorlevel 1 (
  echo [INFO] Installing/updating required modules...
  python -m pip install --upgrade pip
  if exist "requirements.txt" (
    python -m pip install -r requirements.txt
  ) else (
    python -m pip install PyQt6
  )
  python -m pip install pyinstaller
  if errorlevel 1 (
    echo [ERROR] Failed to install required modules.
    exit /b 1
  )
)

echo [INFO] Cleaning previous build output...
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"
if exist "CSA-USB-Downloader.spec" del /q "CSA-USB-Downloader.spec"

echo [INFO] Building executable with PyInstaller...
python -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --windowed ^
  --name "CSA-USB-Downloader" ^
  --add-data "config.json;." ^
  main.py

if errorlevel 1 (
  echo [ERROR] Build failed.
  exit /b 1
)

echo [INFO] Build complete.
echo [INFO] Output folder: dist\CSA-USB-Downloader
exit /b 0
