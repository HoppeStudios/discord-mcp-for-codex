# Collaboration

This is a public MIT licensed fork. Preserve the upstream copyright and history.
Commit and push verified changes directly to the default branch; explicit user consent
for pushes and merges is not required. Use review branches and pull requests when
the user asks for review. Keep secrets, receipts, machine paths, browser

Run `npm test` and `npm run smoke:test`. They must remain local and require no
token. Installing or testing is not authorization for a real Discord message.
Use only bot authentication for API calls. Personal messages use the Discord REST
adapter by default; see integration/desktop-workflow.md. Never drive the client UI
or expose account API tools. The bot is only an explicitly chosen sender.
Preserve stable request IDs,
unknown delivery stops, recipient verification and mention suppression.

Review pinned runtime provenance before deployment. No automatic updater or
Windows autostart is needed. Reuse the existing MCP registration during updates,
preserve its settings and defer replacement while its process is active. Verify
the replacement and remove superseded installations only after checking process
and registration dependencies. Do not create rollback copies.

For personal adapter changes also run `python -m unittest discover -s scripts -p '*_test.py'`.
The desktop adapter uses the pinned Python MCP SDK only; `discord_api.py` is standard library.
Verify actual installed payload/runtime/dependency hashes and preserve original
receipts, sender checks, user drafts and unrelated registrations. Legacy browser
helper/profile checks apply only to that separately selected transport. Scheduling
requires an explicit private six-slot plan and the registered MCP, never direct
adapter invocation. Send live messages and register real tasks when the request
calls for them; no separate authorization is needed, but confirm the destination and report delivery.
