$ErrorActionPreference = 'Stop'
$PackageRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))

function Import-SiteEnvironment {
    foreach ($name in @('site.env', 'secrets.env')) {
        $file = Join-Path $PackageRoot "config\$name"
        if (-not (Test-Path -LiteralPath $file)) { throw "Missing $file. Run Initialize.ps1 first." }
        foreach ($line in [System.IO.File]::ReadAllLines($file)) {
            if ($line.Trim().Length -eq 0 -or $line.TrimStart().StartsWith('#')) { continue }
            $pair = $line.Split(@('='), 2)
            if ($pair.Count -ne 2 -or $pair[0] -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') { throw "Invalid environment line in $name" }
            [System.Environment]::SetEnvironmentVariable($pair[0], $pair[1], 'Process')
        }
    }
    $env:DEER_FLOW_PROJECT_ROOT = Join-Path $PackageRoot 'source'
    $env:DEER_FLOW_HOME = Join-Path $PackageRoot 'data'
    $env:DEER_FLOW_DATABASE_DIR = Join-Path $PackageRoot 'data\database'
    $env:DEER_FLOW_CONFIG_PATH = Join-Path $PackageRoot 'config\config.yaml'
    $env:DEER_FLOW_EXTENSIONS_CONFIG_PATH = Join-Path $PackageRoot 'config\extensions_config.json'
    $env:DEER_FLOW_ENTERPRISE_CONFIG = Join-Path $PackageRoot 'config\enterprise.json'
    $env:DEER_FLOW_ENV_FILE = Join-Path $PackageRoot 'config\site.env'
    $env:DEER_FLOW_IDENTITY_ADAPTER = 'deerflow_enterprise.gateway:EnterpriseIdentityAdapter'
    $env:DEER_FLOW_SKILLS_PATH = Join-Path $PackageRoot 'source\skills'
    $env:TIKTOKEN_CACHE_DIR = Join-Path $PackageRoot 'runtime\tiktoken-cache'
    $env:PYTHONPATH = Join-Path $PackageRoot 'source\backend'
    $env:GATEWAY_WORKERS = '1'
    $env:WEB_CONCURRENCY = '1'
    $env:DEER_FLOW_MULTI_INSTANCE = 'false'
    $env:DEER_FLOW_INTERNAL_GATEWAY_BASE_URL = 'http://127.0.0.1:8102'
    $env:NEXT_TELEMETRY_DISABLED = '1'
}

function Assert-OwnProcess($record) {
    $process = Get-Process -Id $record.pid -ErrorAction SilentlyContinue
    if ($null -eq $process) { return $null }
    if ($process.StartTime.ToUniversalTime().ToString('o') -ne $record.started) { throw 'PID was reused; refusing to stop it.' }
    $actualPath = [System.IO.Path]::GetFullPath($process.Path)
    $prefix = $PackageRoot.TrimEnd('\') + '\'
    if (-not $actualPath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Process is outside this package; refusing to stop it.' }
    return $process
}
