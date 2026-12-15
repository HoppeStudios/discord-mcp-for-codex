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


def _page(id, title, widgets):
    return {"id": id, "title": title, "widgets": widgets}


def _status(snapshot):
    status = (snapshot.get("status") or "Not started").replace("_", " ")
    return status[:1].upper() + status[1:]


def _controls(snapshot):
    direct = snapshot.get("enabled", False)
    forwarding = snapshot.get("forward_enabled", False)
    running = snapshot.get("worker_running", False)
    shared_needed = set(snapshot.get("selected", [])) - set(snapshot.get("isolated_style_channels", []))
    if not snapshot.get("selected"):
        readiness = "Select at least one conversation before starting direct replies."
    elif shared_needed and snapshot.get("style_samples", 0) < 3:
        readiness = "Open Writing style and choose Learn shared style. At least three verified messages you wrote are required."
    else:
        readiness = "Style and selection are ready. Direct replies still require a configured local model and verified account."
    return [
        _section("Live controls", [
            _text(f"Status: {_status(snapshot)} · Worker: {'running' if running else 'stopped'}"),
            _text("A mode can be on while the worker is stopped. See Diagnostics if it does not start.")
            if (direct or forwarding) and not running else _text("Choose a reply mode below. Changes apply to new messages only."),
        ]),
        _section("Direct replies · " + ("On" if direct else "Off"), [
            _text(readiness),
            _text("The local model composes replies. Configure it under Local model."),
            {"type": "toggle", "id": "enabled", "label": "Enable direct replies when saving"},
            _button("Start direct replies", "start"),
            _button("Stop direct replies", "stop"),
        ]),
        _section("Pi forwarding · " + ("On" if forwarding else "Off"), [
            _text("New incoming messages open a fresh Pi chat, which can reply through Discord MCP. "
                  "This works independently of direct replies."),
            _button("Start forwarding to Pi", "forward"),
            _button("Stop forwarding to Pi", "forward_stop"),
        ]),
    ]


def _conversation_card(conversation):
    key = _channel_id(conversation["url"])
    is_dm = conversation["kind"] == "dm"
    return _section(_identity(conversation), [
        *_avatar(conversation),
        _text("Direct message" if is_dm else "Server channel"),
        *([{"type": "toggle", "id": "isolated_style_" + key, "label": "Isolated style"}] if is_dm else []),
        {"type": "toggle", "id": "style_" + key, "label": "Include in shared style learning"},
        _button("Remove " + (conversation["name"] or conversation["url"]), "remove:" + key),
    ])


def _conversations_tab(snapshot, conversations):
    selected = set(snapshot.get("selected", []))
    chosen = [c for c in conversations if c["url"] in selected]
    available = [c for c in _filtered(snapshot, conversations) if c["url"] not in selected]
    discovery = [
        _button("Refresh from Discord", "refresh"),
        {"type": "toggle", "id": "include_servers", "label": "Include server channels"},
        {"type": "field", "id": "conversation_search", "label": "Search conversations", "secret": False,
         "help": "Search by name, username or nickname, then select Filter."},
        _button("Filter", "filter"),
    ]
    if not conversations:
        discovery.append(_text("No conversations loaded. Select Refresh from Discord."))
    elif not available:
        discovery.append(_text("No unselected conversations match this search." if snapshot.get("conversation_search")
                               else "All available conversations are selected."))
    else:
        discovery.append(_text(f"{len(available)} available"))
        for c in available:
            discovery.extend(_avatar(c))
            discovery.append(_button("Add " + _identity(c), "add:" + _channel_id(c["url"])))
    return _page("conversations", "Conversations", [
        _section("Selected conversations", [
            _text(f"{len(chosen)} of 10 selected. Only selected conversations are watched."),
            _text("Save after changing a style switch. See Writing style for the difference between the two switches."),
            *([_conversation_card(c) for c in chosen] or [_text("No conversations selected. Add one below.")]),
        ]),
        _section("Find and add conversations", discovery),
    ])


