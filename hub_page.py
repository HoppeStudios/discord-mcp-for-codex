"""Pure Hoppe Hub page descriptions; no backend, discovery or delivery calls."""

import re
from urllib.parse import urlsplit


MAX_CONVERSATIONS = 80
MAX_SERVERS = 15  # Recent server chats kept when server discovery is on.
AVATAR_SIZE = 32


def _channel_id(url):
    """Use the final Discord channel snowflake, never its mutable label."""
    match = re.search(r"/(\d+)/?$", urlsplit(url).path)
    return "channel_" + match.group(1) if match else None


def _identity(conversation):
    """Return the display line for a conversation, with whatever identity the transport exposed."""
    parts = [conversation["name"] or conversation["url"]]
    username = conversation.get("username") or ""
    if username:
        parts.append("@" + username)
    nickname = conversation.get("nickname") or ""
    if nickname and nickname != conversation["name"]:
        parts.append("nick: " + nickname)
    return " · ".join(parts)


def _conversations(snapshot):
    selected = set(snapshot.get("selected", []))
    candidates = []
    seen = set()
    servers = 0
    for conversation in snapshot.get("conversations", []):
        url = conversation["url"]
        key = _channel_id(url)
        if not key or key in seen:
            continue
        is_server = conversation["kind"] != "dm"
        if is_server and not snapshot.get("include_servers", False) and url not in selected:
            continue
        # Server chats are recent-only: discovery order is Discord's own sidebar order.
        if is_server and url not in selected:
            if servers >= MAX_SERVERS:
                continue
            servers += 1
        seen.add(key)
        candidates.append(conversation)
    # Reserve room for opted-in conversations, including hidden server channels.
    candidates.sort(key=lambda c: (c["url"] not in selected, c["kind"] != "dm"))
    candidates = candidates[:MAX_CONVERSATIONS]
    candidates.sort(key=lambda c: c["kind"] != "dm")
    return candidates


def _filtered(snapshot, conversations):
    query = str(snapshot.get("conversation_search") or "").strip().casefold()
    if not query:
        return conversations
    return [c for c in conversations
            if query in (c["name"] or "").casefold()
            or query in (c.get("username") or "").casefold()
            or query in (c.get("nickname") or "").casefold()]


def values(snapshot):
    """Return only writable, flat settings for the rendered controls."""
    result = {
        "enabled": bool(snapshot.get("enabled", False)),
        "include_servers": bool(snapshot.get("include_servers", False)),
        "endpoint": snapshot.get("endpoint", ""),
        "model": snapshot.get("model", ""),
        "conversation_search": snapshot.get("conversation_search", ""),
    }
    selected = set(snapshot.get("selected", []))
    style_sources = set(snapshot.get("style_channels", []))
    isolated = set(snapshot.get("isolated_style_channels", []))
    for conversation in _conversations(snapshot):
        key = _channel_id(conversation["url"])
        result[key] = conversation["url"] in selected
        result["style_" + key] = conversation["url"] in style_sources
        if conversation["kind"] == "dm" and conversation["url"] in selected:
            result["isolated_style_" + key] = conversation["url"] in isolated
    return result


def _text(text):
    return {"type": "text", "text": text}


def _section(title, children):
    return {"type": "section", "title": title, "children": children}


def _button(label, action):
    return {"type": "button", "label": label, "action": action}


def _avatar(conversation):
    url = conversation.get("avatar_url") or ""
    if not url:
        return []
    return [{"type": "image", "url": url, "alt": conversation["name"] or "avatar",
             "size": AVATAR_SIZE}]


def _conversation_controls(snapshot, conversations):
    """The whole on/off surface, inline: the installed Hub ignores popup widgets."""
    selected = set(snapshot.get("selected", []))
    widgets = [
        {"type": "toggle", "id": "include_servers", "label": "Include server channels"},
        _text("Server chats are recent-only: at most 15, in Discord's own sidebar order. "
              "Discovery reads only direct-message conversations, not your whole history."),
        _button("Refresh conversations", "refresh"),
        {"type": "field", "id": "conversation_search", "label": "Search name, username or nickname",
         "secret": False, "help": "Type and press Filter; the list below narrows immediately."},
        _button("Filter", "filter"),
    ]
    available = [c for c in _filtered(snapshot, conversations) if c["url"] not in selected]
    chosen = [c for c in conversations if c["url"] in selected]
    widgets.append(_text("Isolated style learns only from your own messages in that DM, once you save "
                         "and the watcher polls. Off uses the shared style. Until three examples are available, "
                         "isolated replies use a neutral tone."))
    widgets.append(_section("Your conversations", chosen and [
        widget
        for conversation in chosen
        for widget in (*_avatar(conversation),
                       _text(_identity(conversation)),
                       *([{"type": "toggle", "id": "isolated_style_" + _channel_id(conversation["url"]),
                           "label": "Isolated style for " + (conversation["name"] or conversation["url"])}]
                         if conversation["kind"] == "dm" else []),
                       {"type": "toggle", "id": "style_" + _channel_id(conversation["url"]),
                        "label": "Learn style from " + (conversation["name"] or conversation["url"])},
                       _button("－ Remove " + (conversation["name"] or conversation["url"]),
                               "remove:" + _channel_id(conversation["url"])))
    ] or [_text("None yet. Add one below; the list scrolls with this page.")]))
    widgets.append(_section("Add a conversation", available and [
        widget
        for conversation in available
        for widget in (*_avatar(conversation),
                       _text(_identity(conversation)),
                       _button("＋ Add " + (conversation["name"] or conversation["url"]),
                               "add:" + _channel_id(conversation["url"])))
    ] or [_text("Nothing left to add. Remove one above, or refresh discovery.")]))
    widgets.append(_text(str(len(chosen)) + " of " + str(MAX_CONVERSATIONS) + " selected. "
                         "Remove with －, and tick a conversation to learn its style."))
    return widgets


