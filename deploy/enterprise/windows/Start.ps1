param([string]$BindHost = '127.0.0.1')
. (Join-Path $PSScriptRoot 'Common.ps1')
& (Join-Path $PSScriptRoot 'Check.ps1')
if ($BindHost -notmatch '^(127\.0\.0\.1|0\.0\.0\.0|(?:\d{1,3}\.){3}\d{1,3})$') { throw 'BindHost must be an IPv4 address.' }
foreach ($port in @(2028, 8102, 3101)) {
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) { throw "Port $port is already in use; nothing was stopped." }
}
foreach ($directory in @('logs', 'data', 'run\nginx\logs', 'run\nginx\conf', 'run\nginx\temp')) {
    New-Item -ItemType Directory -Path (Join-Path $PackageRoot $directory) -Force | Out-Null
}
$pidFile = Join-Path $PackageRoot 'run\processes.json'
if (Test-Path -LiteralPath $pidFile) { throw 'A process record already exists. Run Stop.ps1 and check its result before starting.' }
$nginxHome = Join-Path $PackageRoot 'run\nginx'
& (Join-Path $PackageRoot 'runtime\python\python.exe') (Join-Path $PackageRoot 'source\deploy\enterprise\render_nginx.py') --source (Join-Path $PackageRoot 'source\docker\nginx\nginx.local.conf') --output (Join-Path $nginxHome 'conf\nginx.conf') --local --bind-host $BindHost --entry-port 2028 --gateway-port 8102 --frontend-port 3101
if ($LASTEXITCODE -ne 0) { throw 'Enterprise Nginx configuration rendering failed.' }
$prefix = $nginxHome.Replace('\', '/') + '/'
$nginx = Join-Path $PackageRoot 'runtime\nginx\nginx.exe'
& $nginx -p $prefix -c conf/nginx.conf -t
if ($LASTEXITCODE -ne 0) { throw 'Nginx configuration validation failed.' }
$records = @()
function Start-Owned($executable, $arguments, $directory, $name) {
    $process = Start-Process -FilePath $executable -ArgumentList $arguments -WorkingDirectory $directory -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $PackageRoot "logs\$name.out.log") -RedirectStandardError (Join-Path $PackageRoot "logs\$name.err.log")
    $process.Refresh()
    return @{pid=$process.Id; started=$process.StartTime.ToUniversalTime().ToString('o'); name=$name}
}
try {
    $records += Start-Owned (Join-Path $PackageRoot 'runtime\python\python.exe') '-m uvicorn app.gateway.app:app --host 127.0.0.1 --port 8102 --workers 1 --no-proxy-headers --timeout-graceful-shutdown 10' (Join-Path $PackageRoot 'source\backend') 'gateway'
    $env:PORT='3101'; $env:HOSTNAME='127.0.0.1'; $env:NODE_ENV='production'
    $records += Start-Owned (Join-Path $PackageRoot 'runtime\node\node.exe') 'server.js' (Join-Path $PackageRoot 'frontend') 'frontend'
    $records += Start-Owned $nginx "-p `"$prefix`" -c conf/nginx.conf -g `"daemon off;`"" $nginxHome 'nginx'
    $records | ConvertTo-Json | Set-Content -LiteralPath $pidFile -Encoding UTF8
    Write-Host "Started private test instance on ${BindHost}:2028. Check logs and /health/ready; startup is not an SSO acceptance result."
} catch {
    foreach ($record in $records) { $process = Assert-OwnProcess $record; if ($null -ne $process) { Stop-Process -Id $process.Id } }
    throw
}
