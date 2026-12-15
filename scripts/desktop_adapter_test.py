"""Local synthetic REST fixtures only. No Discord process, network or live sends."""
import asyncio
import contextlib
import copy
import json
from pathlib import Path
import sys
import tempfile
import time
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop_adapter import DesktopAdapter, empty, valid_route, exclusive, execute, checkpoint

URL = 'https://discord.com/channels/@me/123456789012345678'
OTHER = 'https://discord.com/channels/@me/234567890123456789'
LABEL = 'Message @Recipient'
ARGS = (URL, LABEL, 'owner.test', 'Ahoj! đź™‚', 'fixture-1')
CHANNEL = '123456789012345678'


def snowflake(offset_ms=0):
    """A real-shaped Discord snowflake so id ordering and timestamps behave."""
    return str(((int(time.time() * 1000) - 1420070400000 + offset_ms) << 22))


class FakeAPI:
    """Fundamental REST transport stand-in: same four methods the adapter calls."""

    def __init__(self):
        self.username = 'owner.test'
        self.sent = 0
        self.history = []
        self.channel_list = [{'id': CHANNEL, 'type': 1, 'recipients': [{'global_name': 'Recipient'}]},
                         {'id': '234567890123456789', 'type': 1, 'recipients': [{'username': 'teammate'}]},
                         {'id': '345678901234567890', 'type': 3, 'recipients': [{'username': 'group'}]}]
        self.calls = []
        self.show_message = True
        self.fail_send = None
        self.after_send = None

    def call(self, method, path, **kwargs):
        self.calls.append((method, path))
        if path == '/users/@me':
            return {'username': self.username, 'id': '320637840310534154'}
        raise AssertionError('unexpected path ' + path)

    def channels(self):
        return copy.deepcopy(self.channel_list)

    def messages(self, channel_id, limit):
        return copy.deepcopy(self.history[-limit:])

    def send(self, channel_id, content):
        self.calls.append(('POST', channel_id))
        if self.fail_send is not None:
            raise self.fail_send
        self.sent += 1
        if self.show_message:
            self.history.append({'id': snowflake(), 'content': content,
                                  'author': {'global_name': 'Owner'}, 'timestamp': None})
        if self.after_send is not None:
            self.after_send()
        return {'id': self.history[-1]['id'] if self.show_message else '0'}

    def channel_id(self, url):
        from discord_api import CHANNEL_ID
        match = CHANNEL_ID.search(url)
        if not match:
            raise ValueError('no channel id')
        return match.group(1)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.api = FakeAPI()
        self.adapter = DesktopAdapter(self.api, self.temp.name, lambda _: contextlib.nullcontext())

    def test_identity_never_writes(self):
        identity = self.adapter.personal_identity()
        self.assertFalse(identity['browser_required'])
        self.assertEqual(identity['transport'], 'discord-rest')
        self.assertEqual(self.api.sent, 0)

    def test_read_limit(self):
        self.api.history = [{'id': str(i + 1), 'content': str(i)} for i in range(70)]
        self.assertEqual(len(self.adapter.read_messages(URL, 'owner.test', 60)['messages']), 60)
        for limit in [0, 101, True]:
            with self.assertRaises(ValueError):
                self.adapter.read_messages(URL, 'owner.test', limit)

    def test_sender_mismatch(self):
        self.api.username = 'other.user'
        with self.assertRaisesRegex(RuntimeError, 'sender_mismatch'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.api.sent, 0)

    def test_inspect_reports_no_composer_and_no_draft(self):
        result = self.adapter.inspect_conversation(URL, 'owner.test')
        self.assertIsNone(result['composer_label'])
        self.assertIsNone(result['draft_present'])
        self.assertEqual(result['transport'], 'discord-rest')
        self.assertNotIn('draft_text', result)
        self.assertEqual(self.adapter.inspect_conversation(URL, 'owner.test', include_draft=True)['draft_text'], None)

    def test_prepare_does_not_send_but_leaves_a_receipt(self):
        self.assertEqual(self.adapter.deliver(*ARGS, prepare=True)['status'], 'prepared_not_sent')
        self.assertEqual(self.api.sent, 0)
        receipt = json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(receipt['status'], 'prepared_not_sent')

    def test_send_uses_one_rest_post(self):
        result = self.adapter.deliver(*ARGS)
        self.assertEqual(result['status'], 'sent')
        self.assertEqual(self.api.sent, 1)
        self.assertIn(('POST', CHANNEL), self.api.calls)

    def test_repeat_never_resends(self):
        first = self.adapter.deliver(*ARGS)
        second = self.adapter.deliver(*ARGS)
        self.assertEqual(second['status'], 'sent')
        self.assertTrue(second['request_receipt_preserved'])
        self.assertEqual(self.api.sent, 1)

    def test_pending_does_not_resend(self):
        self.api.show_message = False
        self.assertEqual(self.adapter.deliver(*ARGS)['status'], 'sent')
        self.api.history = []
        self.assertEqual(self.adapter.deliver(*ARGS, verify=True)['status'], 'delivery_unknown')
        self.assertEqual(self.api.sent, 1)

    def test_verify_missing_never_submits(self):
        with self.assertRaisesRegex(RuntimeError, 'receipt_missing'):
            self.adapter.deliver(*ARGS, verify=True)
        self.assertEqual(self.api.sent, 0)

    def test_changed_request_rejected(self):
        self.adapter.deliver(*ARGS)
        other = list(ARGS)
        other[3] = 'different'
        with self.assertRaisesRegex(RuntimeError, 'request_conflict'):
            self.adapter.deliver(*other)
        self.assertEqual(self.api.sent, 1)

    def test_legacy_and_empty_receipts_stop(self):
        for legacy in [{}, {'status': 'pending'}]:
            self.adapter.receipt_path(ARGS[-1]).write_text(json.dumps(legacy), 'utf-8')
            with self.assertRaisesRegex(RuntimeError, 'request_conflict'):
                self.adapter.deliver(*ARGS)
        self.assertEqual(self.api.sent, 0)

    def test_verification_accepts_only_a_newer_matching_message(self):
        first = self.adapter.deliver(*ARGS)
        self.api.history = [{'id': snowflake(-60000), 'content': ARGS[3]}]
        self.assertEqual(self.adapter.deliver(*ARGS, verify=True)['status'], 'delivery_unknown')
        self.api.history = [{'id': snowflake(), 'content': ARGS[3]}]
        self.assertEqual(self.adapter.deliver(*ARGS, verify=True)['message_id'], self.api.history[0]['id'])
        self.assertEqual(self.api.sent, 1)
        self.assertNotEqual(first['message_id'], self.api.history[0]['id'])

    def test_invalid_inputs_before_transport(self):
        for index, value in [(0, 'https://evil.test/channels/@me/123456789012345678'), (4, '../bad'),
                             (3, 'đź™‚' * 901), (3, '@everyone hi'), (3, '<@123456789012345678>'), (3, '')]:
            args = list(ARGS)
            args[index] = value
            with self.assertRaises(ValueError):
                self.adapter.deliver(*args)
        self.assertEqual(self.api.calls, [])

    def test_send_failure_leaves_not_submitted(self):
        self.api.fail_send = RuntimeError('post failed')
        with self.assertRaisesRegex(RuntimeError, 'post failed'):
            self.adapter.deliver(*ARGS)
        receipt = json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(receipt['status'], 'not_submitted')
        self.assertEqual(receipt['failure_type'], 'RuntimeError')
        self.assertEqual(self.api.sent, 0)

    def test_resolve_non_submission_recovers_a_recorded_failure(self):
        self.api.fail_send = RuntimeError('post failed')
        with self.assertRaises(RuntimeError):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.adapter.resolve_non_submission(*ARGS, 'RuntimeError')['status'], 'not_submitted')
        self.api.fail_send = None
        self.assertEqual(self.adapter.deliver(*ARGS)['status'], 'sent')
        receipt = json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(receipt['prior_attempts'][0]['failure_type'], 'RuntimeError')

    def test_unknown_failure_is_not_recoverable(self):
        with self.assertRaises(FileNotFoundError):
            self.adapter.resolve_non_submission(*ARGS, 'RuntimeError')
        self.assertEqual(self.api.sent, 0)

    def test_recovery_refuses_when_the_message_is_already_visible(self):
        self.api.fail_send = RuntimeError('post failed')
        with self.assertRaises(RuntimeError):
            self.adapter.deliver(*ARGS)
        self.api.history = [{'id': snowflake(), 'content': ARGS[3]}]
        with self.assertRaisesRegex(RuntimeError, 'recovery_refused'):
            self.adapter.resolve_non_submission(*ARGS, 'RuntimeError')
        self.assertEqual(self.api.sent, 0)

    def test_conversations_are_direct_messages_only(self):
        listed = self.adapter.list_conversations()
        self.assertEqual(len(listed['conversations']), 2)
        self.assertEqual(listed['transport'], 'discord-rest')
        self.assertEqual(len(self.adapter.find_conversations('Recipient')['matches']), 1)
        with self.assertRaises(ValueError):
            self.adapter.list_conversations(True)
        with self.assertRaises(ValueError):
            self.adapter.find_conversations('')

    def test_conversation_budget(self):
        self.api.channel_list = [dict(self.api.channel_list[0], id=str(i)) for i in range(90)]
        with self.assertRaisesRegex(RuntimeError, 'conversation_budget_exceeded'):
            self.adapter.list_conversations()


