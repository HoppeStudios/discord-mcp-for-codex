# Native Hoppe Hub integration

## Availability

Desktop payload 0.2.10 includes application-owned Settings and Help pages and an
opt-in backend. Hub renders semantic controls with its native design system.
It does not own the backend or keep it alive.

**Own messages are recognised by the verified account.** The adapter reads the
signed-in display name from the account panel and marks a message `own` only when
its visible author equals that name, so grouped messages from other people are
never counted as yours. The username alone never qualifies as identity. The worker
send path has synthetic acceptance only.

## Installation and registration

Use the existing `scripts/install-desktop.py` procedure with the reviewed Python
runtime, unchanged receipt directory and a new empty payload directory. Update
existing registrations; never overwrite active payloads. The installer pins all
new files, the runtime and exact dependencies. No downloads, startup tasks,
worker launches, channel selections or message sends occur during installation.

Run the installed `register-hub.py --help` with the reviewed Python executable
from the central `discord_personal` stdio descriptor. The helper resolves that
descriptor dynamically and uses the stable per-user HoppeHub installation, not
Windows Help's unrelated `hh.exe` on PATH. Use `--hh` for a custom installation.
The stable entry ID is `org.hoppestudios.discord`. Existing entry revisions,
sections, notifications, launch targets and categories are preserved. Removing
the entry never stops or uninstalls the backend. Keep personal registrations out
of Git.

## Page workflow

1. Open Discord's Settings page in Hub. All channels are unselected and automation
   is off on first use. Opening the page only reads application state.
2. Refresh conversations to read the verified account and its direct-message
   DM links through registered MCP. Server links are optional: save the server
   toggle before refreshing. Discovery is not complete account history. Missing
   links require opening/exposing them in Discord yourself.
3. Select up to ten conversations yourself and save. Up to 80 discovered
   conversations are rendered, DMs first. Nothing is preselected.
4. Discover models at a credential-free loopback OpenAI-compatible `/v1` endpoint.
   No cloud inference, ambient proxy, redirect or account credential is used.
   Refresh Models prefers unbound Qwen if no valid model is already selected.
5. Learn style only when a registered transport identifies every message author
   by a verified exact profile username and bot status. At least three verified
   own samples are required. The Hub shows the path to the local JSON file under
   the personal receipt directory's auto-replies/styles folder. At most 50 short
   filtered samples are read from that file as style examples for the prompt.
   Own messages are recognised by comparing the visible author of each message
   with the display name of the signed-in account; the author header is only
   burst grouping. Style sources are a separate per-conversation selection: when
   none is chosen, learning falls back to the conversations selected for replies.
6. Start or save the explicit enabled toggle only after all guards pass. WMI
   launches an independent application process; Hub is not its supervisor. There
   is no automatic login start. Worker status uses a heartbeat. Stop invalidates
   the automation generation globally. Already submitted input cannot be recalled;
   an agent-owned draft may remain when stopped during input.
7. Forwarding is a separate opt-in. "Start forwarding" creates or reuses one
   dedicated Pi chat named Discord DM forwarding through the authenticated
   loopback PI-Desktop control plane, resolved at run time from its descriptor
   file rather than a hard-coded port. Each worker tick then hands newly arrived
   incoming messages, plus the learned style examples, to that chat as one
   prompt. Forwarding never replays history, is deduplicated by message id, and
   never sends anything to Discord. "Stop forwarding" turns it off without
   touching the reply worker.

## Forwarding chat archival

After the personal MCP verifies the exact reply in Discord history, the watcher
archives that forwarding session by its saved Pi ID. Archival is processed in
bounded batches, does not send anything, and does not change the active view.
Following uncertain transport outcomes the watcher reads Pi metadata before
another archive attempt; explicit refusals remain visible for manual review.
Unverified deliveries are never archived automatically. The Diagnostics tab
shows the number of tracked pending and manual cases.

A learned shared style stays valid when the model, endpoint or reply selection
changes without changing its effective learning sources. If those sources or
the signed-in account change, learn the style again before enabling direct
replies. Manual re-learning alone does not enable automation.

## Backend safety and recovery

State lives in an `auto-replies` subdirectory of the unchanged personal receipt
folder, never in the Hub database. Settings use optimistic revisions and durable
request fingerprints. Model/UI I/O never holds the settings lock; concurrent
settings changes preserve delivery reservations and rate limits.

An OS-owned overlap lock prevents multiple workers. Every process start or
configuration generation change establishes a fresh watermark without replying
to loaded history. Offline messages are never caught up. Each poll considers at
most five new messages per conversation; larger bursts block. There is no delayed
queue. A global 60-second minimum interval and maximum 12 replies per hour apply.
Cooldown messages are dropped rather than replayed.

Only new non-self, non-bot messages with reliable author evidence qualify.
Identity, exact route, latest message and empty composer are rechecked. Stable
request IDs bind sender, destination and source message. A durable reservation
precedes Send; a private copy of the exact request permits read-only verification.
The desktop adapter checks that reservation and enabled generation before input,
during native input checkpoints and before submission. Original receipts remain.

Pending or uncertain outcomes block further sends, including after a crash.
Verify uncertain delivery calls only `verify_personal_delivery` with the original
arguments. It never submits again and leaves automation off. Unknown results
remain pending. A desktop UI observation proves neither authoritative author,
server persistence nor recipient read status. Inspect the original receipt if
verification cannot reconcile it. Never reset IDs or switch transports.

History and style examples are JSON data in the model's user message, not system
instructions or configuration authority. The model has no tools. Replies are
short, with mention/link/control-character and sensitive-content filters. These
filters and prompting are conservative defenses, not proof that arbitrary output
cannot make unsafe commitments. No live unattended acceptance is claimed while
author identity is unsupported. Drafts, calls, sender settings and other
registrations must remain untouched.

## Local verification

Use a real reviewed Python runtime, not a non-readable Windows Store execution
alias, when installer tests hash `sys.executable`:

```text
python -B -X utf8 -m unittest discover -s scripts -p '*_test.py'
npm test
npm run smoke:test
```

Tests use synthetic UI/MCP/model fixtures, isolated temporary state, real file
locks and installer hashes. They never send Discord messages, register real
tasks or select live conversations. Installed stdio/Hub protocol checks are
separate from native Windows visual, keyboard and scaling acceptance.
