param(
    [Parameter(Mandatory = $true)][string]$JobFile,
    [switch]$Validate
)
$ErrorActionPreference = "Stop"
try {
    $descriptorPath = Join-Path $HOME ".agents\servers\discord_personal.json"
    $server = Get-Content -LiteralPath $descriptorPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($server.id -ne "discord_personal" -or $server.enabled -eq $false -or $server.transport -ne "stdio") { throw "Invalid registration" }
    if ($server.args.Count -ne 4 -or $server.args[0] -ne "-B" -or $server.args[1] -ne "-X" -or $server.args[2] -ne "utf8") { throw "Unreviewed registration" }
    $launcher = [string]$server.args[3]
    if ([IO.Path]::GetFileName($launcher) -ne "launch-desktop.py") { throw "Wrong transport" }
    $root = Split-Path -Parent $launcher
    $worker = Join-Path $root "desktop-schedule-worker.py"
    $manifest = Get-Content -LiteralPath (Join-Path $root "manifest.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.transport -ne "discord-rest") { throw "Wrong manifest" }
    foreach ($name in @("desktop-schedule-worker.py", "desktop-schedule-run.ps1", "launch-desktop.py")) {
        $expected = $manifest.files.PSObject.Properties[$name].Value
        if (-not $expected -or (Get-FileHash -LiteralPath (Join-Path $root $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) { throw "Integrity changed" }
    }
    if ([IO.Path]::GetFullPath($PSCommandPath) -ne [IO.Path]::GetFullPath((Join-Path $root "desktop-schedule-run.ps1"))) { throw "Bootstrap registration changed" }
    $job = (Resolve-Path -LiteralPath $JobFile).ProviderPath
    $pythonArgs = @("-B", "-X", "utf8", $worker, "--job", $job)
    if ($Validate) { $pythonArgs += "--validate" }
    & $server.command @pythonArgs
    exit $LASTEXITCODE
} catch {
    Write-Output '{"status":"blocked","reason":"bootstrap_registration_or_integrity_error"}'
    exit 2
}
