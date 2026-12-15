"""Local synthetic UI fixtures only. No Discord process, network or live sends."""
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
from desktop_adapter import DesktopAdapter, empty, parse_snapshot, valid_route, exclusive, execute, checkpoint

URL = 'https://discord.com/channels/@me/123456789012345678'
OTHER = 'https://discord.com/channels/@me/234567890123456789'
LABEL = 'Message @Recipient'
ARGS = (URL, LABEL, 'owner.test', 'Ahoj! 🙂', 'fixture-1')


def row(name='', kind='GroupControl', parent=None, aid='', cls='', control=None):
    return {'name':name, 'type':kind, 'parent':parent, 'id':aid, 'class':cls, 'control':control or name}


class FakeUI:
    def __init__(self):
        self.draft = ''
        self.sent = 0
        self.writes = 0
        self.sender = 'owner.test'
        self.url = URL
        self.label = LABEL
        self.snapshots = 0
        self.change_at = None
        self.messages = []
        self.nodes = [row('form', cls='form_hash'), row(LABEL, 'EditControl', 0, cls='slateTextArea_hash', control='editor'), row('Send Message', 'ButtonControl', 0, control='send')]
        self.expose_send = True
        self.show_message = True
        self.send_enabled = True
        self.submit_method = None
        self.foreground_before = None
        self.released = []

    def context(self):
        return contextlib.nullcontext()

    def connect(self):
        pass

    def foreground(self):
        return self.foreground_before

    def release_foreground(self, before):
        self.released.append(before)
        return False

    def assert_current(self, state):
        if self.url != state['channel_url'] or self.sender != state['sender']['username']:
            raise RuntimeError('conversation_changed: operation stopped.')

    def snapshot(self):
        self.snapshots += 1
        if self.change_at == self.snapshots:
            self.url = OTHER
        nodes = self.nodes if self.expose_send else self.nodes[:2]
        return {'sender':{'username':self.sender}, 'channel_url':self.url,
                'editors':[nodes[1]], 'links':[], 'nodes':nodes, 'messages':copy.deepcopy(self.messages)}

    def value(self, control):
        return self.draft

    def type_text(self, control, content, state):
        self.set_value(control,content)

    def enabled(self, control):
        return self.send_enabled

    def submit_button(self, button, editor, content, state):
        self.invoke(button)

    def submit_enter(self, control, content, state):
        self.submit_method = 'enter'
        self.invoke('send')

    def set_value(self, control, content):
        self.writes += 1
        self.draft = content

    def invoke(self, control):
        assert control == 'send'
        self.sent += 1
        if self.show_message:
            self.messages.append({'id':str((int(time.time()*1000) - 1420070400000) << 22), 'content':self.draft, 'author_display':'Owner'})
        self.draft = ''


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ui = FakeUI()
        self.adapter = DesktopAdapter(self.ui, self.temp.name, lambda _: contextlib.nullcontext())

    def test_identity_no_write(self):
        self.assertFalse(self.adapter.personal_identity()['browser_required'])
        self.assertEqual(self.ui.writes, 0)

    def test_read_limit(self):
        self.ui.messages = [{'id':str(i), 'content':str(i)} for i in range(70)]
        self.assertEqual(len(self.adapter.read_messages(URL, 'owner.test', 60)['messages']), 60)
        for limit in [0, 101, True]:
            with self.assertRaises(ValueError):
                self.adapter.read_messages(URL, 'owner.test', limit)

    def test_read_without_writable_editor(self):
        self.ui.nodes = [self.ui.nodes[0]]
        with patch.object(self.ui,'snapshot',return_value={'sender':{'username':self.ui.sender},'channel_url':URL,'editors':[], 'links':[], 'messages':[], 'nodes':self.ui.nodes}):
            result = self.adapter.read_messages(URL,'owner.test')
        self.assertIsNone(result['composer_label'])
        self.assertIsNone(result['draft_present'])
        self.assertEqual(self.ui.writes,0)

    def test_sender_mismatch(self):
        self.ui.sender = 'other.user'
        with self.assertRaisesRegex(RuntimeError, 'sender_mismatch'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.writes, 0)

    def test_recipient_not_exposed(self):
        self.ui.url = OTHER
        with self.assertRaisesRegex(RuntimeError, 'channel_not_exposed'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.writes, 0)

    def test_composer_mismatch(self):
        self.ui.nodes[1]['name'] = 'Message @Somebody else'
        with self.assertRaisesRegex(RuntimeError, 'composer_mismatch'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.writes, 0)

    def test_existing_draft_preserved(self):
        self.ui.draft = 'unsaved user draft'
        with self.assertRaisesRegex(RuntimeError, 'draft_present'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.draft, 'unsaved user draft')
        self.assertEqual(self.ui.sent, 0)

    def test_prepare_does_not_send(self):
        self.assertEqual(self.adapter.deliver(*ARGS, prepare=True)['status'], 'prepared_not_sent')
        self.assertEqual(self.ui.draft, ARGS[3])
        self.assertEqual(self.ui.sent, 0)

    def test_explicit_button_missing_does_not_type(self):
        self.ui.expose_send = False
        with self.assertRaisesRegex(RuntimeError, 'send_control_unavailable'):
            self.adapter.deliver(*ARGS, submit_method='button')
        self.assertEqual(self.ui.writes, 0)
        self.assertEqual(self.ui.sent, 0)

    def test_observation_and_repeat_never_resends(self):
        first = self.adapter.deliver(*ARGS)
        second = self.adapter.deliver(*ARGS)
        self.assertEqual(first['status'], 'observed_in_desktop_ui')
        self.assertEqual(first['message_id'], second['message_id'])
        self.assertIn('not proven', first['evidence'])
        self.assertEqual(self.ui.sent, 1)

    def test_pending_does_not_resend(self):
        self.ui.show_message = False
        with patch('desktop_adapter.time.sleep'):
            self.assertEqual(self.adapter.deliver(*ARGS)['status'], 'delivery_unknown')
        self.assertEqual(self.adapter.deliver(*ARGS)['status'], 'delivery_unknown')
        self.assertEqual(self.ui.sent, 1)

    def test_verify_missing_never_submits(self):
        with self.assertRaisesRegex(RuntimeError, 'receipt_missing'):
            self.adapter.deliver(*ARGS, verify=True)
        self.assertEqual(self.ui.writes, 0)

    def test_changed_request_rejected(self):
        self.adapter.deliver(*ARGS)
        other = list(ARGS)
        other[3] = 'different'
        with self.assertRaisesRegex(RuntimeError, 'request_conflict'):
            self.adapter.deliver(*other)
        self.assertEqual(self.ui.sent, 1)

    def test_legacy_and_empty_receipts_stop(self):
        for legacy in [{}, {'status':'pending'}]:
            self.adapter.receipt_path(ARGS[-1]).write_text(json.dumps(legacy), 'utf-8')
            with self.assertRaisesRegex(RuntimeError, 'request_conflict'):
                self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.writes, 0)

    def test_change_after_draft_stops_submission(self):
        self.ui.change_at = 2
        with self.assertRaisesRegex(RuntimeError, 'conversation_changed'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.sent, 0)

    def test_change_after_pending_leaves_receipt(self):
        self.ui.change_at = 3
        with self.assertRaisesRegex(RuntimeError, 'conversation_changed'):
            self.adapter.deliver(*ARGS)
        receipt = json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(receipt['status'], 'pending')
        self.assertEqual(self.ui.sent, 0)

    def test_ambiguous_observation_stays_unknown(self):
        self.ui.show_message = False
        with patch('desktop_adapter.time.sleep'):
            self.adapter.deliver(*ARGS)
        self.ui.messages = [{'id':str(i), 'content':ARGS[3]} for i in [3, 4]]
        self.assertEqual(self.adapter.deliver(*ARGS, verify=True)['status'], 'delivery_unknown')
        self.assertEqual(self.ui.sent, 1)

    def test_invalid_inputs_before_ui(self):
        for index, value in [(0, 'https://evil.test/channels/@me/123456789012345678'), (4, '../bad'), (3, '🙂'*901), (3, '@everyone hi'), (3, '<@123456789012345678>'), (3, '')]:
            args = list(ARGS)
            args[index] = value
            with self.assertRaises(ValueError):
                self.adapter.deliver(*args)
        self.assertEqual(self.ui.snapshots, 0)

    def test_invoke_failure_leaves_pending(self):
        with patch.object(self.ui, 'invoke', side_effect=RuntimeError('invoke failed')):
            with self.assertRaisesRegex(RuntimeError, 'invoke failed'):
                self.adapter.deliver(*ARGS)
        self.assertEqual(self.adapter.deliver(*ARGS)['status'], 'delivery_unknown')
        self.assertEqual(self.ui.sent, 0)


    def test_trailing_newline_mismatch_stops(self):
        original = self.ui.set_value
        def changed(control, text):
            original(control, text + '\n')
        with patch.object(self.ui, 'set_value', side_effect=changed):
            with self.assertRaisesRegex(RuntimeError, 'draft_unconfirmed'):
                self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.sent, 0)

    def test_unrelated_send_outside_form_is_not_used(self):
        self.ui.nodes[0]['class'] = 'unrelated_container'
        with self.assertRaisesRegex(RuntimeError, 'send_control_unavailable'):
            self.adapter.deliver(*ARGS, submit_method='button')
        self.assertEqual(self.ui.writes, 0)

    def test_older_newly_loaded_message_is_not_evidence(self):
        self.ui.show_message = False
        with patch('desktop_adapter.time.sleep'):
            self.adapter.deliver(*ARGS)
        self.ui.messages = [{'id':'345678901234567890', 'content':ARGS[3]}]
        self.assertEqual(self.adapter.deliver(*ARGS, verify=True)['status'], 'delivery_unknown')


    def test_auto_without_button_uses_enter(self):
        self.ui.expose_send = False
        self.assertEqual(self.adapter.deliver(*ARGS)['submit_method'],'enter')
        self.assertEqual(self.ui.sent,1)

    def test_explicit_enter_with_button(self):
        self.assertEqual(self.adapter.deliver(*ARGS,submit_method='enter')['submit_method'],'enter')
        self.assertEqual(self.ui.submit_method,'enter')

    def test_shadow_text_with_disabled_button_is_not_submitted(self):
        self.ui.send_enabled = False
        with self.assertRaisesRegex(RuntimeError,'editor_model_unconfirmed'):
            self.adapter.deliver(*ARGS)
        self.assertEqual(self.ui.sent,0)

    def test_nonexecution_recovery_preserves_original_attempt(self):
        self.ui.show_message = False
        with patch('desktop_adapter.time.sleep'):
            self.adapter.deliver(*ARGS)
        before=json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(self.adapter.resolve_non_submission(*ARGS,-2147220992)['status'],'not_submitted')
        self.ui.show_message = True
        self.assertEqual(self.adapter.deliver(*ARGS)['status'],'observed_in_desktop_ui')
        after=json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(after['prior_attempts'][0]['baseline'],before['baseline'])
        self.assertEqual(after['prior_attempts'][0]['failure_hresult'],-2147220992)

    def test_unknown_error_cannot_be_recovered_as_nonexecution(self):
        with self.assertRaises(ValueError):
            self.adapter.resolve_non_submission(*ARGS,-1)
        self.assertEqual(self.ui.sent,0)

    def test_session_returns_the_foreground_it_took(self):
        self.ui.foreground_before = 4242
        with self.adapter.session():
            pass
        self.assertEqual(self.ui.released, [4242])

    def test_session_releases_the_foreground_even_when_the_read_fails(self):
        self.ui.foreground_before = 4242
        with self.assertRaises(RuntimeError):
            with self.adapter.session():
                raise RuntimeError('boom')
        self.assertEqual(self.ui.released, [4242])