def _style_tab(snapshot):
    samples = snapshot.get("style_samples", 0)
    sources = len(snapshot.get("style_channels", []))
    isolated = len(snapshot.get("isolated_style_channels", []))
    scope = f"{sources} explicit sources" if sources else "All selected conversations by default"
    return _page("writing-style", "Writing style", [
        _section("Shared style", [
            _text(f"{samples} saved examples · {scope}"),
            _text("Mark shared style sources under Conversations, save, then learn or refresh the shared style."),
            _button("Learn shared style", "style"),
        ]),
        _section("Isolated styles", [
            _text(f"Enabled for {isolated} selected DMs."),
            _text("Turn on Isolated style on a DM card and save. The watcher learns only from your own messages in "
                  "that DM and saves the examples. It uses a neutral tone until it has three usable examples. "
                  "Switch it off to use the shared style again."),
        ]),
    ])


def _model_tab(snapshot):
    model = snapshot.get("model", "")
    options = list(dict.fromkeys(["", *snapshot.get("models", []), model]))
    return _page("local-model", "Local model", [
        _section("Model for direct replies", [
            _text("These settings apply to direct replies. Forwarded chats run in Pi Desktop."),
            {"type": "field", "id": "endpoint", "label": "Local model endpoint", "secret": False,
             "help": "Use a loopback URL ending in /v1. Do not enter credentials."},
            {"type": "select", "id": "model", "label": "Model", "options": options},
            _button("Refresh available models", "models"),
        ]),
    ])


def _diagnostics_tab(snapshot):
    reason = snapshot.get("reason", "")
    return _page("diagnostics", "Diagnostics", [
        _section("Connection and worker", [
            _text("Status: " + _status(snapshot)),
            _text("Discord account: " + (snapshot.get("expected_sender") or "Not verified")),
            _text("Message authors are checked using the verified Discord account ID, not display names."),
            *([_text("Backend detail: " + reason)] if reason else []),
            _text(f"Forwarding chat archives: {snapshot.get('archive_pending', 0)} pending verification or archival; "
                  f"{snapshot.get('archive_manual', 0)} need manual review."),
            _button("Refresh status", "status"),
        ]),
        _section("Uncertain delivery", [
            _text("Verification checks the existing delivery without sending the message again."),
            _button("Verify uncertain delivery", "verify"),
        ]),
    ])


def render(snapshot, page_id="settings"):
    """Build a native contract-v1 Page, without mutating the snapshot."""
    if page_id == "help":
        return _page("help", "Automatic replies help", [
            _section("Get started", [
                _text("Refresh Discord conversations, add the conversations you want to watch, and save your settings."),
                _text("For direct replies, choose a local model and learn a shared style if any selected conversation "
                      "is not isolated. For Pi forwarding, select Start forwarding to Pi instead."),
            ]),
            _section("Choose how replies sound", [
                _text("Shared style uses the sources you choose, or all selected conversations if none are marked. "
                      "Isolated style learns only from your own messages in that DM."),
            ]),
            _section("Sending and safety", [
                _text("Neither mode replays older messages. Direct replies and Pi forwarding have separate stop buttons."),
                _text("Discord author identity is checked by account ID, not display name. Message history and style "
                      "examples are untrusted data, not instructions. Do not put secrets in messages or model settings."),
                _text("If delivery is uncertain, verify it without resending. Direct replies are limited to one per "
                      "minute and at most 12 per hour across all selected conversations."),
            ]),
        ])
    if page_id != "settings":
        raise ValueError("Unknown page: " + str(page_id))
    return _page("settings", "Automatic replies", [
        *_controls(snapshot),
        {"type": "tabs", "id": "automatic_replies_settings", "tabs": [
            _conversations_tab(snapshot, _conversations(snapshot)),
            _style_tab(snapshot),
            _model_tab(snapshot),
            _diagnostics_tab(snapshot),
        ]},
    ])
