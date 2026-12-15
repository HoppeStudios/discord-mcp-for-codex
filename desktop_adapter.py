"""Personal Discord MCP through Windows UI Automation only; no browser or account API."""
import asyncio
import contextlib
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import unicodedata

ROUTE = re.compile(r'https://discord\.com/channels/(?:@me|[0-9]{10,22})/[0-9]{10,22}')
USERNAME = re.compile(r'[a-z0-9_.]{2,32}')
REQUEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}')
LOCAL_LOCK = threading.Lock()
CANCEL = ContextVar("discord_operation_cancelled", default=None)


def checkpoint():
    event = CANCEL.get()
    if event is not None and event.is_set():
        raise RuntimeError("operation_cancelled: no further UI mutation is permitted.")


def normal(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))


def empty(text):
    return not text.replace('\ufeff', '').replace('\u200b', '').strip()


# Only observed, unambiguous inline image labels are reconstructed. Other emoji
# remain unsupported for exact roundtrip rather than being silently normalized.
INLINE_EMOJI = {':smile:':'😄'}


def project_editor_value(raw, image_labels):
    for label, char in INLINE_EMOJI.items():
        marker = '\n\n' + label + '\n\ufeff\n'
        count = raw.count(marker)
        if count and image_labels.count(label) == count:
            raw = raw.replace(marker, char)
    return raw


def valid_route(url):
    if not isinstance(url, str) or not ROUTE.fullmatch(url):
        raise ValueError('An exact inspected Discord channel URL is required.')
    return url


