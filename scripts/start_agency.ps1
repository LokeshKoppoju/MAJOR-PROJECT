$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
$python=Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path $python)) { throw 'Create and install the project virtual environment first.' }
try { Invoke-RestMethod http://127.0.0.1:8000/health -TimeoutSec 3 | Out-Null }
catch { throw 'Start the gateway and shared services with scripts\start_user.ps1 first.' }
if (Get-NetTCPConnection -LocalPort 3001 -State Listen -ErrorAction SilentlyContinue) { throw 'Port 3001 already has a listener' }
$env:PARKFLOW_PORTAL='agency'
Set-Location $root
Write-Host 'ParkFlow agency application: http://127.0.0.1:3001'
& $python -m uvicorn application.portal_server:app --host 127.0.0.1 --port 3001
