@echo off
setlocal
title Portal Gun
set "PORTAL_DIR=%~dp0"
if not exist "%~dp0nas.local.json" (
  echo Copy nas.example.json to nas.local.json and configure your NAS first.
  pause
  exit /b 1
)
powershell.exe -NoLogo -NoProfile -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$cfg = Get-Content -LiteralPath (Join-Path $env:PORTAL_DIR 'nas.local.json') -Encoding UTF8 -Raw | ConvertFrom-Json;" ^
  "if ($cfg.computer -eq $env:COMPUTERNAME) { & (Join-Path $env:PORTAL_DIR 'start.cmd'); exit $LASTEXITCODE };" ^
  "if ($cfg.host -notmatch '^[a-z0-9][a-z0-9.-]*$' -or $cfg.user -notmatch '^[a-z0-9_][a-z0-9_.-]*$' -or $cfg.computer -notmatch '^[a-z0-9][a-z0-9-]*$' -or $cfg.directory -notmatch '^[a-z]:\\' -or [int]$cfg.port -lt 1024 -or [int]$cfg.port -gt 65535) { throw 'Invalid nas.local.json' };" ^
  "$data = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($cfg | Select-Object computer,user,directory | ConvertTo-Json -Compress)));" ^
  "$script = '[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); $OutputEncoding = [Console]::OutputEncoding; $ErrorActionPreference = ''Stop''; ' +" ^
  "'$nas = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(''' + $data + ''')) | ConvertFrom-Json; ' +" ^
  "'if ($env:COMPUTERNAME -ne $nas.computer -or (whoami) -ne ($nas.computer + ''\'' + $nas.user)) { throw ''Identity mismatch'' }; ' +" ^
  "'Set-Location -LiteralPath $nas.directory; $env:PYTHONUTF8 = ''1''; & .\.venv\Scripts\python.exe -m portal_gun --headless; exit $LASTEXITCODE';" ^
  "$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script));" ^
  "$port = [int]$cfg.port; $forward = '127.0.0.1:{0}:127.0.0.1:{0}' -f $port;" ^
  "Write-Host 'Open the private Portal Gun URL in a browser. Keep this window open.';" ^
  "ssh.exe -t -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -L $forward -l $cfg.user $cfg.host powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand $encoded; exit $LASTEXITCODE"
if errorlevel 1 (
  pause
  exit /b 1
)
