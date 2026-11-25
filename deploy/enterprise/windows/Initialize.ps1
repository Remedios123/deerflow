. (Join-Path $PSScriptRoot 'Common.ps1')
& (Join-Path $PackageRoot 'runtime\python\python.exe') (Join-Path $PackageRoot 'source\deploy\enterprise\init_config.py') --source (Join-Path $PackageRoot 'source') --destination (Join-Path $PackageRoot 'config')
if ($LASTEXITCODE -ne 0) { throw 'Configuration initialization failed.' }
Write-Host 'Edit config\site.env and config\enterprise.json. The populated secrets.env must remain private.'
