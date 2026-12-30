$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$answer = Read-Host 'Stop all ParkFlow services. Type RESET ALL to delete local users, bookings, payments and demo databases'
if ($answer -cne 'RESET ALL') { throw 'Reset was cancelled.' }
& .\.venv\Scripts\python.exe -m scripts.reset_demo --confirm 'RESET ALL'
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
