import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pi_bridge import ensure_session


class FakeBridge:
    def __init__(self, listing, created):
        self.listing, self.created, self.calls = listing, created, []

    def call(self, tool, arguments):
        self.calls.append((tool, arguments))
        return self.listing if tool == 'pi_session_list' else self.created


class EnsureSessionTests(unittest.TestCase):
    def test_reuses_an_existing_chat_with_the_same_title(self):
        bridge = FakeBridge({'sessions': [{'id': 'aaa', 'title': 'Other'},
                                          {'id': 'bbb', 'title': 'Discord DM forwarding'}]}, {})
        self.assertEqual(ensure_session(bridge, 'Discord DM forwarding'), 'bbb')
        self.assertEqual([tool for tool, _ in bridge.calls], ['pi_session_list'])

    def test_creates_once_and_reads_the_nested_session_id(self):
        bridge = FakeBridge({'sessions': []}, {'session': {'id': 'ccc'}})
        self.assertEqual(ensure_session(bridge, 'Discord DM forwarding', 'model-x'), 'ccc')
        self.assertEqual(bridge.calls[1][1], {'title': 'Discord DM forwarding', 'mode': 'agent',
                                              'modelId': 'model-x'})

    def test_reports_a_fixed_reason_when_no_id_comes_back(self):
        bridge = FakeBridge({'sessions': []}, {'session': {}})
        with self.assertRaises(ValueError) as caught:
            ensure_session(bridge, 'Discord DM forwarding')
        self.assertEqual(str(caught.exception), 'pi_session_unavailable')


if __name__ == '__main__':
    unittest.main()