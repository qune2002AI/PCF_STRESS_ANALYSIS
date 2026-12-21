@echo off
rem Backup: zip the project into the .bak folder as backup_YYYYMMDD_HHMMSS.zip
rem Skips the .bak folder itself and the reference-software folder.
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".bak" mkdir ".bak"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$root = (Get-Location).Path;" ^
  "$zip = Join-Path (Join-Path $root '.bak') ('backup_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '.zip');" ^
  "$skip = @('.bak', '기존sw참고');" ^
  "$items = @(Get-ChildItem -LiteralPath $root -Force | Where-Object { $skip -notcontains $_.Name });" ^
  "Write-Host ('[backup] ' + $items.Count + ' items -> ' + $zip);" ^
  "Compress-Archive -LiteralPath $items.FullName -DestinationPath $zip -CompressionLevel Optimal;" ^
  "Write-Host ('[ok] ' + [math]::Round((Get-Item -LiteralPath $zip).Length / 1MB, 1) + ' MB')"
if errorlevel 1 (
  echo [error] backup failed
  pause
  exit /b 1
)
endlocal
