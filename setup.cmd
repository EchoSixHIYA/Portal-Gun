@echo off
setlocal
title Portal Gun
cd /d "%~dp0" || exit /b 1
if exist "nas.local.json" (
  powershell.exe -NoLogo -NoProfile -Command "$ErrorActionPreference='Stop'; $nas=Get-Content -Raw -Encoding UTF8 -LiteralPath 'nas.local.json' | ConvertFrom-Json; if ($env:COMPUTERNAME -ne $nas.computer -or (whoami) -ne ($nas.computer + '\' + $nas.user)) { throw 'Use the configured NAS account or run connect.cmd from another PC.' }"
  if errorlevel 1 exit /b 1
)
set PYTHONUTF8=1
if not exist ".runtime" mkdir ".runtime"
if not exist ".runtime\cpython.tar.gz" curl.exe -fLSs --max-time 240 --retry 2 -o ".runtime\cpython.tar.gz" "https://github.com/astral-sh/python-build-standalone/releases/download/20261211/cpython-3.13.18%%2B20261211-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
if not exist ".runtime\gopeed.zip" curl.exe -fLSs --max-time 240 --retry 2 -o ".runtime\gopeed.zip" "https://github.com/GopeedLab/gopeed/releases/download/v2.0.0/gopeed-web-v2.0.0-windows-amd64.zip"
powershell.exe -NoProfile -Command "if ((Get-FileHash '.runtime\cpython.tar.gz').Hash -ne '4a00e4412e88a7fd2ca85331432f975f1da007e125b304a36c5b21a7a443bdfc' -or (Get-FileHash '.runtime\gopeed.zip').Hash -ne '6c0399d34416b67044dbdd03c486efb19b6b93255202c427663f6a08438a3cc5') { throw 'Runtime checksum mismatch' }"
if errorlevel 1 exit /b 1
if not exist ".runtime\python\python.exe" tar.exe -xf ".runtime\cpython.tar.gz" -C ".runtime"
if errorlevel 1 exit /b 1
if not exist ".runtime\gopeed-web-v2.0.0-windows-amd64\gopeed.exe" tar.exe -xf ".runtime\gopeed.zip" -C ".runtime"
if errorlevel 1 exit /b 1
if not exist ".venv\Scripts\python.exe" ".runtime\python\python.exe" -m venv .venv
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip --disable-pip-version-check install --only-binary=:all: -r requirements.lock
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip --disable-pip-version-check check
if errorlevel 1 exit /b 1
echo Portal Gun is ready. Run start.cmd on the NAS.
