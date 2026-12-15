# Version and payload provenance

Every installed payload must be traceable to the exact commit it was built from.
This rule exists because a fix once looked "lost" when it had only never been
applied to the read path, and nothing in the installation said which code was
running.

## Rules

1. **One version, two places, always together.** `VERSION` in
   `scripts/build-hub-package.py` and `scripts/hub_package_install.py` must be
   bumped in the same commit. A mismatch means the installer rejects the package.
2. **Never reuse a version.** `destination_not_empty` blocks reinstalling into an
   existing payload directory, so every install gets a fresh number.
3. **Build from a clean tree.** Commit first, then build. `hub-build.json`
   records `commit`, `branch` and `dirty`; a payload with `"dirty": true` was
   built from unreviewed edits and must be rebuilt before it is trusted.
4. **The receipt names the version.** After install,
   `%LOCALAPPDATA%\HoppeHub\package-adapters\discord\receipt-<version>.json` and
   `operation.json` must agree with the version you intended.
5. **Provenance is read back, never assumed.** To answer "which fix is running?",
   read `payloads\<version>\hub-build.json`, not the folder name.

## Checking for a lost fix

Do not compare folder names. Compare content:

```powershell
$p = "$env:LOCALAPPDATA\Programs\HoppeHubApps\org.hoppestudios.discord\payloads"
Get-ChildItem $p -Directory | ForEach-Object {
  foreach ($f in 'desktop_adapter.py','desktop_input.py','auto_reply.py') {
    $fp = Join-Path $_.FullName $f
    if (Test-Path $fp) { "$($_.Name) $f $((Get-FileHash $fp).Hash.Substring(0,8))" }
  }
}
```

A fix is lost only when the hash of the file that holds it stops changing
between the version that had it and the installed version.

## Focus rule

Invoking a Discord sidebar link activates the Discord window. Every adapter
entry point therefore runs inside `DesktopAdapter.session()`, which records the
foreground window before touching Discord and hands it back afterwards
(`WindowsUI.release_foreground`). A new read or write path that does not go
through `session()` steals the user's focus by construction.