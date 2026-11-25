. (Join-Path $PSScriptRoot 'Common.ps1')
if (-not [Environment]::Is64BitOperatingSystem) { throw 'This package requires Windows x64.' }
Import-SiteEnvironment
foreach ($name in @('site.env', 'enterprise.json')) {
    if ([System.IO.File]::ReadAllText((Join-Path $PackageRoot "config\$name")) -match 'REPLACE') { throw "Fill placeholders in config\$name first." }
}
& (Join-Path $PackageRoot 'runtime\python\python.exe') (Join-Path $PSScriptRoot 'preflight.py')
if ($LASTEXITCODE -ne 0) { throw 'Backend preflight failed.' }
& (Join-Path $PackageRoot 'runtime\node\node.exe') --version
if ($LASTEXITCODE -ne 0) { throw 'Node runtime failed.' }
Write-Host 'Local runtime checks passed. This does not validate intranet connectivity, SSO or sandbox isolation.'