class ParserTests(unittest.TestCase):
    def fixture(self, display=None):
        head = [row('User status and settings')]
        if display is not None:
            head.append(row(display, 'TextControl', 0))
        base = len(head)
        return head + [row(parent=0, cls='subtext_hash'),
                       row('owner.test', 'TextControl', base), row('form', cls='form_hash'),
                       row(LABEL, 'EditControl', base + 2, cls='slateTextArea_hash'),
                       row('Owner 12:00 hello', 'ListItemControl', aid='chat-messages-123456789012345678-345678901234567890'),
                       row(parent=base + 4, aid='message-content-345678901234567890'), row('hello', 'TextControl', base + 5),
                       row('Owner', 'TextControl', base + 4, cls='username_hash')]

    def test_parses_sender_editor_message(self):
        state = parse_snapshot(self.fixture(), URL, FakeUI())
        self.assertEqual(state['sender']['username'], 'owner.test')
        self.assertEqual(state['messages'][0]['content'], 'hello')
        self.assertEqual(state['messages'][0]['author_display'], 'Owner')

    def test_leaf_message_content_is_read(self):
        nodes = self.fixture()
        nodes[6]['type'] = 'TextControl'
        nodes[6]['name'] = 'leaf text'
        nodes.pop(8)
        nodes.pop(7)
        self.assertEqual(parse_snapshot(nodes, URL, FakeUI())['messages'][0]['content'], 'leaf text')

    def test_display_name_never_used_as_username(self):
        nodes = self.fixture()
        nodes[1]['class'] = 'displayName_hash'
        with self.assertRaisesRegex(RuntimeError, 'sender_unavailable'):
            parse_snapshot(nodes, URL, FakeUI())

    def test_ambiguous_username_stops(self):
        nodes = self.fixture() + [row('other.user', 'TextControl', 1)]
        with self.assertRaisesRegex(RuntimeError, 'sender_unavailable'):
            parse_snapshot(nodes, URL, FakeUI())

    def test_message_scoped_to_route(self):
        state = parse_snapshot(self.fixture(), OTHER, FakeUI())
        self.assertEqual(state['messages'], [])

    def test_own_requires_the_visible_author_to_match_the_display_name(self):
        nodes = self.fixture('Owner Display')
        state = parse_snapshot(nodes, URL, FakeUI())
        self.assertEqual(state['sender']['display_name'], 'Owner Display')
        self.assertFalse(state['messages'][0]['own'])
        nodes[9]['name'] = ''
        nodes[8] = row('Owner Display , 12:00', 'GroupControl', 6, cls='message_hash')
        self.assertTrue(parse_snapshot(nodes, URL, FakeUI())['messages'][0]['own'])

    def test_other_author_without_a_header_is_not_own(self):
        nodes = self.fixture('Owner Display')
        nodes[9]['name'] = ''
        nodes[8] = row('Teammate , 12:00', 'GroupControl', 6, cls='message_hash')
        self.assertFalse(parse_snapshot(nodes, URL, FakeUI())['messages'][0]['own'])

    def test_invisible_empty_marker(self):
        self.assertTrue(empty('\ufeff\n'))
        self.assertFalse(empty('text'))