class AutomationGuardTests(unittest.TestCase):
    setUp = AdapterTests.setUp

    def args(self):
        return dict(channel_url=URL, composer_label=LABEL, expected_sender='owner.test',
                    content='Hello', request_id='auto-fixture')

    def test_guard_required_for_automation_requests(self):
        with self.assertRaisesRegex(RuntimeError, 'automation_guard_required'):
            self.adapter.deliver(**self.args())
        self.assertEqual(self.api.sent, 0)

    def test_exact_reservation_is_required(self):
        from auto_reply import Store, defaults
        store = Store(Path(self.temp.name) / 'auto-replies')
        state = defaults()
        args = self.args()
        state.update(enabled=True, generation=2, expected_sender='owner.test', selected=[URL])
        state['deliveries']['auto-fixture'] = dict(status='pending', generation=2, args=args)
        store.save(state)
        self.adapter.automation_guard(2, 'auto-fixture', args)
        for generation, changed in [(1, args), (2, dict(args, content='Different'))]:
            with self.assertRaises(RuntimeError):
                self.adapter.automation_guard(generation, 'auto-fixture', changed)
        state['enabled'] = False
        store.save(state)
        with self.assertRaisesRegex(RuntimeError, 'automation_stopped'):
            self.adapter.deliver(**args, automation_generation=2)
        self.assertEqual(self.api.sent, 0)

    def test_checkpoint_stops_the_next_mutation(self):
        event = threading.Event()
        event.set()
        token = desktop_cancel(event)
        try:
            with self.assertRaisesRegex(RuntimeError, 'operation_cancelled'):
                checkpoint()
        finally:
            desktop_cancel_reset(token)


