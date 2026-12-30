$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
$python=Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path $python)) { throw 'Create .venv with python -m venv .venv first.' }
Set-Location $root
& $python -m pip install -r requirements-test.txt
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($args -notcontains '--modules-only') {
  & $python -m playwright install chromium
  if ($LASTEXITCODE -ne 0) { throw 'Chromium browser installation failed; browser tests cannot run.' }
}
& $python scripts/run_all_tests.py @args
exit $LASTEXITCODE
