"""Synthetic, offline tests for the native Hub page contract."""

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hub_page


def conversation(number, kind="dm"):
    parent = "@me" if kind == "dm" else "9000"
    return {"url": f"https://discord.com/channels/{parent}/{number}",
            "name": f"Synthetic {number}", "kind": kind,
            "composer_label": "Synthetic composer"}


def snapshot(**changes):
    result = {"revision": 0, "enabled": False, "expected_sender": "",
              "endpoint": "", "model": "", "models": [],
              "include_servers": False, "conversations": [], "selected": [],
              "status": "", "reason": "", "style_samples": 0,
              "worker_running": False}
    result.update(changes)
    return result


def walk(widgets):
    for widget in widgets:
        yield widget
        yield from walk(widget.get("children", []))


def channels(page):
    return [w for w in walk(page["widgets"])
            if w.get("id", "").startswith("channel_")]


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
        }
        widgets = list(walk(page["widgets"]))
        self.assertLessEqual(len(widgets), 500)
        ids = []
        for widget in widgets:
            self.assertIn(widget["type"], shapes)
            self.assertEqual(set(widget), shapes[widget["type"]])
            for key, value in widget.items():
                if key not in {"children", "options", "secret"}:
                    self.assertIsInstance(value, str)
            if "id" in widget:
                ids.append(widget["id"])
            if widget["type"] == "select":
                self.assertTrue(all(isinstance(v, str) for v in widget["options"]))
            if widget["type"] == "field":
                self.assertIs(widget["secret"], False)
        self.assertEqual(len(ids), len(set(ids)))
        json.dumps(page, allow_nan=False)

    def test_native_structure_and_actions(self):
        page = hub_page.render(snapshot(conversations=[conversation(1001)]))
        self.assert_contract(page)
        self.assertEqual(page["id"], "settings")
        actions = {w["action"] for w in walk(page["widgets"]) if w["type"] == "button"}
        self.assertEqual(actions, {"refresh", "models", "style", "start", "stop", "status", "verify",
                                   "forward", "forward_stop"})
        writable = {w["id"] for w in walk(page["widgets"])
                    if w["type"] in {"field", "toggle", "select"}}
        self.assertEqual(writable, set(hub_page.values(snapshot(conversations=[conversation(1001)]))))

    def test_empty_off_defaults(self):
        expected = {"enabled": False, "include_servers": False, "endpoint": "", "model": ""}
        self.assertEqual(hub_page.values({}), expected)
        self.assertEqual(hub_page.values(snapshot()), expected)
        page = hub_page.render({})
        self.assert_contract(page)
        self.assertEqual(channels(page), [])
        text = json.dumps(page)
        self.assertIn("No conversations available", text)
        self.assertIn("Automation is off", text)
        self.assertIn("No conversations selected", text)

    def test_ids_survive_rename_and_reordering(self):
        first, second = conversation(1001), conversation(1002)
        state = snapshot(conversations=[first, second], selected=[second["url"]])
        before = hub_page.values(state)
        first["name"] = "Renamed synthetic conversation"
        state["conversations"].reverse()
        self.assertEqual(hub_page.values(state), before)
        self.assertEqual({w["id"] for w in channels(hub_page.render(state))},
                         {"channel_1001", "channel_1002"})
        self.assertIs(before["channel_1001"], False)
        self.assertIs(before["channel_1002"], True)

    def test_dm_first_servers_opt_in_and_selected_retained(self):
        server, dm, hidden = conversation(2001, "server"), conversation(1001), conversation(2002, "server")
        state = snapshot(conversations=[server, dm, hidden], selected=[server["url"]])
        self.assertEqual([w["id"] for w in channels(hub_page.render(state))],
                         ["channel_1001", "channel_2001"])
        self.assertIs(hub_page.values(state)["channel_2001"], True)
        self.assertNotIn("channel_2002", hub_page.values(state))
        state["include_servers"] = True
        self.assertEqual([w["id"] for w in channels(hub_page.render(state))],
                         ["channel_1001", "channel_2001", "channel_2002"])

    def test_bound_and_selected_priority(self):
        options = [conversation(n) for n in range(1000, 1200)]
        selected = conversation(2001, "server")
        state = snapshot(conversations=options + [selected], selected=[selected["url"]])
        page = hub_page.render(state)
        self.assert_contract(page)
        self.assertEqual(len(channels(page)), 80)
        self.assertEqual(channels(page)[-1]["id"], "channel_2001")
        self.assertIs(hub_page.values(state)["channel_2001"], True)
        self.assertEqual(len(hub_page.values(state)), 164)


    def test_style_sources_are_separate_toggles_from_reply_selection(self):
        first, second = conversation(1001), conversation(1002)
        state = snapshot(conversations=[first, second], selected=[first["url"]],
                         style_channels=[second["url"]])
        result = hub_page.values(state)
        self.assertIs(result["style_channel_1002"], True)
        self.assertIs(result["style_channel_1001"], False)
        self.assertIs(result["channel_1001"], True)
        self.assertIs(result["channel_1002"], False)
        page = hub_page.render(state)
        self.assert_contract(page)
        self.assertEqual([w["id"] for w in walk(page["widgets"])
                          if w.get("id", "").startswith("style_")],
                         ["style_channel_1001", "style_channel_1002"])
        self.assertIn("Learn style reads only your own messages", json.dumps(page))

    def test_duplicate_and_invalid_ids(self):
        one = conversation(1001)
        invalid = dict(one, url="https://discord.com/channels/@me/not-a-number")
        state = snapshot(conversations=[one, copy.deepcopy(one), invalid])
        self.assertEqual([w["id"] for w in channels(hub_page.render(state))], ["channel_1001"])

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
                         "Worker: running", "Style samples: 7",
                         "Own messages are recognised by comparing the visible author", "the display name of the signed-in account"]:
            self.assertIn(expected, text)
        self.assertNotIn("expected_sender", hub_page.values(state))
        self.assertNotIn("revision", hub_page.values(state))

    def test_help_safety_and_structure(self):
        page = hub_page.render({}, "help")
        self.assert_contract(page)
        self.assertEqual(page["id"], "help")
        text = json.dumps(page).lower()
        for expected in ["empty and off", "automatic sending", "no catchup", "uia-exposed",
                         "drafts are preserved", "verify, never resend", "untrusted data",
                         "local model", "secrets", "not solved by display names"]:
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
