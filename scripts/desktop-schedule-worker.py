"""Explicit six-slot hourly job via the registered personal MCP; never direct UI/API sends."""
import argparse
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sys
import tempfile

FIELDS = {'schema', 'job_id', 'channel_url', 'composer_label', 'expected_sender', 'content', 'due_times'}
OBSERVED = 'observed_in_desktop_ui'
GRACE = timedelta(minutes=5)


class Blocked(Exception):
    pass


def validate_job(job):
    if not isinstance(job, dict) or set(job) != FIELDS or type(job['schema']) is not int or job['schema'] != 1:
        raise ValueError('invalid_job_schema')
    if not isinstance(job['job_id'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,59}', job['job_id']):
        raise ValueError('invalid_job_id')
    if not isinstance(job['channel_url'], str) or not re.fullmatch(r'https://discord\.com/channels/@me/[0-9]{10,22}', job['channel_url']):
        raise ValueError('invalid_route')
    if not isinstance(job['expected_sender'], str) or not re.fullmatch(r'[a-z0-9_.]{2,32}', job['expected_sender']):
        raise ValueError('invalid_sender')
    if not isinstance(job['composer_label'], str) or not 1 <= len(job['composer_label']) <= 200 or any(ord(c) < 32 for c in job['composer_label']):
        raise ValueError('invalid_composer')
    text = job['content']
    if not isinstance(text, str) or not text.strip() or len(text.encode('utf-16-le')) // 2 > 1800:
        raise ValueError('invalid_content')
    if any(ord(c) < 32 and c != '\n' for c in text) or re.search(r'@everyone|@here|<@(?:!|&)?[0-9]+>', text, re.I):
        raise ValueError('unsupported_content')
    if not isinstance(job['due_times'], list) or len(job['due_times']) != 6:
        raise ValueError('exactly_six_slots_required')
    times = [datetime.fromisoformat(t) for t in job['due_times']]
    if any(t.tzinfo is None or t.utcoffset() is None for t in times):
        raise ValueError('timezone_required')
    times = [t.astimezone(timezone.utc) for t in times]
    if any(b - a != timedelta(hours=1) for a, b in zip(times, times[1:])):
        raise ValueError('hourly_slots_required')
    return times


def fingerprint(job):
    validate_job(job)
    return hashlib.sha256(json.dumps(job, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def atomic_save(path, obj):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix='.state-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(obj, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def load_plan(path):
    job = json.loads(Path(path).read_text('utf-8'))
    times = validate_job(job)
    state_path = Path(path).parent / 'state.json'
    state = json.loads(state_path.read_text('utf-8')) if state_path.exists() else {
        'schema': 1, 'job_fingerprint': fingerprint(job), 'status': 'scheduled', 'slots': {}}
    if (not isinstance(state, dict) or state.get('schema') != 1 or state.get('job_fingerprint') != fingerprint(job)
            or state.get('status') not in ('scheduled', 'pending', 'blocked', 'completed') or not isinstance(state.get('slots'), dict)):
        raise ValueError('state_or_plan_changed')
    for key, value in state['slots'].items():
        if key not in ('1', '2', '3', '4', '5', '6') or not isinstance(value, dict):
            raise ValueError('invalid_slot_state')
        expected = f"scheduled-{job['job_id']}-{key}"
        if value.get('request_id') != expected or value.get('status') not in (OBSERVED, 'pending', 'blocked'):
            raise ValueError('invalid_slot_state')
        if value['status'] == OBSERVED and not re.fullmatch(r'[0-9]{10,22}', str(value.get('message_id', ''))):
            raise ValueError('invalid_observed_id')
    if state['status'] == 'completed' and (len(state['slots']) != 6 or any(v['status'] != OBSERVED for v in state['slots'].values())):
        raise ValueError('inconsistent_completed_state')
    if state['status'] == 'pending' and not any(v['status'] == 'pending' for v in state['slots'].values()):
        raise ValueError('inconsistent_pending_state')
    return job, times, state, state_path


def select_slot(times, state, now):
    if now.tzinfo is None:
        raise ValueError('timezone_required')
    if state['status'] in ('blocked', 'pending') or any(s['status'] in ('blocked', 'pending') for s in state['slots'].values()):
        return 'blocked', None
    if len(state['slots']) == 6 and all(s['status'] == OBSERVED for s in state['slots'].values()):
        return 'completed', None
    due = [i for i, t in enumerate(times, 1) if t <= now]
    if not due:
        return 'not_due', None
    index = due[-1]
    if state['slots'].get(str(index), {}).get('status') == OBSERVED:
        return 'already_done', index
    if any(state['slots'].get(str(i), {}).get('status') != OBSERVED for i in range(1, index)):
        return 'missed_prior_slot', index
    if now > times[index - 1] + GRACE:
        return 'missed_slot', index
    return 'send', index


async def execute_job(path, now, call):
    """Inject call(name, args) for synthetic tests. Caller owns the OS job lock."""
    job, times, state, state_path = load_plan(path)
    action, index = select_slot(times, state, now)
    if action != 'send':
        if action in ('missed_prior_slot', 'missed_slot'):
            state.update(status='blocked', reason=action)
            atomic_save(state_path, state)
        return {'status': 'blocked' if action.startswith('missed_') else action, 'slot': index}
    request_id = f"scheduled-{job['job_id']}-{index}"
    slot = {'status': 'pending', 'request_id': request_id}
    state['slots'][str(index)] = slot
    state['status'] = 'pending'
    atomic_save(state_path, state)  # Durable reservation BEFORE all tool calls.
    args = {k: job[k] for k in ('channel_url', 'composer_label', 'expected_sender', 'content')}
    args['request_id'] = request_id
    try:
        identity = await call('personal_identity', {})
        if identity.get('sender', {}).get('username') != job['expected_sender']:
            raise Blocked('sender_mismatch')
        inspected = await call('inspect_conversation', {'channel_url': job['channel_url'], 'expected_sender': job['expected_sender']})
        if (inspected.get('sender', {}).get('username') != job['expected_sender'] or inspected.get('channel_url') != job['channel_url']
                or inspected.get('composer_label') != job['composer_label']):
            raise Blocked('destination_mismatch')
        if inspected.get('draft_present') is not False:
            raise Blocked('draft_present')
        result = await call('send_personal_message', dict(args, submit_method='auto'))
        if result.get('status') == 'delivery_unknown':
            result = await call('verify_personal_delivery', args)  # Read-only, never resubmit.
        if result.get('status') != OBSERVED or not re.fullmatch(r'[0-9]{10,22}', str(result.get('message_id', ''))):
            raise Blocked('delivery_unconfirmed')
        slot.update(status=OBSERVED, message_id=str(result['message_id']))
        state['status'] = 'completed' if index == 6 else 'scheduled'
        atomic_save(state_path, state)
        return {'status': OBSERVED, 'slot': index, 'request_id': request_id, 'message_id': slot['message_id'],
                'evidence': 'desktop UI observation only; server persistence and read status are not proven'}
    except Exception as error:
        reason = str(error) if isinstance(error, Blocked) else 'tool_or_worker_error'
        slot.update(status='blocked', reason=reason)
        state.update(status='blocked', reason=reason)
        atomic_save(state_path, state)
        return {'status': 'blocked', 'slot': index, 'request_id': request_id, 'reason': reason}


@contextlib.contextmanager
def job_lock(directory):
    import msvcrt
    with (Path(directory) / 'job.lock').open('a+b') as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def runtime_descriptor():
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / 'manifest.json').read_text('utf-8'))
    if manifest.get('transport') != 'discord-rest':
        raise ValueError('wrong_runtime_transport')
    for name, digest in manifest['files'].items():
        if Path(name).name != name or hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError('payload_integrity_changed')
    if hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest() != manifest['python_sha256']:
        raise ValueError('runtime_integrity_changed')
    for name, expected in manifest['dependencies'].items():
        if version(name) != expected:
            raise ValueError('dependency_integrity_changed')
    descriptor = json.loads((Path.home() / '.agents/servers/discord_personal.json').read_text('utf-8'))
    if (descriptor.get('id') != 'discord_personal' or descriptor.get('enabled') is False
            or not isinstance(descriptor.get('command'), str) or not isinstance(descriptor.get('args'), list)
            or not descriptor['args'] or Path(descriptor['args'][-1]).resolve() != root / 'launch-desktop.py'
            or Path(descriptor['command']).resolve() != Path(sys.executable).resolve()):
        raise ValueError('registration_changed')
    return descriptor


async def run_registered(path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    descriptor = runtime_descriptor()
    env = dict(os.environ)
    env.update(descriptor.get('env', {}))
    params = StdioServerParameters(command=descriptor['command'], args=descriptor['args'], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            async def call(name, args):
                result = await session.call_tool(name, args)
                if result.isError:
                    raise Blocked('tool_error')
                value = result.structuredContent or json.loads(result.content[0].text)
                if not isinstance(value, dict):
                    raise Blocked('invalid_tool_result')
                return value
            return await execute_job(path, datetime.now(timezone.utc), call)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', required=True)
    parser.add_argument('--validate', action='store_true')
    args = parser.parse_args()
    path = Path(args.job).resolve()
    try:
        job, _, _, _ = load_plan(path)
        if args.validate:
            print(json.dumps({'status': 'valid_plan', 'slots': 6, 'job_fingerprint': fingerprint(job), 'messages_sent': 0}))
            return 0
        with job_lock(path.parent):
            result = asyncio.run(run_registered(path))
        print(json.dumps(result))
        return 2 if result['status'] == 'blocked' else 0
    except Exception:
        # Never echo arbitrary tool errors, job contents, history or machine paths.
        print(json.dumps({'status': 'blocked', 'reason': 'job_validation_lock_or_runtime_error'}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
