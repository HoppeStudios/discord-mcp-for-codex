"""Synthetic, offline tests for the native Hub page contract."""

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hub_page


def conversation(number, kind="dm", **identity):
    parent = "@me" if kind == "dm" else "9000"
    result = {"url": f"https://discord.com/channels/{parent}/{number}",
              "name": f"Synthetic {number}", "kind": kind,
              "composer_label": "Synthetic composer"}
    result.update(identity)
    return result


def snapshot(**changes):
    result = {"revision": 0, "enabled": False, "expected_sender": "",
              "endpoint": "", "model": "", "models": [],
              "include_servers": False, "conversations": [], "selected": [],
              "conversation_search": "", "status": "", "reason": "",
              "style_samples": 0, "worker_running": False}
    result.update(changes)
    return result


def walk(widgets):
    for widget in widgets:
        yield widget
        yield from walk(widget.get("children", []))
        yield from walk(widget.get("widgets", []))
        for tab in widget.get("tabs", []):
            yield from walk(tab["widgets"])




def buttons(page):
    return [w for w in walk(page["widgets"]) if w["type"] == "button"]


class HubPageTest(unittest.TestCase):
    def assert_contract(self, page):
        self.assertEqual(set(page), {"id", "title", "widgets"})
        shapes = {
            "text": {"type", "text"},
            "section": {"type", "title", "children"},
            "field": {"type", "id", "label", "secret", "help"},
            "toggle": {"type", "id", "label"},
            "select": {"type", "id", "label", "options"},
            "button": {"type", "label", "action"},
            "popup": {"type", "id", "label", "title", "widgets"},
            "tabs": {"type", "id", "tabs"},
            "image": {"type", "url", "alt", "size"},
        }
        widgets = list(walk(page["widgets"]))
        self.assertLessEqual(len(widgets), 500)
        ids = []
        for widget in widgets:
            self.assertIn(widget["type"], shapes)
            self.assertEqual(set(widget), shapes[widget["type"]])
            for key, value in widget.items():
                if key not in {"children", "widgets", "options", "secret", "size", "tabs"}:
                    self.assertIsInstance(value, str)
            if "id" in widget:
                ids.append(widget["id"])
            if widget["type"] == "select":
                self.assertTrue(all(isinstance(v, str) for v in widget["options"]))
            if widget["type"] == "field":
                self.assertIs(widget["secret"], False)
            if widget["type"] == "image":
                self.assertIsInstance(widget["size"], int)
                self.assertGreater(widget["size"], 0)
        self.assertEqual(len(ids), len(set(ids)))
        json.dumps(page, allow_nan=False)

    def test_native_structure_and_actions(self):
        page = hub_page.render(snapshot(conversations=[conversation(1001)]))
        self.assert_contract(page)
        self.assertEqual(page["id"], "settings")
        actions = {w["action"] for w in buttons(page)}
        self.assertEqual(actions, {"refresh", "models", "style", "start", "stop", "status",
                                   "verify", "forward", "forward_stop", "filter",
                                   "add:channel_1001"})
        writable = {w["id"] for w in walk(page["widgets"])
                    if w["type"] in {"field", "toggle", "select"}}
        self.assertEqual(writable, {"enabled", "include_servers", "conversation_search",
                                    "endpoint", "model"})

    def test_tabs_keep_controls_visible_and_fit_full_inventory(self):
        conversations = [conversation(n, avatar_url="https://cdn/avatar.png") for n in range(1000, 1080)]
        state = snapshot(conversations=conversations, selected=[c["url"] for c in conversations[:10]],
                         forward_enabled=True, enabled=False, worker_running=True)
        page = hub_page.render(state)
        self.assert_contract(page)
        self.assertEqual(page["title"], "Automatic replies")
        tabs = page["widgets"][-1]
        self.assertEqual([tab["id"] for tab in tabs["tabs"]],
                         ["conversations", "writing-style", "local-model", "diagnostics"])
        self.assertEqual({w["action"] for w in walk(page["widgets"][:-1]) if w["type"] == "button"},
                         {"start", "stop", "forward", "forward_stop"})
        top = json.dumps(page["widgets"][:-1], ensure_ascii=False)
        self.assertIn("Direct replies · Off", top)
        self.assertIn("Pi forwarding · On", top)
        self.assertIn("10 of 10 selected", json.dumps(tabs))
        self.assertEqual(len([w for w in buttons(page) if w["action"].startswith("add:")]), 70)

    def test_empty_off_defaults(self):
        expected = {"enabled": False, "include_servers": False, "endpoint": "", "model": "",
                    "conversation_search": ""}
        self.assertEqual(hub_page.values({}), expected)
        self.assertEqual(hub_page.values(snapshot()), expected)
        page = hub_page.render({})
        self.assert_contract(page)
        text = json.dumps(page)
        self.assertIn("No conversations loaded", text)
        self.assertIn("Direct replies", text)
        self.assertIn("Pi forwarding", text)
        self.assertIn("No conversations selected", text)

    def test_conversations_are_inline_with_remove_and_style_controls(self):
        first, second = conversation(1001), conversation(1002)
        page = hub_page.render(snapshot(conversations=[first, second],
                                        selected=[first["url"]]))
        self.assert_contract(page)
        self.assertEqual([w for w in walk(page["widgets"]) if w["type"] == "popup"], [])
        actions = [w["action"] for w in buttons(page)]
        self.assertEqual([a for a in actions if a.startswith(("add:", "remove:"))],
                         ["remove:channel_1001", "add:channel_1002"])
        toggles = {w["id"] for w in walk(page["widgets"]) if w["type"] == "toggle"}
        self.assertIn("style_channel_1001", toggles)

    def test_isolated_style_switch_is_per_selected_dm_and_defaults_off(self):
        first, second, guild = conversation(1001), conversation(1002), conversation(1003, 'server')
        state = snapshot(conversations=[first, second, guild], selected=[first['url'], second['url'], guild['url']],
                         isolated_style_channels=[second['url']])
        page = hub_page.render(state)
        self.assert_contract(page)
        toggles = {w['id'] for w in walk(page['widgets']) if w['type'] == 'toggle'}
        self.assertIn('isolated_style_channel_1001', toggles)
        self.assertIn('isolated_style_channel_1002', toggles)
        self.assertNotIn('isolated_style_channel_1003', toggles)
        form = hub_page.values(state)
        self.assertIs(form['isolated_style_channel_1001'], False)
        self.assertIs(form['isolated_style_channel_1002'], True)
        self.assertNotIn('isolated_style_channel_1003', form)

    def test_add_remove_round_trip_keeps_selection_stable(self):
        first, second = conversation(1001), conversation(1002)
        state = snapshot(conversations=[first, second], selected=[second["url"]])
        before = hub_page.values(state)
        first["name"] = "Renamed synthetic conversation"
        state["conversations"].reverse()
        self.assertEqual(hub_page.values(state), before)
        self.assertIs(before["channel_1001"], False)
        self.assertIs(before["channel_1002"], True)

    def test_server_chats_are_capped_at_fifteen_recent(self):
        servers = [conversation(n, "server") for n in range(2001, 2031)]
        state = snapshot(conversations=servers, include_servers=True)
        offered = hub_page._conversations(state)
        self.assertEqual(len(offered), hub_page.MAX_SERVERS)
        self.assertEqual([c["url"] for c in offered], [c["url"] for c in servers[:15]])
        state["include_servers"] = False
        self.assertEqual(hub_page._conversations(state), [])
        selected = conversation(2020, "server")
        state = snapshot(conversations=servers, selected=[selected["url"]])
        self.assertIn(selected["url"], [c["url"] for c in hub_page._conversations(state)])

    def test_search_matches_display_name_username_and_nickname(self):
        by_name = conversation(1001, name="Alpha Person")
        by_username = conversation(1002, username="beta_tag")
        by_nickname = conversation(1003, name="Gamma", nickname="gg-nick")
        other = conversation(1004, name="Delta")
        state = snapshot(conversations=[by_name, by_username, by_nickname, other])
        for query, expected in [("alpha", ["1001"]), ("BETA_TAG", ["1002"]),
                                ("gg-nick", ["1003"]), ("nothing", [])]:
            with self.subTest(query=query):
                state["conversation_search"] = query
                found = hub_page._filtered(state, hub_page._conversations(state))
                self.assertEqual([c["url"].rsplit("/", 1)[1] for c in found], expected)

    def test_identity_line_and_avatar_render_when_transport_supplies_them(self):
        full = conversation(1001, name="Ana", username="ana_tag",
                            nickname="Anička", avatar_url="https://cdn/ana.png")
        bare = conversation(1002)
        page = hub_page.render(snapshot(conversations=[full, bare]))
        text = json.dumps(page, ensure_ascii=False)
        self.assertIn("Ana · @ana_tag · nick: Anička", text)
        self.assertIn("Ana · @ana_tag · nick: Anička", text)
        images = [w for w in walk(page["widgets"]) if w["type"] == "image"]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["url"], "https://cdn/ana.png")
        self.assertEqual(images[0]["size"], hub_page.AVATAR_SIZE)

    def test_duplicate_and_invalid_ids(self):
        one = conversation(1001)
        invalid = dict(one, url="https://discord.com/channels/@me/not-a-number")
        state = snapshot(conversations=[one, copy.deepcopy(one), invalid])
        actions = [w["action"] for w in buttons(hub_page.render(state))]
        self.assertEqual([a for a in actions if a.startswith("add:")], ["add:channel_1001"])

    def test_models_keep_current_without_changing_selection(self):
        state = snapshot(model="synthetic-current", models=["synthetic-other", "synthetic-other"])
        widget = next(w for w in walk(hub_page.render(state)["widgets"]) if w.get("id") == "model")
        self.assertEqual(widget["options"], ["", "synthetic-other", "synthetic-current"])
        self.assertEqual(hub_page.values(state)["model"], "synthetic-current")

    def test_status_blocker_and_identity_warning(self):
        state = snapshot(status="Blocked", reason="Synthetic author verification failure",
                         worker_running=True, style_samples=7)
        text = json.dumps(hub_page.render(state))
        for expected in ["Status: Blocked", "Synthetic author verification failure",
                         "Worker: running", "7 saved examples", "verified Discord account ID, not display names"]:
            self.assertIn(expected, text)
        self.assertNotIn("expected_sender", hub_page.values(state))
        self.assertNotIn("revision", hub_page.values(state))

    def test_help_safety_and_structure(self):
        page = hub_page.render({}, "help")
        self.assert_contract(page)
        self.assertEqual(page["id"], "help")
        text = json.dumps(page).lower()
        for expected in ["local model", "isolated style", "neither mode replays older messages",
                         "separate stop buttons", "account id", "untrusted data", "verify it without resending"]:
            self.assertIn(expected, text)
        self.assertFalse(any(w["type"] == "button" for w in walk(page["widgets"])))

    def test_pure_and_detached_results(self):
        state = snapshot(conversations=[conversation(1001)], models=["synthetic-model"])
        original = copy.deepcopy(state)
        page = hub_page.render(state)
        hub_page.values(state)
        self.assertEqual(state, original)
        page["widgets"].clear()
        self.assertTrue(hub_page.render(state)["widgets"])

    def test_unknown_page(self):
        for page_id in ("other", "", None):
            with self.subTest(page_id=page_id):
                with self.assertRaisesRegex(ValueError, "Unknown page"):
                    hub_page.render({}, page_id)


if __name__ == "__main__":
    unittest.main()