@unittest.skipUnless(sys.platform == 'win32', 'Windows byte-range lock')
class LockTests(unittest.TestCase):
    def test_os_lock_release(self):
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                with exclusive(Path(directory), timeout=.2):
                    self.assertTrue((Path(directory)/'desktop-operation.lock').exists())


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



class DraftResumeTests(unittest.TestCase):
    setUp = AdapterTests.setUp
    def non_submitted_receipt(self):
        data={'transport':'desktop-uia','fingerprint':self.adapter.validate_send(*ARGS), 'status':'not_submitted'}
        self.adapter.save(self.adapter.receipt_path(ARGS[-1]),data)

    def test_exact_owned_draft_resumes_without_typing(self):
        self.non_submitted_receipt()
        self.ui.draft=ARGS[3]
        result=self.adapter.deliver(*ARGS,resume_exact_draft=True)
        self.assertEqual(result['status'],'observed_in_desktop_ui')
        self.assertEqual(self.ui.writes,0)
        self.assertEqual(self.ui.sent,1)

    def test_missing_receipt_never_resumes_a_draft(self):
        self.ui.draft=ARGS[3]
        with self.assertRaisesRegex(RuntimeError,'draft_resume_refused'):
            self.adapter.deliver(*ARGS,resume_exact_draft=True)
        self.assertEqual(self.ui.sent,0)
        self.assertEqual(self.ui.draft,ARGS[3])

    def test_changed_draft_is_preserved(self):
        self.non_submitted_receipt()
        self.ui.draft='changed user draft'
        with self.assertRaisesRegex(RuntimeError,'draft_resume_refused'):
            self.adapter.deliver(*ARGS,resume_exact_draft=True)
        self.assertEqual(self.ui.sent,0)
        self.assertEqual(self.ui.draft,'changed user draft')

    def test_pending_receipt_never_resubmits_a_draft(self):
        self.non_submitted_receipt()
        path=self.adapter.receipt_path(ARGS[-1])
        receipt=json.loads(path.read_text('utf-8'))
        receipt.update(status='pending',baseline=[],not_before_ms=int(time.time()*1000),high_water_id=0)
        self.adapter.save(path,receipt)
        self.ui.draft=ARGS[3]
        self.assertEqual(self.adapter.deliver(*ARGS,resume_exact_draft=True)['status'],'delivery_unknown')
        self.assertEqual(self.ui.sent,0)

    def test_draft_is_read_only_when_requested(self):
        self.ui.draft='fixture draft'
        self.assertNotIn('draft_text',self.adapter.inspect_conversation(URL,'owner.test'))
        result=self.adapter.inspect_conversation(URL,'owner.test',include_draft=True)
        self.assertEqual(result['draft_text'],'fixture draft')
        self.assertEqual(self.ui.writes,0)


