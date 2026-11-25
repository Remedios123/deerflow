. (Join-Path $PSScriptRoot 'Common.ps1')
$pidFile = Join-Path $PackageRoot 'run\processes.json'
if (-not (Test-Path -LiteralPath $pidFile)) { Write-Host 'No process record for this package.'; return }
$records = @(Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json)
foreach ($record in $records) { $null = Assert-OwnProcess $record }
$nginxRecord = $records | Where-Object { $_.name -eq 'nginx' }
if ($null -ne $nginxRecord -and $null -ne (Assert-OwnProcess $nginxRecord)) {
    $nginxPidFile = Join-Path $PackageRoot 'run\nginx\logs\nginx.pid'
    if (-not (Test-Path -LiteralPath $nginxPidFile)) { throw 'Nginx PID file is missing; process record was retained.' }
    $nginxPid = [System.IO.File]::ReadAllText($nginxPidFile).Trim()
    if ($nginxPid -notmatch '^\d+$' -or [int]$nginxPid -ne [int]$nginxRecord.pid) { throw 'Nginx PID file does not match the verified master; no signal was sent.' }
    $null = Assert-OwnProcess $nginxRecord
    $prefix = (Join-Path $PackageRoot 'run\nginx').Replace('\', '/') + '/'
    & (Join-Path $PackageRoot 'runtime\nginx\nginx.exe') -p $prefix -c conf/nginx.conf -s quit
    if ($LASTEXITCODE -ne 0) { throw 'Nginx did not accept shutdown; process record was retained.' }
}
foreach ($record in $records) {
    if ($record.name -eq 'nginx') { continue }
    $process = Assert-OwnProcess $record
    if ($null -ne $process) { Stop-Process -Id $process.Id }
}
if ($null -ne $nginxRecord) {
    $process = Assert-OwnProcess $nginxRecord
    if ($null -ne $process -and -not $process.WaitForExit(10000)) { throw 'Nginx is still draining connections; process record was retained. Retry Stop.ps1 after checking logs.' }
}
Remove-Item -LiteralPath $pidFile
Write-Host 'Stopped the recorded test instance. Windows process stop does not certify graceful memory-queue draining.'
