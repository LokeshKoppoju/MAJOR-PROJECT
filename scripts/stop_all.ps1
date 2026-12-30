$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'stop.ps1')
Write-Host 'If the main gateway is running in the foreground, press Ctrl+C in that window.'