class ReplacedMessageIdTests(unittest.TestCase):
    setUp = AdapterTests.setUp

    def test_exact_replacement_is_reconciled_without_send(self):
        first=self.adapter.deliver(*ARGS)
        self.ui.messages[0]['id']=str(int(first['message_id'])+1)
        result=self.adapter.deliver(*ARGS,verify=True)
        self.assertEqual(result['status'],'observed_in_desktop_ui')
        self.assertTrue(result['id_reconciled_without_resubmission'])
        self.assertEqual(self.ui.sent,1)
        receipt=json.loads(self.adapter.receipt_path(ARGS[-1]).read_text('utf-8'))
        self.assertEqual(receipt['prior_message_ids'],[first['message_id']])

    def test_visible_changed_original_prevents_replacement(self):
        first=self.adapter.deliver(*ARGS)
        self.ui.messages[0]['content']='edited'
        self.ui.messages.append({'id':str(int(first['message_id'])+1),'content':ARGS[3]})
        self.assertEqual(self.adapter.deliver(*ARGS,verify=True)['status'],'delivery_unknown')
        self.assertEqual(self.ui.sent,1)

    def test_ambiguous_replacements_stay_unknown(self):
        first=self.adapter.deliver(*ARGS)
        self.ui.messages=[{'id':str(int(first['message_id'])+i),'content':ARGS[3]} for i in (1,2)]
        self.assertEqual(self.adapter.deliver(*ARGS,verify=True)['status'],'delivery_unknown')
        self.assertEqual(self.ui.sent,1)

    def test_replacement_must_survive_second_read(self):
        first=self.adapter.deliver(*ARGS)
        self.ui.messages[0]['id']=str(int(first['message_id'])+1)
        snapshot=self.ui.snapshot
        reads=[]
        def change_on_second_read():
            reads.append(1)
            if len(reads)==2:
                self.ui.messages[0]['id']=str(int(first['message_id'])+2)
            return snapshot()
        with patch.object(self.ui,'snapshot',side_effect=change_on_second_read):
            self.assertEqual(self.adapter.deliver(*ARGS,verify=True)['status'],'delivery_unknown')
        self.assertEqual(self.ui.sent,1)


