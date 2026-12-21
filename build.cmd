@echo off
rem Build the desktop viewer: dist\PCF-Stress_Analysis.exe (native window, no HTML)
rem Requires Python on PATH; installs PyInstaller if it is missing.
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [error] python is not on PATH
  exit /b 1
)

python -m PyInstaller --version >nul 2>nul
if errorlevel 1 (
  echo [build] installing PyInstaller
  python -m pip install --disable-pip-version-check pyinstaller
  if errorlevel 1 exit /b 1
)

rem Bundle a sample line so a double-click has something to show. Only files
rem under an ASCII path are bundled: the project folder itself has spaces,
rem brackets and non-ASCII characters that --add-data cannot take literally.
set "EXTRA="
if exist "stress\samples\L-bend.pcf" set "EXTRA=--add-data stress\samples\L-bend.pcf;samples"
if exist "stress\samples\HOS-80A.pcf" set "EXTRA=%EXTRA% --add-data stress\samples\HOS-80A.pcf;samples"
if exist "stress\samples\HOR-80A.pcf" set "EXTRA=%EXTRA% --add-data stress\samples\HOR-80A.pcf;samples"

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name PCF-Stress_Analysis ^
  --paths . ^
  --add-data "stress\data;stress\data" ^
  %EXTRA% ^
  --hidden-import stress.model ^
  --hidden-import stress.analysis ^
  --hidden-import stress.pipe_tables ^
  --hidden-import stress.pcf ^
  stress\desktop.py
if errorlevel 1 (
  echo [error] build failed
  exit /b 1
)

echo.
echo [ok] dist\PCF-Stress_Analysis.exe
