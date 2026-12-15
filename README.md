# Discord MCP for Codex

[Source](https://github.com/HoppeStudios/discord-mcp-for-codex) ·
[Releases](https://github.com/HoppeStudios/discord-mcp-for-codex/releases) ·
[Donate](https://ko-fi.com/hoppestudios)

A local stdio MCP integration with two explicit senders. **Personal messages use
the Discord REST API against the running desktop client's own session by default.**
Bot API tools are used only when explicitly selected. The client UI is never
driven, focused or switched: no UI automation, no clipboard, no injected
JavaScript and no tab change. No telemetry or startup updater is installed.
Scheduling is opt-in only: a separate explicit job is bounded to six hourly slots
and uses the same registered personal MCP.

This HoppeStudios fork starts from
[sashakang/discord-mcp-for-codex](https://github.com/sashakang/discord-mcp-for-codex)
at `b826bfd133cda45aab067090ca1a0ee92117f7aa`.
The exact original commit is recorded by Git history. The original MIT license
and Sasha Kang's copyright notice are retained in [LICENSE](LICENSE).
## Identity and access

The personal adapter captures the desktop client's own `Authorization` token once
through the client's remote-debugging endpoint, verifies it with a `/users/@me`
call and caches it under the data directory. Every later call is a plain HTTPS
request to `https://discord.com/api/v9`; the expected username is re-checked
before every submission. Recipient and content are validated against the API
route, not against on-screen controls. The client is never focused, raised,
minimized or navigated, so the conversation the user has open never changes.
Missing or expired login requires manual sign-in; capture then fails loudly
instead of falling back to the UI.

The bot has its own name, permissions and DM conversations. It cannot read your
personal account DM history or send as you. Never use a personal account token.
Discord documents [bot authentication](https://docs.discord.com/developers/reference#authentication)
and [prohibits self bots](https://support.discord.com/hc/en-us/articles/115002192352).

## Personal desktop adapter

**Acceptance status:** local safety/stdio tests, live account and history reads,
and separately authorized submissions were exercised through the registered MCP.
A send is one `POST /channels/{id}/messages`; its receipt is verified by a fresh
`GET` of the same message ID, so verification is API-level, not UI-level.

The adapter holds one OS-level lock per data directory, keeps a durable receipt
before the POST and never retries a mutating request automatically. There is no
UI fallback: if the token cannot be captured or verified, the operation stops
with `token_capture_timeout` or `token_unverified`.

Use a reviewed Python environment providing `mcp` only; `discord_api.py` uses the
standard library. The installer downloads nothing. For an existing reviewed
personal MCP registration, run `python scripts/install-desktop.py --help`, then
supply a new empty `--install-dir`, `--previous-launcher`, the unchanged
`--data-dir` and the existing `--pi-config`, `--codex-config`, and/or
`--server-descriptor`.
The launcher verifies payload/runtime hashes and exact dependency versions.
Never overwrite an active payload. Retire an old installation only after no
process or registration needs it; receipts remain in their original directory.

Read [the desktop workflow](integration/desktop-workflow.md) before live use.
Tools expose identity, recent DMs, current inspection/history, preparation,
sending and receipt verification. Content is limited to 1800 UTF-16 units without
automatic splitting. Mismatched identities/routes and uncertain receipts stop the
operation. A durable receipt precedes submission; a verified receipt means the
message was read back from the API, not that it was read by a person.
A verified receipt is API readback, not proof that a person read the message.

Validate locally with `python -m unittest discover -s scripts -p '*_test.py'` and
`python scripts/desktop-smoke.py --launcher <installed-launcher>`. Add
`--live-read` only for an authorized read of the logged-in app. Neither smoke
mode sends a message. Live sending requires separate user authorization.

`inspect_conversation(..., include_draft=True)` explicitly reads the current
draft; draft text is omitted by default. `resume_exact_draft=True` is only for
an inspected agent-owned failed draft whose exact content matches the original
non-submitted receipt. Pending/unknown receipts can never use it to resubmit.
Message content is forwarded verbatim; Discord's own markdown is preserved and no
accessibility reconstruction or emoji rewriting is applied.

### Native Hoppe Hub page (desktop payload 0.2.10)

The installed application supplies native Settings and Help pages to Hoppe Hub.
Run the installed `register-hub.py` with the reviewed Python runtime. It resolves
the existing central personal MCP descriptor and preserves an existing Hub entry.
Installation/registration never starts a worker, selects channels or sends messages.
See [the integration guide](integration/hoppe-hub.md).

**Current limitation:** the transport lists direct-message conversations only; a
guild route raises instead of being guessed. Own-style learning and automatic
sending stay blocked until conversations are selected. A UI fallback is never
used to bypass a guard. The worker send path has synthetic tests plus the
authorized live send above.

### Optional six-hour job

The installed `desktop-schedule-worker.py` and `desktop-schedule-run.ps1` provide
an explicitly authorized local Windows Task Scheduler integration. Installation
alone does not register or start a job. Keep the job JSON, sender/recipient,
message content, state and task registration outside Git.

The private job contains `schema`, `job_id`, `channel_url`, `composer_label`,
`expected_sender`, `content`, and exactly six timezone-aware `due_times`, each
one hour apart. Validate it without sending using
`python desktop-schedule-worker.py --job <private-job.json> --validate`.
The bootstrap resolves the current central registration and integrity-checked
payload dynamically; no versioned runtime path is embedded in the task script.

Each slot has one stable request ID. Identity, recipient, composer and empty
draft checks precede its one send attempt. Unknown delivery permits one read-only
verification, never another submission. A pending/blocked state, changed plan,
missed prior slot or failed guard stops the remaining job; no catch-up burst.
Windows must remain logged in with Discord accessible. The worker does not
unlock the PC or bypass unavailable input/focus.

## Legacy personal browser adapter

The following transport is retained for compatibility, not a desktop fallback.

This mode requires the installed `discord-messages` skill with its existing
`scripts/send_discord_message.py`, the dedicated `firefox_existing` registration
using its headless `codex-mcp-profile`, and the reviewed Python environment which
already provides the MCP SDK. No new Python package is downloaded by installation.
Use the exact pinned Python executable already registered for that local setup:

```powershell
.\scripts\install-browser-windows.ps1 -PythonExe 'C:\path\to\reviewed\python.exe'
```

The installer adds `discord_personal`, preserves every other MCP setting including
the optional bot, and makes personal browser messaging the skill's default. It
records hashes of the adapter, helper and Python executable plus the MCP SDK
version. The installed launcher checks them before startup. The adapter serializes
calls and uses a filesystem lock. A busy profile or stale lock stops the operation
without killing another browser or taking over desktop input.
For a reviewed upgrade use a new installation path and `-PreviousInstallDir` to
identify the existing registration exactly. Preserve processes still using the
previous payload and remove that directory once no process or registration needs
it. Do not keep an unused rollback installation.

Tools are `personal_identity`, `find_conversations`, `inspect_conversation`,
`prepare_personal_message`, `send_personal_message` and
`verify_personal_delivery`. Lookup is limited to
visible recent DM links and does not prove that absent conversations do not exist.
Before a send verify the exact route, recipient, visible account username and
composer label. Each send requires a stable request ID and exact user authorization.
Preparation only fills the first planned part and never submits it.

The original helper preserves existing drafts, splits long Unicode messages below
1800 UTF-16 units, reads back exact text and records a pending receipt before Enter.
Each part is submitted once and the same message ID must survive reload. Browser
and helper share the existing local receipt store. Sender metadata binds adapter
requests to the observed account. Unknown delivery, legacy receipts and stale locks
stop for inspection. Do not change request IDs or transports to evade them.
`verify_personal_delivery` can reconcile an existing pending receipt through
one exact visible history match by the expected author and a second reload of
the same message ID. It never submits and stops on ambiguity. This also handles
an optimistic UI message ID being replaced before persistence verification.

Browser adapter 0.3.2 reuses the already opened conversation instead of opening
it again inside the input helper. Sending verifies one exact new message and its
visible author, then reloads history. If Discord replaces an optimistic message
ID, the adapter confirms the replacement through one additional reload rather
than waiting for the obsolete ID. Normal sends need one history reload. Pending
requests can reconcile their original history baseline without another Enter.
Missing, failed or ambiguous history remains unknown and never triggers a resend.

The helper remains installed once in the existing skill. Its source is not copied
into this public fork. See [the personal workflow](integration/browser-workflow.md).

```sh
python -m unittest discover -s scripts -p '*_test.py'
```

The personal adapter tests use local fixtures only. They cover sender changes,
recipient guards, draft preservation, receipt reuse, unknown delivery, preparation,
legacy receipt stops, exact content forwarding and helper hash verification.
Live acceptance requires testing the actual installed launcher and logged-in UI.

## Optional bot setup

Create an application in the [Discord Developer Portal](https://discord.com/developers/applications),
add its bot and save the token locally. Invite it only to an authorized server.
For ordinary messaging grant View Channels, Send Messages and Read Message
History. For thread messages also grant Send Messages in Threads. Do not grant
Administrator or Manage Channels for ordinary messaging. Reading other people's
message content may require the Message Content privileged intent. Bot DMs depend
on recipient privacy, Discord policy and shared context. They are not guaranteed.

## Windows installation

This section installs the optional bot transport. Personal messaging uses the
desktop adapter installation above and requires no bot token.

Review this source and run the tests before installing. Obtain an exact supported
Node release from [nodejs.org](https://nodejs.org/en/download). Verify the official
SHA256 and Windows signature. Supply the absolute path to that reviewed node.exe:

```powershell
.\scripts\install-windows.ps1 -RuntimeExe 'C:\path\to\reviewed\node.exe'
```

The installer copies the reviewed payload, records file and runtime hashes and
adds `discord_bot` to the existing Codex config without embedding a token. It
refuses an existing registration or active installed process. It adds bot routing
to an existing `discord-messages` skill and preserves its Firefox sender and
scripts. It creates no backups, scheduled tasks or Windows Startup entries.
MCP stdio starts on demand through its registration. Updates require review and
replacement after active sessions finish, followed by the same health checks.

Enter the token in a local PowerShell terminal using the installed setup script:

```powershell
& "$([Environment]::GetFolderPath('MyDocuments'))\Codex\tools\mcp\discord-bot-mcp-0.2.0\set-bot-token.ps1"
```

The prompt hides input. Windows DPAPI encrypts the secret for the current Windows
account. The encrypted file is restricted to that account and SYSTEM and lives
outside Git and Codex config. The launcher decrypts it only into the child
process environment. Never paste tokens into chat, source, issues or logs.
Reconnect the MCP and use `bot_identity` for a read only authentication check.
Installing and verifying the server does not authorize a probe message.

## Other clients

Launch `node /absolute/path/discord-mcp.mjs` over stdio. Provide
`DISCORD_BOT_TOKEN` through a local secret manager. Sending is disabled by default.
Set `DISCORD_ALLOW_SEND=1` for an authorized bot configuration. Channel creation
is separately disabled unless `DISCORD_ALLOW_CHANNEL_CREATE=1`. The Windows
registration enables send capability and keeps channel creation disabled.
Tool availability is not permission to send unsolicited messages.

## Tools and delivery

Read tools are `bot_identity`, `list_guilds`, `list_channels`, `get_channel` and
`read_messages`. `create_dm_channel` and `read_dm_messages` can create a remote bot
DM channel. `send_message` and `send_dm` require content, destination and a stable
`request_id`. `create_text_channel` is available behind its separate gate.

Before sending, verify the bot and destination with `get_channel`. Send tools
split text into numbered messages of at most 1800 UTF-16 units while preserving
graphemes. All mentions are suppressed. They persist a receipt before each POST,
use a deterministic Discord nonce and verify the returned IDs through fresh GET
requests. `verified_by_api` means exact bot, channel and content readback passed.
It does not mean that a recipient read the message.

Repeated successful requests recheck existing message IDs without posting again.
A pending receipt returns `delivery_unknown`. A failed readback resumes using
the recorded ID. Inspect actual history before recovering unknown submissions
or stale locks. Never choose another request ID or transport to evade them.
The per request lock prevents concurrent duplicate submission. Local receipts
contain hashes and IDs rather than message text and are stored under the user's
local data directory, configurable with `DISCORD_RECEIPT_DIR`.

Requests have a fifteen second timeout and refuse redirects. Numeric snowflake
validation prevents path injection. Discord rate limit headers block subsequent
calls until the indicated time. Mutating requests are never retried automatically.
There is no claim of exactly once delivery across arbitrary failures.

See [the skill workflow](integration/bot-workflow.md) for sender selection,
preparation, recipient checks and uncertain delivery handling.

## Validation

```sh
npm test
npm run smoke:test
```

These local tests use mock Discord responses and temporary receipt directories.
They cover Unicode splitting, destination validation, disabled writes, durable
receipts, mention suppression, readback, multipart sends, retries, concurrency,
bot identity, timeouts, redirect refusal and rate limits. The smoke test checks
the actual stdio startup and tool discovery. Neither sends a Discord message.
Live bot authentication and delivery require a configured bot and separate
authorization for any actual message. Source review and malware scans provide
bounded evidence, not a guarantee that all vulnerabilities are absent.
