"""One-shot native Hub provider; no Discord access except registered personal MCP."""
import asyncio
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys


def verify_payload():
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / 'manifest.json').read_text('utf-8'))
    for name, digest in manifest['files'].items():
        if Path(name).name != name or hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError('payload_integrity_changed')
    if hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest() != manifest['python_sha256']:
        raise ValueError('runtime_integrity_changed')
    for name, expected in manifest['dependencies'].items():
        if version(name) != expected:
            raise ValueError('dependency_integrity_changed')
    sys.path.insert(0, str(root))


async def respond(request):
    from auto_reply import APP_ID, Service, Store
    from auto_reply_runtime import installed_runtime, launch_worker, registered_client
    from hub_page import render, values
    _, directory = installed_runtime()
    store = Store(directory)
    async def unavailable(*_):
        raise ValueError('registered_client_required')
    response = dict(version=1, request_id=request.get('request_id', ''), app_id=APP_ID, ok=True,
                    pages=[], page=None, revision=None, values={}, errors={}, message='')
    try:
        if request.get('method') == 'action' and request.get('action') in ('refresh', 'style', 'verify'):
            async with registered_client() as call:
                state = await Service(store, call, launch_worker).handle(request)
        else:
            state = await Service(store, unavailable, launch_worker).handle(request)
        if request.get('method') == 'describe':
            response.update(state)
            return response
    except Exception as error:
        # Only our fixed reason codes, never tool errors, model output or drafts.
        import re
        reason = str(error)
        if not isinstance(error, ValueError) or not re.fullmatch('[a-z_]{1,100}', reason):
            reason = 'backend_unavailable_check_registration_and_status'
        response.update(ok=False, message=reason)
        state = store.snapshot()
    page_id = request.get('page_id', 'settings')
    if page_id in ('settings', 'help'):
        response.update(page=render(state, page_id), revision=str(state['revision']),
                        values=values(state) if page_id == 'settings' else {})
    return response


def main():
    try:
        verify_payload()
        from auto_reply_runtime import installed_runtime
        from auto_reply import Store, run_worker
        _, directory = installed_runtime()
        if sys.argv[1:] == ['--worker']:
            asyncio.run(run_worker(Store(directory)))
            return 0
        if len(sys.argv) != 1:
            return 2
        raw = sys.stdin.buffer.readline(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            return 2
        request = json.loads(raw)
        if not isinstance(request, dict):
            return 2
        # Hub reads this line as UTF-8. Console encodings such as cp1250 cannot
        # represent every conversation name, so never encode through stdout.
        sys.stdout.buffer.write(json.dumps(asyncio.run(respond(request)), ensure_ascii=False).encode('utf-8') + b'\n')
        return 0
    except Exception:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