class EditorProjectionTests(unittest.TestCase):
    def test_only_exact_observed_emoji_structure_is_projected(self):
        from desktop_adapter import project_editor_value
        raw='hello \n\n:smile:\n\ufeff\n there'
        self.assertEqual(project_editor_value(raw,[':smile:']),'hello 😄 there')
        self.assertEqual(project_editor_value(raw,[]),raw)
        self.assertEqual(project_editor_value(raw,[':different:']),raw)
        self.assertEqual(project_editor_value(raw,[':smile:',':smile:']),raw)

    def test_plain_shortcode_and_unrelated_whitespace_remain_exact(self):
        from desktop_adapter import project_editor_value
        for raw in ['hello :smile: there','hello \n:smile:\n there','  text \n']:
            self.assertEqual(project_editor_value(raw,[':smile:']),raw)


class WindowActivationTests(unittest.TestCase):
    def activation(self, allowed):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from desktop_adapter import WindowsUI
        shell=Mock()
        shell.AppActivate.return_value=allowed
        dispatch=Mock(return_value=shell)
        client=SimpleNamespace(Dispatch=dispatch)
        process=SimpleNamespace(GetWindowThreadProcessId=Mock(return_value=(123,456)))
        ui=WindowsUI.__new__(WindowsUI)
        ui.hwnd=7
        ui.root=Mock()
        gui=Mock()
        gui.IsIconic.return_value=False
        gui.GetForegroundWindow.return_value=9
        modules={'win32com':SimpleNamespace(client=client),'win32com.client':client,'win32process':process,'win32gui':gui}
        return ui,shell,dispatch,process,modules

    def test_activation_uses_only_verified_window_pid(self):
        ui,shell,dispatch,process,modules=self.activation(True)
        with patch.dict(sys.modules,modules):
            ui.activate_window()
        process.GetWindowThreadProcessId.assert_called_once_with(7)
        dispatch.assert_called_once_with('WScript.Shell')
        shell.AppActivate.assert_called_once_with(456)
        shell.SendKeys.assert_not_called()

    def test_windows_refusal_is_not_ignored(self):
        ui,shell,dispatch,process,modules=self.activation(False)
        with patch.dict(sys.modules,modules):
            with self.assertRaisesRegex(RuntimeError,'window_activation_refused'):
                ui.activate_window()
        shell.AppActivate.assert_called_once_with(456)
        shell.SendKeys.assert_not_called()


    def test_minimized_window_is_restored_before_activation(self):
        ui,shell,dispatch,process,modules=self.activation(True)
        modules['win32gui'].IsIconic.side_effect=[True,False]
        with patch.dict(sys.modules,modules):
            ui.activate_window()
        ui.root.GetWindowPattern.return_value.SetWindowVisualState.assert_called_once_with(0)
        shell.AppActivate.assert_called_once_with(456)

    def test_unconfirmed_window_restore_never_activates(self):
        ui,shell,dispatch,process,modules=self.activation(True)
        modules['win32gui'].IsIconic.return_value=True
        with patch.dict(sys.modules,modules), patch('desktop_adapter.time.monotonic',side_effect=[0,3]):
            with self.assertRaisesRegex(RuntimeError,'window_restore_unconfirmed'):
                ui.activate_window()
        shell.AppActivate.assert_not_called()

    def test_original_minimized_state_uses_window_pattern(self):
        ui,shell,dispatch,process,modules=self.activation(True)
        ui.minimize_window()
        ui.root.GetWindowPattern.return_value.SetWindowVisualState.assert_called_once_with(2)


    def test_revealing_history_never_activates_or_sends(self):
        ui,shell,dispatch,process,modules=self.activation(True)
        from unittest.mock import Mock
        ui.assert_current=Mock()
        modules['win32gui'].IsIconic.return_value=True
        with patch.dict(sys.modules,modules), patch('desktop_adapter.time.sleep'):
            with ui.visible_history({}): pass
        self.assertEqual(ui.root.GetWindowPattern.return_value.SetWindowVisualState.call_args_list,
                         [unittest.mock.call(0),unittest.mock.call(2)])
        shell.AppActivate.assert_not_called()
        shell.SendKeys.assert_not_called()

if __name__ == '__main__':
    unittest.main()
