$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$state = Join-Path $root 'runtime_data\services.pids.json'
if (!(Test-Path $state)) { Write-Host 'No managed ParkFlow stack is registered.'; exit 0 }
$data = Get-Content $state -Raw | ConvertFrom-Json
$supervisorPid = [int]$data.supervisor_pid
if ($supervisorPid -lt 1) { throw 'Invalid recorded supervisor PID.' }
$process = Get-CimInstance Win32_Process -Filter "ProcessId=$supervisorPid" -ErrorAction SilentlyContinue
if (!$process -or $process.CommandLine -notmatch 'scripts.start_services') {
  throw 'The recorded PID does not match the ParkFlow supervisor. Refusing to stop an unrelated process.'
}
$stopRequest = Join-Path $root 'runtime_data\stop.request'
Set-Content -Path $stopRequest -Value ([string]$supervisorPid) -NoNewline
Write-Host 'Requested orderly shutdown of ParkFlow services.'
for ($i = 0; $i -lt 50; $i++) {
  if (!(Test-Path $state)) { Write-Host 'ParkFlow stopped.'; exit 0 }
  Start-Sleep -Milliseconds 250
}
throw 'Supervisor did not stop in time. Check the original startup console.'
