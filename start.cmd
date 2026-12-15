@echo off
setlocal
title Portal Gun
cd /d "%~dp0" || exit /b 1
if exist "nas.local.json" (
  powershell.exe -NoLogo -NoProfile -Command "$ErrorActionPreference='Stop'; $nas=Get-Content -Raw -Encoding UTF8 -LiteralPath 'nas.local.json' | ConvertFrom-Json; if ($env:COMPUTERNAME -ne $nas.computer -or (whoami) -ne ($nas.computer + '\' + $nas.user)) { throw 'Use the configured NAS account or run connect.cmd from another PC.' }"
  if errorlevel 1 exit /b 1
)
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m portal_gun
if errorlevel 1 pause
