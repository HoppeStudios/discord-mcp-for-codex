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
6. **Provenance ships with the payload.** `scripts/build-hub-package.py` writes
   `hub-build.json` next to the sources and `scripts/install-desktop.py` copies
   it into the payload. The installer reads the working tree, not the archive, so
   the file must exist in both places or the installed build stays anonymous.
7. **A guard reason must name its cause.** A bare code such as
   `registered_tool_error` hid which tool failed and why for a whole day. Every
   reason written to `state.json` carries the tool name and the first line of the
   tool's own message.
8. **One blip is not an outage.** The worker retries a failed poll up to three
   times before it writes `status: blocked`; a single `conversation_changed`
   race with the user must not stop auto-reply until someone intervenes.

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