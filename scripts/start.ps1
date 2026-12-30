param([switch]$NoPortals, [switch]$Agents)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$python = Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path $python)) {
  $candidate = Get-Command python.exe -ErrorAction SilentlyContinue
  if (!$candidate) { throw 'Python executable not found. Install Python 3.12 and ensure python.exe is available.' }
  & $candidate.Source -m venv .venv
  if ($LASTEXITCODE -ne 0) { throw 'Cannot create project virtual environment.' }
}
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Project dependency installation failed.' }
if (!(Test-Path '.env')) {
  & $python -m scripts.init_local_env
  if ($LASTEXITCODE -ne 0) { throw 'Configuration creation failed.' }
}
if ($Agents) {
  & $python -m pip install -r deployment/requirements-agents.txt
  if ($LASTEXITCODE -ne 0) { throw 'Agent dependency installation failed.' }
  & $python -m scripts.agent_setup --up
  if ($LASTEXITCODE -ne 0) { throw 'ParkFlow agent setup failed. See the error above before retrying.' }
  $options = @('--agents')
  if ($NoPortals) { $options += '--without-portals' }
  & $python -m scripts.start_services @options
} elseif ($NoPortals) {
  & $python -m scripts.start_services --without-portals
} else {
  & $python -m scripts.start_services
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