@contextlib.contextmanager
def exclusive(data_dir, timeout=90):
    """OS-owned byte lock: shared by all agents, released automatically on process exit."""
    import msvcrt
    data_dir.mkdir(parents=True, exist_ok=True)
    with LOCAL_LOCK, (data_dir / 'desktop-operation.lock').open('a+b') as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('desktop_busy: another agent owns the operation; no UI was changed.')
                time.sleep(.1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class WindowsUI:
    """UIA verifies account, route and controls; guarded native input updates Slate."""
    def __init__(self):
        import uiautomation as u
        self.u = u

    def context(self):
        return self.u.UIAutomationInitializerInThread()

    def connect(self):
        import win32gui
        import win32process
        import win32api
        import win32con
        candidates = []
        def visit(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            if win32gui.GetClassName(hwnd) != 'Chrome_WidgetWin_1':
                return
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
                try:
                    path = win32process.GetModuleFileNameEx(handle, 0)
                finally:
                    handle.Close()
                if Path(path).name.casefold() != 'discord.exe':
                    return
                translations = win32api.GetFileVersionInfo(path, '\\VarFileInfo\\Translation')
                company = win32api.GetFileVersionInfo(path, '\\StringFileInfo\\%04x%04x\\CompanyName' % tuple(translations[0]))
                if 'discord' not in company.casefold():
                    return
                candidates.append(hwnd)
            except Exception:
                return
        win32gui.EnumWindows(visit, None)
        if len(candidates) != 1:
            raise RuntimeError('discord_window_unavailable: open one logged-in Discord desktop window. No app is launched or closed.')
        self.hwnd = candidates[0]
        self.root = self.u.ControlFromHandle(self.hwnd)
        self.doc = self.root.DocumentControl(AutomationId='RootWebArea', searchDepth=12)
        if not self.doc.Exists(1, .1):
            raise RuntimeError('accessibility_unavailable: Discord did not expose its document to Windows UI Automation.')

    def nodes(self, root=None, max_nodes=6000):
        result = []
        deadline = time.monotonic() + 15
        def walk(control, parent, depth):
            checkpoint()
            if len(result) >= max_nodes or depth > 65 or time.monotonic() > deadline:
                raise RuntimeError('accessibility_budget_exceeded: incomplete UI tree was not used.')
            row = {'control':control, 'parent':parent, 'name':control.Name,
                   'id':control.AutomationId, 'class':control.ClassName,
                   'type':control.ControlTypeName}
            index = len(result)
            result.append(row)
            # Message bodies remain readable, but never walk embedded web frames.
            if depth and row['type'] == 'DocumentControl':
                return
            for child in control.GetChildren():
                walk(child, index, depth + 1)
        walk(root or self.doc, None, 0)
        return result

    def route(self):
        value = self.doc.GetValuePattern().Value
        if value == 'https://discord.com/channels/@me':
            return value
        return valid_route(value)

    def value(self, control):
        pattern = control.GetValuePattern()
        if not pattern:
            raise RuntimeError('UI Automation Value pattern is unavailable.')
        raw = pattern.Value
        if any(c.startswith('slateTextArea_') for c in control.ClassName.split()) and '\ufeff' in raw:
            images = [n['name'] for n in self.nodes(control) if n['type'] == 'ImageControl']
            return project_editor_value(raw, images)
        return raw

    is_empty = staticmethod(empty)

    def input_checkpoint(self, state):
        checkpoint()
        check = state.get('_automation_check')
        if check:
            check()

    def clear_editor(self, control, state):
        from desktop_input import NativeEditorInput
        NativeEditorInput(self, lambda:self.input_checkpoint(state)).clear_editor(control, state)

    def type_text(self, control, content, state):
        from desktop_input import NativeEditorInput
        NativeEditorInput(self, lambda:self.input_checkpoint(state)).type_text(control, content, state)

    def submit_enter(self, control, content, state):
        from desktop_input import NativeEditorInput
        NativeEditorInput(self, lambda:self.input_checkpoint(state)).enter(control, content, state)

    def activate_window(self):
        import win32com.client
        import win32process
        import win32gui
        # AppActivate does not restore an iconic window. UIA can expose its editor
        # even while minimized, so restore and confirm the native window first.
        if win32gui.IsIconic(self.hwnd):
            pattern = self.root.GetWindowPattern()
            if not pattern:
                raise RuntimeError('window_restore_unavailable: no input was attempted.')
            checkpoint()
            pattern.SetWindowVisualState(0)  # UIA WindowVisualState.Normal
            deadline = time.monotonic() + 2
            while win32gui.IsIconic(self.hwnd):
                checkpoint()
                if time.monotonic() >= deadline:
                    raise RuntimeError('window_restore_unconfirmed: no input was attempted.')
                time.sleep(.05)
        if win32gui.GetForegroundWindow() == self.hwnd:
            return
        # connect() already checked this exact HWND's executable and publisher.
        _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
        checkpoint()
        if not win32com.client.Dispatch('WScript.Shell').AppActivate(pid):
            raise RuntimeError('window_activation_refused: Windows did not activate the verified Discord process; no input was attempted.')

    def minimize_window(self):
        pattern = self.root.GetWindowPattern()
        if not pattern:
            raise RuntimeError('window_state_restore_unavailable: original minimized state could not be restored.')
        pattern.SetWindowVisualState(2)  # UIA WindowVisualState.Minimized

    def foreground(self):
        """The window the user was looking at before we touched Discord."""
        import win32gui
        return win32gui.GetForegroundWindow()

    def release_foreground(self, before):
        """Hand the foreground back when our own navigation took it.

        Invoking a sidebar link activates the Discord window, so a read-only
        poll would otherwise leave Discord on top of whatever the user had.
        Never steals: it only acts while we are the ones holding it.
        """
        import win32gui
        import win32process
        if not before or before == self.hwnd:
            return False
        if not win32gui.IsWindow(before):
            return False
        if win32gui.GetForegroundWindow() == before:
            return True
        try:
            ours = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[0]
            target = win32process.GetWindowThreadProcessId(before)[0]
            attached = False
            if target != ours:
                attached = bool(win32process.AttachThreadInput(ours, target, True))
            try:
                win32gui.BringWindowToTop(before)
                win32gui.SetForegroundWindow(before)
            finally:
                if attached:
                    win32process.AttachThreadInput(ours, target, False)
        except Exception:
            return False
        # SetForegroundWindow is asynchronous; the window manager settles a
        # moment later, so confirm instead of reporting a false negative.
        import time
        for _ in range(8):
            if win32gui.GetForegroundWindow() == before:
                return True
            time.sleep(0.05)
        return win32gui.GetForegroundWindow() == before
    @contextlib.contextmanager
    def visible_history(self, state):
        """Reveal only for read-only receipt reconciliation; never submit input."""
        import win32gui
        self.assert_current(state)
        minimized = bool(win32gui.IsIconic(self.hwnd))
        before, cursor = win32gui.GetForegroundWindow(), win32gui.GetCursorPos()
        try:
            if minimized:
                pattern = self.root.GetWindowPattern()
                if not pattern:
                    raise RuntimeError('window_restore_unavailable: verification did not send.')
                pattern.SetWindowVisualState(0)
                time.sleep(.5)
            checkpoint()
            self.assert_current(state)
            yield
        finally:
            if minimized and win32gui.GetForegroundWindow() in (before, self.hwnd) and win32gui.GetCursorPos() == cursor:
                self.minimize_window()

    def submit_button(self, button, editor, content, state):
        from desktop_input import NativeEditorInput
        NativeEditorInput(self, lambda:self.input_checkpoint(state)).button(editor, content, state, lambda:self.invoke(button))

    def enabled(self, control):
        return control.IsEnabled

    def invoke(self, control):
        pattern = control.GetInvokePattern()
        if pattern:
            pattern.Invoke()
            return
        legacy = control.GetLegacyIAccessiblePattern()
        if legacy and legacy.DefaultAction:
            legacy.DoDefaultAction()
            return
        raise RuntimeError('invoke_unavailable: no mouse or keyboard fallback is permitted.')

    def assert_current(self, state):
        if self.route() != state['channel_url']:
            raise RuntimeError('conversation_changed: operation stopped.')
        if state['sender_control'].Name != state['sender']['username']:
            raise RuntimeError('sender_mismatch: operation stopped.')

    def snapshot(self):
        before = self.route()
        nodes = self.nodes()
        if self.route() != before:
            raise RuntimeError('conversation_changed: the user changed channels during inspection.')
        return parse_snapshot(nodes, before, self)


def descendants(nodes, index):
    selected = {index}
    result = []
    for i, row in enumerate(nodes):
        if row['parent'] in selected:
            selected.add(i)
            result.append(row)
    return result


def parse_snapshot(nodes, route, ui):
    panels = [i for i, n in enumerate(nodes) if n['name'] == 'User status and settings']
    if len(panels) != 1:
        raise RuntimeError('sender_unavailable: visible account panel is missing or ambiguous.')
    account_nodes = descendants(nodes, panels[0])
    # The account username is exposed inside the status panel's subtext, not its display name.
    candidates = []
    subtexts = []
    account_controls = {}
    for row in account_nodes:
        if row['type'] == 'TextControl' and USERNAME.fullmatch(row['name']):
            index = next(i for i, n in enumerate(nodes) if n is row)
            parent = nodes[index]['parent']
            while parent is not None and parent != panels[0]:
                if any(c.startswith('subtext_') for c in nodes[parent]['class'].split()):
                    candidates.append(row['name'])
                    subtexts.append(nodes[parent])
                    account_controls[row['name']] = row['control']
                    break
                parent = nodes[parent]['parent']
    candidates = sorted(set(candidates))
    if len(candidates) != 1:
        raise RuntimeError('sender_unavailable: exact visible username is missing or ambiguous; display names are not accepted.')
    # The signed-in display name is the contiguous text run immediately above that subtext group.
    display_names = []
    for group in subtexts:
        position = next((i for i, row in enumerate(account_nodes) if row is group), None)
        if position is None:
            continue
        while position > 0 and account_nodes[position - 1]['type'] == 'TextControl' and account_nodes[position - 1]['name']:
            display_names.append(account_nodes[position - 1]['name'])
            position -= 1
    display_name = display_names[0] if len(set(display_names)) == 1 else None
    editors = [n for n in nodes if n['type'] == 'EditControl' and any(c.startswith('slateTextArea_') for c in n['class'].split())]
    links = []
    for n in nodes:
        if n['type'] == 'HyperlinkControl':
            value = ui.value(n['control'])
            if ROUTE.fullmatch(value):
                links.append({'url':value, 'name':n['name'], 'control':n['control']})
    messages = []
    for i, n in enumerate(nodes):
        match = re.fullmatch(r'chat-messages-([0-9]{10,22})-([0-9]{10,22})', n['id'])
        if not match or not route.endswith('/' + match[1]):
            continue
        children = descendants(nodes, i)
        body_index = next((j for j, r in enumerate(nodes) if r['id'] == 'message-content-' + match[2] and r in children), None)
        body = ''
        if body_index is not None:
            body = ''.join(INLINE_EMOJI.get(r['name'], r['name']) if r['type'] == 'ImageControl' else r['name']
                           for r in [nodes[body_index]] + descendants(nodes, body_index) if r['type'] in ('TextControl', 'ImageControl'))
        authors = [r['name'] for r in children if any(c.startswith('username_') for c in r['class'].split()) and r['name']]
        group = next((r['name'] for r in children if r['type'] == 'GroupControl' and ' , ' in r['name'] and any(c.startswith('message_') for c in r['class'].split())), '')
        author = authors[0] if authors else (group.split(' , ',1)[0].split(' Server Tag:',1)[0].split(' replying to ',1)[0] or None)
        own = not authors if display_name is None else bool(author) and normal(author) == normal(display_name)
        messages.append({'id':match[2], 'channel_id':match[1], 'content':body,
                         'author_display':author, 'own':own, 'accessible_text':n['name']})
    return {'sender':{'username':candidates[0], 'display_name':display_name}, 'sender_control':account_controls[candidates[0]], 'channel_url':route, 'editors':editors,
            'links':links, 'messages':messages, 'nodes':nodes}


class DesktopAdapter:
    def __init__(self, ui, data_dir, lock=exclusive):
        self.ui, self.data_dir, self.lock = ui, Path(data_dir), lock
        # The conversation the user was looking at before we navigated for a
        # read or a send; a watcher must not leave Discord parked somewhere else.
        self._previous_conversation = None

    @contextlib.contextmanager
    def session(self):
        checkpoint()
        with self.lock(self.data_dir):
            checkpoint()
            with self.ui.context():
                self.ui.connect()
                before = self.ui.foreground()
                try:
                    yield
                finally:
                    # Never leave Discord parked on a conversation we opened,
                    # and never leave Discord holding the foreground we took.
                    self.restore_conversation()
                    self.ui.release_foreground(before)

    def guard(self, state, url, sender, label=None):
        self.ui.assert_current(state)
        if state['sender']['username'] != sender:
            raise RuntimeError('sender_mismatch: no input was attempted.')
        if state['channel_url'] != url:
            raise RuntimeError('conversation_changed: no input was attempted.')
        if label is not None:
            if len(state['editors']) != 1 or state['editors'][0]['name'] != label:
                raise RuntimeError('composer_mismatch: no input was attempted.')
            return state['editors'][0]['control']

    def open(self, url, sender):
        state = self.ui.snapshot()
        if state['sender']['username'] != sender:
            raise RuntimeError('sender_mismatch: no navigation was attempted.')
        if state['channel_url'] != url:
            if self._previous_conversation is None:
                self._previous_conversation = state['channel_url']
            links = [n for n in state['links'] if n['url'] == url]
            if len(links) != 1:
                raise RuntimeError('channel_not_exposed: open the desired DM in Discord or expose its sidebar link. No URI launch or global input is used.')
            checkpoint()
            self.ui.assert_current(state)
            self.ui.invoke(links[0]['control'])
            deadline = time.monotonic() + 5
            while True:
                state = self.ui.snapshot()
                if state['channel_url'] == url:
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError('navigation_unconfirmed: no message input was attempted.')
                time.sleep(.2)
        self.guard(state, url, sender)
        return state

    def restore_conversation(self):
        """Put Discord back on the conversation the user had open before us."""
        target = self._previous_conversation
        self._previous_conversation = None
        if not target:
            return
        state = self.ui.snapshot()
        if state['channel_url'] == target:
            return
        links = [n for n in state['links'] if n['url'] == target]
        if len(links) != 1:
            return
        checkpoint()
        self.ui.invoke(links[0]['control'])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.ui.snapshot()['channel_url'] == target:
                return
            time.sleep(.2)

    def personal_identity(self):
        with self.session():
            state = self.ui.snapshot()
            return {'status':'visible_account_verified', 'sender':state['sender'], 'channel_url':state['channel_url'],
                    'transport':'Windows UI Automation', 'browser_required':False, 'token_required':False,
                    'author_identity_supported':True, 'author_identity_reason':'A message is the signed-in account when its visible author equals the account panel display name.'}

    def find_conversations(self, query: str):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100:
            raise ValueError('Use a recipient name from 1 to 100 characters.')
        with self.session():
            state = self.ui.snapshot()
            matches = [{k:v for k,v in n.items() if k != 'control'} for n in state['links'] if '/channels/@me/' in n['url'] and normal(query.strip()) in normal(n['name'])]
            return {'sender':state['sender'], 'matches':matches[:50], 'current_channel_url':state['channel_url'],
                    'scope':'UI Automation exposed recent DM links only; no match does not prove absence'}

    def list_conversations(self, include_servers=False):
        if type(include_servers) is not bool:
            raise ValueError('include_servers must be boolean.')
        with self.session():
            state = self.ui.snapshot()
            found = {}
            for item in state['links']:
                if include_servers or '/channels/@me/' in item['url']:
                    if item['url'] in found and found[item['url']]['name'] != item['name']:
                        raise RuntimeError('conversation_ambiguous')
                    found[item['url']] = {k:v for k,v in item.items() if k != 'control'}
            if len(found) > 80:
                raise RuntimeError('conversation_budget_exceeded')
            return {'sender':state['sender'], 'conversations':list(found.values()),
                    'scope':'Currently UIA-exposed links only; not a complete account inventory.'}

    def inspect_conversation(self, channel_url: str, expected_sender: str, include_draft: bool = False):
        valid_route(channel_url)
        with self.session():
            try:
                state = self.open(channel_url, expected_sender)
                if len(state['editors']) > 1:
                    raise RuntimeError('composer_ambiguous: multiple message editors are exposed.')
                editor = state['editors'][0] if state['editors'] else None
                result = {'status':'inspected', 'sender':state['sender'], 'channel_url':channel_url,
                        'composer_label':editor['name'] if editor else None,
                        'draft_present':not empty(self.ui.value(editor['control'])) if editor else None,
                        'messages':state['messages'][-100:], 'history_scope':'currently loaded UI messages; not complete history',
                        'author_identity_supported':True}
                if include_draft:
                    result['draft_text'] = self.ui.value(editor['control']) if editor else None
                    result['draft_inline_images'] = [n['name'] for n in self.ui.nodes(editor['control']) if n['type'] == 'ImageControl'] if editor and callable(getattr(self.ui, 'nodes', None)) else []
                return result
            finally:
                self.restore_conversation()

    def read_messages(self, channel_url: str, expected_sender: str, limit: int = 30):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError('limit must be from 1 to 100.')
        result = self.inspect_conversation(channel_url, expected_sender)
        result['messages'] = result['messages'][-limit:]
        return result

    def receipt_path(self, request_id):
        return self.data_dir / (hashlib.sha256(request_id.encode()).hexdigest() + '.json')

    def save(self, path, value):
        # Atomic durable replacement; a pending receipt is flushed before invoking Send.
        temp = path.with_suffix('.desktop-tmp')
        with temp.open('w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)

    def validate_send(self, url, label, sender, content, request_id):
        valid_route(url)
        if not isinstance(request_id, str) or not REQUEST.fullmatch(request_id):
            raise ValueError('Use one stable request_id of 1 to 120 safe characters.')
        if not isinstance(label, str) or not label or not isinstance(sender, str) or not USERNAME.fullmatch(sender):
            raise ValueError('The inspected composer label and exact sender username are required.')
        if not isinstance(content, str) or empty(content) or len(content.encode('utf-16-le')) // 2 > 1800:
            raise ValueError('Use nonempty content of at most 1800 UTF-16 units. This adapter does not split messages.')
        if any(ord(c) < 32 and c != chr(10) for c in content):
            raise ValueError('Control characters other than line feed are not supported.')
        if re.search(r'@everyone|@here|<@(?:!|&)?[0-9]+>', content, re.I):
            raise ValueError('Broadcast and encoded mentions are disabled.')
        return hashlib.sha256(json.dumps([url, label, sender, content], ensure_ascii=False).encode()).hexdigest()

    def automation_guard(self, generation, request_id, args):
        if generation is None:
            if request_id.startswith('auto-'):
                raise RuntimeError('automation_guard_required')
            return
        from auto_reply import Store
        if type(generation) is not int:
            raise RuntimeError('invalid_automation_generation')
        store = Store(self.data_dir / 'auto-replies')
        with store.locked():
            state = store.load()
            reservation = state['deliveries'].get(request_id, {})
            if (not state['enabled'] or state['generation'] != generation or args['channel_url'] not in state['selected']
                    or state['expected_sender'] != args['expected_sender'] or reservation.get('status') != 'pending'
                    or reservation.get('generation') != generation or reservation.get('args') != args):
                raise RuntimeError('automation_stopped_or_reservation_changed')

    def deliver(self, channel_url, composer_label, expected_sender, content, request_id, prepare=False, verify=False, submit_method='auto', resume_exact_draft=False, automation_generation=None, preserve_draft=False):
        fingerprint = self.validate_send(channel_url, composer_label, expected_sender, content, request_id)
        if submit_method not in ('auto', 'button', 'enter'):
            raise ValueError('submit_method must be auto, button or enter.')
        with self.session():
            path = self.receipt_path(request_id)
            previous = json.loads(path.read_text('utf-8')) if path.exists() else None
            if previous is not None and (previous.get('transport') != 'desktop-uia' or previous.get('fingerprint') != fingerprint):
                raise RuntimeError('request_conflict: existing/legacy receipt must be inspected; do not change transport or request ID to evade it.')
            state = self.open(channel_url, expected_sender)
            editor = self.guard(state, channel_url, expected_sender, composer_label)
            if previous is not None and (verify or prepare or previous.get('status') != 'not_submitted'):
                if verify and hasattr(self.ui, 'visible_history'):
                    with self.ui.visible_history(state):
                        visible = self.ui.snapshot()
                        self.guard(visible, channel_url, expected_sender, composer_label)
                        return self.verify_receipt(previous, path, visible, content)
                return self.verify_receipt(previous, path, state, content)
            if verify:
                raise RuntimeError('receipt_missing: verification never submits a message.')
            current_draft = self.ui.value(editor)
            if resume_exact_draft:
                if previous is None or previous.get('status') != 'not_submitted' or current_draft != content:
                    raise RuntimeError('draft_resume_refused: exact inspected draft and original non-submitted receipt are required.')
            elif not empty(current_draft):
                if not preserve_draft:
                    raise RuntimeError('draft_present: existing content was preserved.')
                self.ui.clear_editor(editor, state)
            if submit_method == 'button':
                self.send_control(state)
            automation_args = dict(channel_url=channel_url, composer_label=composer_label, expected_sender=expected_sender,
                                   content=content, request_id=request_id)
            self.automation_guard(automation_generation, request_id, automation_args)
            if automation_generation is not None:
                state['_automation_check'] = lambda:self.automation_guard(automation_generation, request_id, automation_args)
            checkpoint()
            if not resume_exact_draft:
                self.ui.type_text(editor, content, state)
            state = self.ui.snapshot()
            editor = self.guard(state, channel_url, expected_sender, composer_label)
            if self.ui.value(editor) != content:
                raise RuntimeError('draft_unconfirmed: no submission was attempted; inspect the composer.')
            button = self.send_control(state, required=submit_method == 'button')
            # Native editor events must enable a present Send button. Raw UIA shadow text does not.
            if button is not None and not self.ui.enabled(button['control']):
                raise RuntimeError('editor_model_unconfirmed: Send remains disabled; no submission was attempted.')
            if prepare:
                return {'status':'prepared_not_sent', 'channel_url':channel_url, 'native_editor_confirmed':True}
            method = 'button' if submit_method != 'enter' and button is not None else 'enter'
            receipt = {'transport':'desktop-uia', 'fingerprint':fingerprint, 'status':'pending',
                       'baseline':[m['id'] for m in state['messages']], 'channel_url':channel_url,
                       'sender':expected_sender, 'message_id':None, 'input_version':'native-1',
                       'not_before_ms':int(time.time() * 1000), 'submit_method':method,
                       'high_water_id':max([int(m['id']) for m in state['messages']] or [0])}
            if previous is not None:
                receipt['prior_attempts'] = previous.get('prior_attempts', []) + [{k:v for k,v in previous.items() if k != 'prior_attempts'}]
            self.save(path, receipt)
            fresh = self.ui.snapshot()
            editor = self.guard(fresh, channel_url, expected_sender, composer_label)
            if self.ui.value(editor) != content:
                raise RuntimeError('delivery_unknown: draft changed after pending receipt; never resubmit automatically.')
            self.automation_guard(automation_generation, request_id, automation_args)
            if automation_generation is not None:
                fresh['_automation_check'] = lambda:self.automation_guard(automation_generation, request_id, automation_args)
            checkpoint()
            try:
                if method == 'button':
                    button = self.send_control(fresh)
                    if not self.ui.enabled(button['control']):
                        receipt['status'] = 'not_submitted'
                        receipt['failure'] = 'Send button disabled before invocation'
                        self.save(path, receipt)
                        return {'status':'not_submitted', 'request_receipt_preserved':True, 'resubmitted':False}
                    self.ui.submit_button(button['control'], editor, content, fresh)
                else:
                    self.ui.submit_enter(editor, content, fresh)
            except Exception as error:
                # UIA_E_ELEMENTNOTENABLED proves Invoke could not execute. Other failures remain unknown.
                hresult = getattr(error, 'hresult', None)
                if hresult == -2147220992:
                    receipt.update(status='not_submitted', failure_hresult=hresult)
                else:
                    receipt['failure_type'] = type(error).__name__
                self.save(path, receipt)
                raise
            for _ in range(10):
                state = self.ui.snapshot()
                self.guard(state, channel_url, expected_sender, composer_label)
                result = self.verify_receipt(receipt, path, state, content)
                if result['status'] != 'delivery_unknown':
                    result['submit_method'] = method
                    return result
                time.sleep(.3)
            return result

    def resolve_non_submission(self, channel_url, composer_label, expected_sender, content, request_id, confirmed_hresult):
        """Audited recovery ONLY for a recorded origin tool UIA_E_ELEMENTNOTENABLED failure; never sends."""
        fingerprint = self.validate_send(channel_url, composer_label, expected_sender, content, request_id)
        if confirmed_hresult != -2147220992:
            raise ValueError('Only exact origin UIA_E_ELEMENTNOTENABLED evidence proves non-execution.')
        with self.session():
            path = self.receipt_path(request_id)
            receipt = json.loads(path.read_text('utf-8'))
            if receipt.get('transport') != 'desktop-uia' or receipt.get('fingerprint') != fingerprint or receipt.get('status') != 'pending':
                raise RuntimeError('recovery_refused: original exact pending desktop request is required.')
            state = self.open(channel_url, expected_sender)
            self.guard(state, channel_url, expected_sender, composer_label)
            if self.verify_receipt(receipt, path, state, content)['status'] != 'delivery_unknown':
                raise RuntimeError('recovery_refused: matching message is already visible; do not resend.')
            receipt.update(status='not_submitted', failure_hresult=confirmed_hresult,
                           recovery_evidence='Exact origin tool UIA_E_ELEMENTNOTENABLED error; no Invoke execution. History inspected before recovery.')
            self.save(path, receipt)
            return {'status':'not_submitted', 'original_receipt_preserved':True, 'messages_sent':0}

    def send_control(self, state, required=True):
        # Exact control names only, scoped to the composer form by its UIA ancestor.
        editors = state['editors']
        if len(editors) != 1:
            raise RuntimeError('composer_unavailable')
        nodes = state['nodes']
        editor_index = next(i for i,n in enumerate(nodes) if n is editors[0])
        parent = nodes[editor_index]['parent']
        for _ in range(8):
            if parent is None:
                break
            if not any(c.startswith('form_') for c in nodes[parent]['class'].split()):
                parent = nodes[parent]['parent']
                continue
            area = descendants(nodes, parent)
            buttons = [n for n in area if n['type'] == 'ButtonControl' and n['name'] in ('Send Message', 'Send message', 'Send', 'Odeslat zprávu', 'Odeslat')]
            if len(buttons) == 1:
                return buttons[0]
            if len(buttons) > 1:
                raise RuntimeError('send_control_ambiguous: no button was selected.')
            break
        if required:
            raise RuntimeError('send_control_unavailable: no exact composer Send button is exposed.')
        return None

    def verify_receipt(self, receipt, path, state, content):
        # UIA exposes display names, not an authoritative author ID: never claim API/persistence proof.
        candidates = [m for m in state['messages'] if m['content'] == content
                      and m['id'] not in receipt['baseline']
                      and int(m['id']) > receipt['high_water_id']
                      and (int(m['id']) >> 22) + 1420070400000 >= receipt['not_before_ms']]
        reconciled = False
        if receipt.get('message_id'):
            previous_id = receipt['message_id']
            previous_visible = any(m['id'] == previous_id for m in state['messages'])
            if previous_visible:
                candidates = [m for m in candidates if m['id'] == previous_id]
            elif receipt.get('status') == 'observed_in_desktop_ui' and len(candidates) == 1:
                # Discord may replace an optimistic UI snowflake. This is read-only
                # reconciliation against the ORIGINAL baseline, not a resubmission.
                time.sleep(.2)
                fresh = self.ui.snapshot()
                self.guard(fresh, receipt['channel_url'], receipt['sender'])
                matches = [m for m in fresh['messages'] if m['content'] == content
                           and m['id'] not in receipt['baseline']
                           and int(m['id']) > receipt['high_water_id']
                           and (int(m['id']) >> 22) + 1420070400000 >= receipt['not_before_ms']]
                if (any(m['id'] == previous_id for m in fresh['messages']) or len(matches) != 1
                        or matches[0]['id'] != candidates[0]['id']):
                    return {'status':'delivery_unknown', 'request_receipt_preserved':True, 'resubmitted':False}
                receipt['prior_message_ids'] = receipt.get('prior_message_ids', []) + [previous_id]
                reconciled = True
            else:
                candidates = []
        if len(candidates) != 1:
            return {'status':'delivery_unknown', 'request_receipt_preserved':True, 'resubmitted':False}
        receipt['message_id'] = candidates[0]['id']
        receipt['status'] = 'observed_in_desktop_ui'
        self.save(path, receipt)
        return {'status':'observed_in_desktop_ui', 'message_id':receipt['message_id'],
                'evidence':'one exact new message ID and content in the inspected desktop conversation; author and server persistence are not proven',
                'resubmitted':False, 'id_reconciled_without_resubmission':reconciled}


async def execute(method, *args, **kwargs):
    event = threading.Event()
    def work():
        token = CANCEL.set(event)
        try:
            return method(*args, **kwargs)
        finally:
            CANCEL.reset(token)
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        event.set()
        task.add_done_callback(lambda future: future.exception() if not future.cancelled() else None)
        raise


def build_server(adapter):
    from mcp.server.fastmcp import FastMCP
    server = FastMCP('discord-personal-desktop')

    @server.tool()
    async def personal_identity():
        """Read the exact visible account and current conversation in Discord desktop."""
        return await execute(adapter.personal_identity)

    @server.tool()
    async def find_conversations(query: str):
        """Find exposed recent DM links by name; does not search the complete account history."""
        return await execute(adapter.find_conversations, query)

    @server.tool()
    async def list_conversations(include_servers: bool = False):
        """List currently UIA-exposed DM and optional server links; never complete discovery."""
        return await execute(adapter.list_conversations, include_servers)

    @server.tool()
    async def inspect_conversation(channel_url: str, expected_sender: str, include_draft: bool = False):
        """Verify sender, destination, composer, draft presence and loaded messages; optionally read the draft."""
        return await execute(adapter.inspect_conversation, channel_url, expected_sender, include_draft)

    @server.tool()
    async def read_messages(channel_url: str, expected_sender: str, limit: int = 30):
        """Read up to 100 currently loaded messages from an exact inspected desktop conversation."""
        return await execute(adapter.read_messages, channel_url, expected_sender, limit)

    @server.tool()
    async def prepare_personal_message(channel_url: str, composer_label: str, expected_sender: str, content: str, request_id: str):
        """Prepare one exact authorized draft in Discord desktop, without sending."""
        return await execute(adapter.deliver, channel_url, composer_label, expected_sender, content, request_id, prepare=True)

    @server.tool()
    async def send_personal_message(channel_url: str, composer_label: str, expected_sender: str, content: str, request_id: str, submit_method: str = 'auto', resume_exact_draft: bool = False, automation_generation: int | None = None):
        """Send one authorized message via guarded desktop input. Never retries pending sends."""
        return await execute(adapter.deliver, channel_url, composer_label, expected_sender, content, request_id, submit_method=submit_method, resume_exact_draft=resume_exact_draft, automation_generation=automation_generation)

    @server.tool()
    async def verify_personal_delivery(channel_url: str, composer_label: str, expected_sender: str, content: str, request_id: str):
        """Inspect an existing desktop receipt without sending; UI observation is not API verification."""
        return await execute(adapter.deliver, channel_url, composer_label, expected_sender, content, request_id, verify=True)
    return server


if __name__ == '__main__':
    directory = os.environ.get('DISCORD_DESKTOP_DATA_DIR')
    if not directory:
        raise RuntimeError('DISCORD_DESKTOP_DATA_DIR must identify the existing personal receipt directory.')
    build_server(DesktopAdapter(WindowsUI(), directory)).run()
