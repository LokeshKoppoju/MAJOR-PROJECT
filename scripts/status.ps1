$ErrorActionPreference='Stop'
$services=@(@('Customer API','8000'),@('Primary PMS','8001'),@('Secondary PMS','8002'),@('PAC','8003'),@('Parking Network','8010'),@('Agency portal','3001'),@('Admin portal','3002'))
foreach ($service in $services) {
  try {
    $resp=Invoke-RestMethod -Uri ('http://127.0.0.1:'+ $service[1] + '/health') -TimeoutSec 2
    Write-Host ($service[0] + ' (' + $service[1] + '): healthy') -ForegroundColor Green
  } catch { Write-Host ($service[0] + ' (' + $service[1] + '): not responding') -ForegroundColor Yellow }
}