def desktop_cancel(event):
    from desktop_adapter import CANCEL
    return CANCEL.set(event)


def desktop_cancel_reset(token):
    from desktop_adapter import CANCEL
    CANCEL.reset(token)


class DraftResumeTests(unittest.TestCase):
    setUp = AdapterTests.setUp

    def not_submitted(self):
        data = {'transport': 'discord-rest', 'fingerprint': self.adapter.validate_send(*ARGS), 'status': 'not_submitted'}
        self.adapter.save(self.adapter.receipt_path(ARGS[-1]), data)

    def test_prepared_reservation_resumes_without_a_second_reserve(self):
        self.adapter.deliver(*ARGS, prepare=True)
        result = self.adapter.deliver(*ARGS, resume_exact_draft=True)
        self.assertEqual(result['status'], 'sent')
        self.assertEqual(self.api.sent, 1)

    def test_missing_receipt_never_resumes(self):
        with self.assertRaisesRegex(RuntimeError, 'draft_resume_refused'):
            self.adapter.deliver(*ARGS, resume_exact_draft=True)
        self.assertEqual(self.api.sent, 0)

    def test_sent_receipt_never_resends(self):
        self.adapter.deliver(*ARGS)
        self.assertEqual(self.adapter.deliver(*ARGS, resume_exact_draft=True)['status'], 'sent')
        self.assertEqual(self.api.sent, 1)


@unittest.skipUnless(sys.platform == 'win32', 'Windows byte-range lock')
class LockTests(unittest.TestCase):
    def test_os_lock_release(self):
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                with exclusive(Path(directory), timeout=.2):
                    self.assertTrue((Path(directory) / 'desktop-operation.lock').exists())


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_does_not_block_loop(self):
        entered = threading.Event()
        release = threading.Event()

        def work():
            entered.set()
            release.wait(2)
            return 42

        task = asyncio.create_task(execute(work))
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(.01)
        self.assertTrue(entered.is_set())
        self.assertFalse(task.done())
        release.set()
        self.assertEqual(await task, 42)

    async def test_cancel_stops_next_mutation(self):
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
        mutated = []

        def work():
            entered.set()
            release.wait(2)
            try:
                checkpoint()
                mutated.append(True)
            finally:
                stopped.set()

        task = asyncio.create_task(execute(work))
        while not entered.is_set():
            await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        release.set()
        while not stopped.is_set():
            await asyncio.sleep(.01)
        self.assertEqual(mutated, [])


class ValueTests(unittest.TestCase):
    def test_invisible_empty_marker(self):
        self.assertTrue(empty('\ufeff\n'))
        self.assertFalse(empty('text'))

    def test_route_validation(self):
        self.assertEqual(valid_route(URL), URL)
        with self.assertRaises(ValueError):
            valid_route('https://discord.com/channels/@me/1')


if __name__ == '__main__':
    unittest.main()