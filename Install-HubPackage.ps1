# The Hub verifies release provenance and the complete package before invoking this entrypoint.
param([Parameter(Mandatory=$true)][string]$RequestPath)
$ErrorActionPreference = 'Stop'
$descriptorPath = Join-Path $env:USERPROFILE '.agents\servers\discord_personal.json'
if (-not (Test-Path -LiteralPath $descriptorPath -PathType Leaf)) {
    throw 'reviewed_runtime_required: configure the personal desktop MCP runtime first.'
}
$descriptor = Get-Content -LiteralPath $descriptorPath -Raw | ConvertFrom-Json
if ($descriptor.id -ne 'discord_personal' -or $descriptor.enabled -eq $false -or
    -not [IO.Path]::IsPathRooted($descriptor.command) -or
    -not (Test-Path -LiteralPath $descriptor.command -PathType Leaf)) {
    throw 'reviewed_runtime_required: the existing personal MCP runtime is unavailable.'
}
& $descriptor.command -B -X utf8 (Join-Path $PSScriptRoot 'scripts\hub_package_install.py') --request $RequestPath
if ($LASTEXITCODE -ne 0) { throw 'Package installation stopped; inspect the operation receipt before retrying.' }
