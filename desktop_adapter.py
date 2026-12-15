"""Personal Discord MCP over the fundamental Discord REST API of the running desktop client."""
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
SNOWFLAKE = re.compile(r'[0-9]{10,22}')
USERNAME = re.compile(r'[a-z0-9_.]{2,32}')
REQUEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}')
LOCAL_LOCK = threading.Lock()
CANCEL = ContextVar("discord_operation_cancelled", default=None)


def checkpoint():
    event = CANCEL.get()
    if event is not None and event.is_set():
        raise RuntimeError("operation_cancelled: no further mutation is permitted.")


def normal(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))


def empty(text):
    return not text.replace('\ufeff', '').replace('\u200b', '').strip()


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
                    raise RuntimeError('desktop_busy: another agent owns the operation; nothing was changed.')
                time.sleep(.1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class DesktopAdapter:
    """API-only transport: fundamental REST calls against the running client's session."""

    def __init__(self, api, data_dir, lock=exclusive):
        self.api = api
        self.data_dir = Path(data_dir)
        self.lock = lock

    @contextlib.contextmanager
    def session(self):
        with self.lock(self.data_dir):
            yield

    def guard(self, channel_url, expected_sender):
        valid_route(channel_url)
        account = self.api.call('GET', '/users/@me')
        if account['username'] != expected_sender:
            raise RuntimeError('sender_mismatch: the session account is not the expected sender.')
        return account

    def personal_identity(self):
        with self.session():
            me = self.api.call('GET', '/users/@me')
            return {'status':'visible_account_verified', 'sender':me['username'], 'channel_url':None,
                    'transport':'discord-rest', 'browser_required':False, 'token_required':True,
                    'author_identity_supported':True,
                    'author_identity_reason':'The REST identity is the signed-in account that owns the session token.'}

    def api_conversations(self):
        found = {}
        for channel in self.api.channels():
            if channel.get('type') != 1:
                continue
            recipients = channel.get('recipients') or []
            name = (recipients[0].get('global_name') or recipients[0].get('username')) if recipients else None
            url = f'https://discord.com/channels/@me/{channel["id"]}'
            found[url] = {'url':url, 'name':name, 'channel_id':channel['id']}
        if len(found) > 80:
            raise RuntimeError('conversation_budget_exceeded')
        return list(found.values())

    def find_conversations(self, query: str):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100:
            raise ValueError('Use a recipient name from 1 to 100 characters.')
        with self.session():
            matches = [c for c in self.api_conversations() if normal(query.strip()) in normal(c['name'] or '')]
            return {'sender':self.api.call('GET', '/users/@me')['username'], 'matches':matches[:50],
                    'current_channel_url':None, 'transport':'discord-rest',
                    'scope':'All direct-message channels of the signed-in account.'}

    def list_conversations(self, include_servers=False):
        if type(include_servers) is not bool:
            raise ValueError('include_servers must be boolean.')
        if include_servers:
            raise ValueError('include_servers needs a guild route; this transport lists direct messages only.')
        with self.session():
            return {'sender':self.api.call('GET', '/users/@me')['username'],
                    'conversations':self.api_conversations(), 'transport':'discord-rest',
                    'scope':'All direct-message channels of the signed-in account.'}

    def api_messages(self, channel_url, limit=30, owner_id=None):
        messages = []
        for raw in self.api.messages(self.api.channel_id(channel_url), limit):
            author = raw.get('author') or {}
            author_id = author.get('id')
            own = (owner_id == author_id if owner_id and isinstance(author_id, str)
                   and SNOWFLAKE.fullmatch(author_id) else None)
            messages.append({'id': raw['id'], 'author': author.get('global_name') or author.get('username'),
                             'content': raw.get('content') or '', 'timestamp': raw.get('timestamp'), 'own': own})
        return messages

    def inspect_conversation(self, channel_url: str, expected_sender: str, include_draft: bool = False):
        with self.session():
            owner_id = self.guard(channel_url, expected_sender).get('id')
            if not isinstance(owner_id, str) or not SNOWFLAKE.fullmatch(owner_id):
                owner_id = None
            result = {'status':'inspected', 'sender':expected_sender, 'channel_url':channel_url,
                      'transport':'discord-rest', 'composer_label':None, 'draft_present':None,
                      'messages':self.api_messages(channel_url, 100, owner_id),
                      'history_scope':'Most recent REST messages; not complete history',
                      'author_identity_supported':owner_id is not None}
            if include_draft:
                result['draft_text'] = None
                result['draft_inline_images'] = []
            return result

    def read_messages(self, channel_url: str, expected_sender: str, limit: int = 30):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError('limit must be from 1 to 100.')
        result = self.inspect_conversation(channel_url, expected_sender)
        result['messages'] = sorted(result['messages'], key=lambda message: int(message['id']))[-limit:]
        return result

    def receipt_path(self, request_id):
        return self.data_dir / (hashlib.sha256(request_id.encode()).hexdigest() + '.json')

    def save(self, path, value):
        # Atomic durable replacement; a pending receipt is flushed before the POST.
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

    def high_water(self, channel_url):
        return max([int(m['id']) for m in self.api_messages(channel_url, 5)] or [0])

    def verify_receipt(self, receipt, path, content, owner_id):
        recorded = receipt.get('message_id')
        matches = [message['id'] for message in self.api_messages(receipt['channel_url'], 20, owner_id)
                   if message['own'] is True and message['content'] == content
                   and SNOWFLAKE.fullmatch(str(message['id']))
                   and (message['id'] == recorded if recorded else
                        (int(message['id']) > receipt.get('high_water_id', 0)
                         and (int(message['id']) >> 22) + 1420070400000 >= receipt['not_before_ms']))]
        if receipt['status'] != 'prepared_not_sent' and len(matches) == 1:
            receipt.update(status='sent', message_id=matches[0], verified_own_history=True)
            self.save(path, receipt)
            return {'status':'sent', 'transport':'discord-rest', 'message_id':matches[0],
                    'channel_url':receipt['channel_url'], 'request_receipt_preserved':True}
        return {'status':'delivery_unknown', 'transport':'discord-rest',
                'channel_url':receipt['channel_url'], 'request_receipt_preserved':True}

    def deliver(self, channel_url, composer_label, expected_sender, content, request_id, prepare=False, verify=False,
                submit_method='auto', resume_exact_draft=False, automation_generation=None):
        fingerprint = self.validate_send(channel_url, composer_label, expected_sender, content, request_id)
        if submit_method not in ('auto', 'button', 'enter'):
            raise ValueError('submit_method must be auto, button or enter.')
        with self.session():
            owner_id = self.guard(channel_url, expected_sender).get('id')
            if not isinstance(owner_id, str) or not SNOWFLAKE.fullmatch(owner_id):
                raise RuntimeError('author_identity_unavailable')
            path = self.receipt_path(request_id)
            previous = json.loads(path.read_text('utf-8')) if path.exists() else None
            if previous is not None and (previous.get('transport') != 'discord-rest' or previous.get('fingerprint') != fingerprint):
                raise RuntimeError('request_conflict: existing/legacy receipt must be inspected; do not change transport or request ID to evade it.')
            if previous is not None and (verify or prepare or previous.get('status') != 'prepared_not_sent'):
                if verify:
                    return self.verify_receipt(previous, path, content, owner_id)
                return {'status':previous.get('status'), 'transport':'discord-rest',
                        'channel_url':channel_url, 'message_id':previous.get('message_id'), 'request_receipt_preserved':True}
            if verify:
                raise RuntimeError('receipt_missing: verification never submits a message.')
            if resume_exact_draft and previous is None:
                raise RuntimeError('draft_resume_refused: exact inspected draft and original non-submitted receipt are required.')
            automation_args = dict(channel_url=channel_url, composer_label=composer_label,
                                   expected_sender=expected_sender, content=content, request_id=request_id)
            self.automation_guard(automation_generation, request_id, automation_args)
            high_water = self.high_water(channel_url)
            if prepare:
                # A prepared draft must leave a receipt, or exact-draft resume can never match it.
                self.save(path, {'transport':'discord-rest', 'fingerprint':fingerprint, 'status':'prepared_not_sent',
                                 'channel_url':channel_url, 'sender':expected_sender, 'message_id':None,
                                 'not_before_ms':int(time.time() * 1000), 'high_water_id':high_water})
                return {'status':'prepared_not_sent', 'transport':'discord-rest', 'channel_url':channel_url,
                        'native_editor_confirmed':False}
            receipt = {'transport':'discord-rest', 'fingerprint':fingerprint, 'status':'pending',
                       'channel_url':channel_url, 'sender':expected_sender, 'message_id':None,
                       'not_before_ms':int(time.time() * 1000), 'high_water_id':high_water}
            if previous is not None:
                receipt['prior_attempts'] = previous.get('prior_attempts', []) + [{k:v for k,v in previous.items() if k != 'prior_attempts'}]
            self.save(path, receipt)
            self.automation_guard(automation_generation, request_id, automation_args)
            checkpoint()
            # A failed or malformed POST response does not prove non-submission.
            # Keep the original pending receipt for read-only reconciliation.
            sent = self.api.send(self.api.channel_id(channel_url), content)
            mid = sent.get('id') if isinstance(sent, dict) else None
            if not isinstance(mid, str) or not SNOWFLAKE.fullmatch(mid):
                raise RuntimeError('delivery_unknown')
            receipt.update(status='sent', message_id=mid)
            self.save(path, receipt)
            return {'status':'sent', 'transport':'discord-rest', 'message_id':sent['id'],
                    'channel_url':channel_url, 'sender':expected_sender, 'request_receipt_preserved':True}

    def resolve_non_submission(self, channel_url, composer_label, expected_sender, content, request_id, failure):
        """Legacy entry point retained as a refusal; use read-only verification."""
        self.validate_send(channel_url, composer_label, expected_sender, content, request_id)
        # Older versions recorded any POST exception as not_submitted. That status
        # does not prove the message never reached Discord.
        raise RuntimeError('recovery_refused: verify the original receipt without resubmitting.')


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
        """Read the exact signed-in account from the Discord REST session."""
        return await execute(adapter.personal_identity)

    @server.tool()
    async def find_conversations(query: str):
        """Find direct-message channels by recipient name over the REST account inventory."""
        return await execute(adapter.find_conversations, query)

    @server.tool()
    async def list_conversations(include_servers: bool = False):
        """List every direct-message channel of the signed-in account over REST."""
        return await execute(adapter.list_conversations, include_servers)

    @server.tool()
    async def inspect_conversation(channel_url: str, expected_sender: str, include_draft: bool = False):
        """Verify sender, destination and recent messages over REST; never changes the open conversation."""
        return await execute(adapter.inspect_conversation, channel_url, expected_sender, include_draft)

    @server.tool()
    async def read_messages(channel_url: str, expected_sender: str, limit: int = 30):
        """Read up to 100 recent messages from an exact channel over REST."""
        return await execute(adapter.read_messages, channel_url, expected_sender, limit)

    @server.tool()
    async def prepare_personal_message(channel_url: str, composer_label: str, expected_sender: str, content: str, request_id: str):
        """Reserve one exact authorized message over REST, without sending."""
        return await execute(adapter.deliver, channel_url, composer_label, expected_sender, content, request_id, prepare=True)

    @server.tool()
    async def send_personal_message(channel_url: str, composer_label: str, expected_sender: str, content: str, request_id: str, submit_method: str = 'auto', resume_exact_draft: bool = False, automation_generation: int | None = None):
        """Send one authorized message with a fundamental REST POST. Never retries pending sends."""
        return await execute(adapter.deliver, channel_url, composer_label, expected_sender, content, request_id, submit_method=submit_method, resume_exact_draft=resume_exact_draft, automation_generation=automation_generation)

    @server.tool()
    async def verify_personal_delivery(channel_url: str, composer_label: str, expected_sender: str, content: str, request_id: str):
        """Confirm an existing receipt against the REST message list without sending."""
        return await execute(adapter.deliver, channel_url, composer_label, expected_sender, content, request_id, verify=True)
    return server


if __name__ == '__main__':
    directory = os.environ.get('DISCORD_DESKTOP_DATA_DIR')
    if not directory:
        raise RuntimeError('DISCORD_DESKTOP_DATA_DIR must identify the existing personal receipt directory.')
    from discord_api import DiscordAPI
    build_server(DesktopAdapter(DiscordAPI(Path(directory)), directory)).run()