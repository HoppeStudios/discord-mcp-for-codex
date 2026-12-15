# The Hub verifies release provenance and the complete package before invoking this entrypoint.
param([Parameter(Mandatory=$true)][string]$RequestPath)
$ErrorActionPreference = 'Stop'
# A parent PowerShell 7 process may export an incompatible PSModulePath.
$env:PSModulePath = (Join-Path $PSHOME 'Modules') + [IO.Path]::PathSeparator + $env:PSModulePath
function Write-PrerequisiteReceipt {
    $request = Get-Content -LiteralPath $RequestPath -Raw | ConvertFrom-Json
    $package = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'hub-package.json') -Raw | ConvertFrom-Json
    if ($package.schema -ne 1 -or $package.id -cne 'org.hoppestudios.discord' -or
        $package.version -cnotmatch '^\d+\.\d+\.\d+$' -or
        $request.schema -ne 1 -or $request.id -cne $package.id -or
        $request.version -cne $package.version -or $request.action -notin @('install','update') -or
        $request.operation_id -cnotmatch '^[A-Za-z0-9_-]{1,128}$') { throw 'request_identity_invalid' }
    foreach ($value in @($request.install_root,$request.receipt_path,$request.hub_executable,$request.hub_data_dir)) {
        if (-not [IO.Path]::IsPathRooted($value) -or $value.StartsWith('\\') -or
            [IO.Path]::GetFullPath($value) -ine $value) { throw 'local_canonical_path_required' }
        $check = $value
        while ($check) {
            if (Test-Path -LiteralPath $check) {
                if ((Get-Item -LiteralPath $check -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'reparse_path_refused' }
            }
            $parent = Split-Path -Parent $check
            if ($parent -eq $check) { break }
            $check = $parent
        }
    }
    if ($request.receipt_path -in @($request.install_root,$request.hub_executable,$request.hub_data_dir)) { throw 'receipt_path_alias_refused' }
    $receipt = @{schema=1; operation_id=$request.operation_id; id=$request.id; version=$request.version;
        status='deferred'; entry_id=$request.id; installation=$request.install_root; reason='runtime_missing'}
    $directory = Split-Path -Parent $request.receipt_path
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
    $temp = Join-Path $directory ([Guid]::NewGuid().ToString() + '.tmp')
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes(($receipt | ConvertTo-Json))
    $stream = [IO.File]::Open($temp,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    if (Test-Path -LiteralPath $request.receipt_path) { [IO.File]::Replace($temp,$request.receipt_path,[NullString]::Value) }
    else { [IO.File]::Move($temp,$request.receipt_path) }
}
$descriptorPath = Join-Path $env:USERPROFILE '.agents\servers\discord_personal.json'
if (-not (Test-Path -LiteralPath $descriptorPath -PathType Leaf)) {
    Write-PrerequisiteReceipt
    exit 0
}
$descriptor = Get-Content -LiteralPath $descriptorPath -Raw | ConvertFrom-Json
if ($descriptor.id -ne 'discord_personal' -or $descriptor.enabled -eq $false -or
    -not [IO.Path]::IsPathRooted($descriptor.command) -or
    -not (Test-Path -LiteralPath $descriptor.command -PathType Leaf)) {
    Write-PrerequisiteReceipt
    exit 0
}
if ($descriptor.args.Count -ne 4 -or $descriptor.args[0] -ne '-B' -or
    $descriptor.args[1] -ne '-X' -or $descriptor.args[2] -ne 'utf8' -or
    -not [IO.Path]::IsPathRooted($descriptor.args[3]) -or
    [IO.Path]::GetFileName($descriptor.args[3]) -ne 'launch-desktop.py') {
    throw 'reviewed_registration_required'
}
$manifestPath = Join-Path (Split-Path -Parent $descriptor.args[3]) 'manifest.json'
foreach ($path in @($descriptor.command,$descriptorPath,$manifestPath)) {
    $check = Get-Item -LiteralPath $path -Force
    while ($null -ne $check) {
        if ($check.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'reparse_path_refused' }
        $check = if ($check.PSIsContainer) { $check.Parent } else { $check.Directory }
    }
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if ($manifest.transport -ne 'discord-rest' -or
    $manifest.python_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
    (Get-FileHash -LiteralPath $descriptor.command -Algorithm SHA256).Hash.ToLowerInvariant() -cne $manifest.python_sha256) {
    throw 'runtime_integrity_mismatch'
}
& $descriptor.command -B -X utf8 (Join-Path $PSScriptRoot 'scripts\hub_package_install.py') --request $RequestPath
if ($LASTEXITCODE -ne 0) { throw 'Package installation stopped; inspect the operation receipt before retrying.' }
