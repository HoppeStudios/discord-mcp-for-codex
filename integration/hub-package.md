# Hoppe Hub package (preview)

The native Hub Install catalog uses the authenticated GitHub CLI to discover this
repository's reviewed preview release. Hub verifies repository identity, the
GitHub release asset SHA-256 digest, safe extraction, and the complete
`hub-package.json` per-file manifest before executing `Install-HubPackage.ps1`.
The package does not embed tokens, settings, Python environments, or account data.

## Prerequisites and preservation

An existing reviewed `discord_personal` desktop registration and its pinned Python
runtime/dependencies are required. The package does not download a Python runtime
or guess account settings. Configure the maintained desktop transport first if
these prerequisites are absent. Existing receipts remain at their original path.
Existing Pi and central registrations are migrated only when they still match
the reviewed launcher and runtime. Hub does not read or synchronize Codex MCP
registrations. A separately managed Codex registration can keep its own payload
version; its files must not be retired while it still references them. Unrelated
registrations and shared chat history are preserved.

A running process referencing the old payload returns a durable `deferred`
receipt **before any application mutation**. No shared server is killed or
restarted. A later retry retains the same operation ID. A crash or error after
migration begins leaves an uncertain operation journal and requires inspection;
it never authorizes a blind retry. Native provider Describe is the only health
probe. There are no live Discord messages or account API calls.

The app's prior payload is not overwritten; retirement must wait until all
registration/process dependencies and unknown files have been inspected.
This package is not a backend supervisor or a separate automatic updater.
Automatic update enrollment is controlled explicitly by the Hub.

**Automatic replies remain disabled:** reliable author identity is unavailable
in the current desktop adapter. Installation does not enable automation, select
conversations, create schedules, or imply unattended replies work.

## Build and local tests

```powershell
python scripts/build-hub-package.py --output "$env:PI_SCRATCH_DIR/DiscordMcpAutoMessenger-windows-x64.zip"
python -m unittest discover -s scripts -p '*_test.py'
npm test
npm run smoke:test
```

The builder uses a fixed public file allowlist, deterministic archive metadata,
and a complete SHA-256 manifest. Publish only from a reviewed, tested source head;
retain GitHub's asset digest as the external trust boundary.