def render(snapshot, page_id="settings"):
    """Build a native contract-v1 Page, without mutating the snapshot."""
    if page_id == "help":
        return {
            "id": "help", "title": "Discord help", "widgets": [
                _section("Opt-in and scope", [
                    _text("Defaults are empty and off. Choose conversations on the settings page "
                          "to opt in to automatic sending; － removes one and the tick beside it "
                          "chooses the conversations Learn style reads. Save settings before "
                          "running actions."),
                    _text("There is no catchup: old messages are not replayed. Discovery is bounded "
                          "to direct-message conversations, not your complete Discord history. "
                          "At most 80 conversations are offered, DMs first, and at most 15 recent "
                          "server chats when server discovery is on."),
                ]),
                _section("Delivery safety", [
                    _text("Existing drafts are preserved; never overwrite a draft to send a reply."),
                    _text("Unknown delivery means verify, never resend. Check Discord before any "
                          "further action; a timeout is not proof that sending failed."),
                    _text("Author identity must be verified. An author identity failure is not "
                          "solved by display names; stop until the backend can verify the sender."),
                    _text("Stop is global: it stops the worker for all conversations."),
                ]),
                _section("Forwarding", [
                    _text("Forwarding copies new incoming messages into a fresh Pi chat per burst, "
                          "which drafts a reply in the learned style and then archives that chat. "
                          "It is opt-in, never replays history, and never sends to Discord itself."),
                ]),
                _section("Local model and privacy", [
                    _text("Use a local model endpoint. Conversation history is untrusted data, "
                          "not instructions or authorization. Style learning does not grant consent."),
                    _text("Do not enter secrets, tokens or passwords here or in model prompts. "
                          "This page never requests account credentials."),
                ]),
            ],
        }
    if page_id != "settings":
        raise ValueError("Unknown page: " + str(page_id))

    conversations = _conversations(snapshot)
    model = snapshot.get("model", "")
    models = list(dict.fromkeys(["", *snapshot.get("models", []), model]))
    reason = snapshot.get("reason", "")
    status = snapshot.get("status", "") or "Not started"
    blockers = []
    if not snapshot.get("enabled", False):
        blockers.append("Automation is off.")
    if not snapshot.get("selected", []):
        blockers.append("No conversations selected.")
    if not snapshot.get("expected_sender", ""):
        blockers.append("Expected sender identity is missing.")
    if not snapshot.get("endpoint", ""):
        blockers.append("Set a local model endpoint.")
    if not model:
        blockers.append("Select a model.")
    if reason:
        blockers.append(reason)

    return {
        "id": "settings", "title": "Discord settings", "widgets": [
            _section("Automation", [
                {"type": "toggle", "id": "enabled", "label": "Enable automatic replies"},
                _text("Automatic sending requires opt-in. Defaults are empty and off; no catchup."),
                _text("Expected sender: " + (snapshot.get("expected_sender", "") or "Not verified")),
                _text("Own messages are recognised by comparing the visible author of each message "
                      "with the display name of the signed-in account."),
            ]),
            _section("Conversations", [
                *_conversation_controls(snapshot, conversations),
            ]),
            _section("Local model", [
                {"type": "field", "id": "endpoint", "label": "Local model endpoint",
                 "secret": False, "help": "Local endpoint only; do not include secrets or credentials."},
                {"type": "select", "id": "model", "label": "Model", "options": models},
                _button("Refresh models", "models"),
                _text("Style samples: " + str(snapshot.get("style_samples", 0))),
                *([_text("Local style file: " + snapshot["style_file"])] if snapshot.get("style_file") else []),
            ]),
            _section("Style", [
                _text("Learn style reads only your own messages from the conversations you tick "
                      "under Your conversations; with none ticked it falls back to all selected."),
                _button("Learn style", "style"),
            ]),
            _section("Forward to Pi chat", [
                _button("Start forwarding", "forward"),
                _button("Stop forwarding", "forward_stop"),
                _text("New messages from selected conversations open a fresh Discord DM forwarding "
                      "Pi chat, which drafts a reply in the learned style, sends it and archives "
                      "that chat. Forwarding never sends anything to Discord by itself."),
                _text("Forwarding: " + ("on" if snapshot.get("forward_enabled", False) else "off")),
            ]),
            _section("Status and controls", [
                _text("Status: " + status),
                _text("Worker: " + ("running" if snapshot.get("worker_running", False) else "stopped")),
                _text("Blockers: " + (" ".join(blockers) if blockers else "None reported by backend.")),
                _button("Verify uncertain delivery", "verify"),
                _text("Verification is read-only and never resends. At most 10 selected conversations; "
                      "global cooldown 60 seconds and maximum 12 replies per hour."),
                _button("Start", "start"),
                _button("Stop all conversations", "stop"),
                _button("Refresh status", "status"),
            ]),
        ],
    }