"""Pure Hoppe Hub page descriptions; no backend, discovery or delivery calls."""

import re
from urllib.parse import urlsplit


MAX_CONVERSATIONS = 80


def _channel_id(url):
    """Use the final Discord channel snowflake, never its mutable label."""
    match = re.search(r"/(\d+)/?$", urlsplit(url).path)
    return "channel_" + match.group(1) if match else None


def _conversations(snapshot):
    selected = set(snapshot.get("selected", []))
    candidates = []
    seen = set()
    for conversation in snapshot.get("conversations", []):
        url = conversation["url"]
        key = _channel_id(url)
        if not key or key in seen:
            continue
        if (conversation["kind"] != "dm"
                and not snapshot.get("include_servers", False)
                and url not in selected):
            continue
        seen.add(key)
        candidates.append(conversation)
    # Reserve room for opted-in conversations, including hidden server channels.
    candidates.sort(key=lambda c: (c["url"] not in selected, c["kind"] != "dm"))
    candidates = candidates[:MAX_CONVERSATIONS]
    candidates.sort(key=lambda c: c["kind"] != "dm")
    return candidates


def values(snapshot):
    """Return only writable, flat settings for the rendered controls."""
    result = {
        "enabled": bool(snapshot.get("enabled", False)),
        "include_servers": bool(snapshot.get("include_servers", False)),
        "endpoint": snapshot.get("endpoint", ""),
        "model": snapshot.get("model", ""),
    }
    selected = set(snapshot.get("selected", []))
    style_sources = set(snapshot.get("style_channels", []))
    for conversation in _conversations(snapshot):
        key = _channel_id(conversation["url"])
        result[key] = conversation["url"] in selected
        result["style_" + key] = conversation["url"] in style_sources
    return result


def _text(text):
    return {"type": "text", "text": text}


def _section(title, children):
    return {"type": "section", "title": title, "children": children}


def _button(label, action):
    return {"type": "button", "label": label, "action": action}


def render(snapshot, page_id="settings"):
    """Build a native contract-v1 Page, without mutating the snapshot."""
    if page_id == "help":
        return {
            "id": "help", "title": "Discord help", "widgets": [
                _section("Opt-in and scope", [
                    _text("Defaults are empty and off. Enable automation and select conversations "
                          "to opt in to automatic sending. Save settings before running actions."),
                    _text("There is no catchup: old messages are not replayed. Discovery is bounded "
                          "to currently UIA-exposed links, not your complete Discord history. "
                          "At most 80 conversations are shown, DMs first. Selected server channels "
                          "remain visible when server discovery is off."),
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
                    _text("Forwarding copies new incoming messages into a dedicated Pi chat for drafting. "
                          "It is opt-in, never replays history, and never sends to Discord."),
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

    channel_widgets = [
        {"type": "toggle", "id": "include_servers", "label": "Include server channels"},
        _text("Only currently UIA-exposed links are discovered; up to 80 conversations, "
              "DMs first. Selected server channels stay visible."),
        _button("Refresh conversations", "refresh"),
    ]
    for conversation in conversations:
        label = ("DM: " if conversation["kind"] == "dm" else "Server: ")
        label += conversation["name"] or conversation["url"]
        if conversation.get("composer_label"):
            label += " — " + conversation["composer_label"]
        channel_widgets.append({"type": "toggle", "id": _channel_id(conversation["url"]),
                                "label": label})
    if not conversations:
        channel_widgets.append(_text("No conversations available. Open Discord and refresh discovery."))
    style_widgets = [
        _text("Learn style reads only your own messages from the conversations chosen here. "
              "With none chosen it falls back to the conversations selected above."),
    ]
    for conversation in conversations:
        style_widgets.append({"type": "toggle", "id": "style_" + _channel_id(conversation["url"]),
                              "label": ("DM: " if conversation["kind"] == "dm" else "Server: ")
                              + (conversation["name"] or conversation["url"])})
    if not conversations:
        style_widgets.append(_text("No conversations available. Open Discord and refresh discovery."))

    return {
        "id": "settings", "title": "Discord settings", "widgets": [
            _section("Automation", [
                {"type": "toggle", "id": "enabled", "label": "Enable automatic replies"},
                _text("Automatic sending requires opt-in. Defaults are empty and off; no catchup."),
                _text("Expected sender: " + (snapshot.get("expected_sender", "") or "Not verified")),
                _text("Own messages are recognised by comparing the visible author of each message with "
                      "the display name of the signed-in account; the author header is only burst grouping."),
            ]),
            _section("Local model", [
                {"type": "field", "id": "endpoint", "label": "Local model endpoint",
                 "secret": False, "help": "Local endpoint only; do not include secrets or credentials."},
                {"type": "select", "id": "model", "label": "Model", "options": models},
                _button("Refresh models", "models"),
                _text("Style samples: " + str(snapshot.get("style_samples", 0))),
                *([_text("Local style file: " + snapshot["style_file"])] if snapshot.get("style_file") else []),
            ]),
            _section("Style sources", style_widgets + [_button("Learn style", "style")]),
            _section("Forward to Pi chat", [
                _button("Start forwarding", "forward"),
                _button("Stop forwarding", "forward_stop"),
                _text("New messages from selected conversations are forwarded into the dedicated "
                      "Discord DM forwarding Pi chat, which drafts a reply in the learned style. "
                      "Forwarding never sends anything to Discord."),
                _text("Forwarding: " + ("on" if snapshot.get("forward_enabled", False) else "off")),
            ]),
            _section("Conversations", channel_widgets),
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
