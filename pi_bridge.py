"""Loopback PI-Desktop bridge. Forwards text into a dedicated Pi chat; never sends Discord messages."""
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

DESCRIPTOR = Path(os.environ.get('PI_DESKTOP_HOME') or (Path.home() / '.pi-desktop')) / 'mcp-control.json'
LOOPBACK = ('127.0.0.1', 'localhost', '::1')


def descriptor_path():
    return DESCRIPTOR


def read_descriptor(path=None):
    """Resolve the running PI-Desktop control plane at run time; never hard-code its port."""
    path = Path(path) if path else DESCRIPTOR
    try:
        raw = path.read_text('utf-8')
    except OSError:
        raise ValueError('pi_desktop_unavailable')
    try:
        info = json.loads(raw)
    except ValueError:
        raise ValueError('pi_desktop_unavailable')
    url, token = info.get('url'), info.get('token')
    if info.get('active') is not True or not isinstance(token, str) or not 32 <= len(token) <= 256:
        raise ValueError('pi_desktop_unavailable')
    from urllib.parse import urlsplit
    parsed = urlsplit(url if isinstance(url, str) else '')
    if (parsed.scheme != 'http' or parsed.hostname not in LOOPBACK or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != '/mcp'):
        raise ValueError('pi_desktop_unavailable')
    return url, token


class PiTransportUncertain(ValueError):
    """The local endpoint may have received the operation; do not blindly replay it."""


class Bridge:
    """Minimal streamable-HTTP MCP client: one initialize, then tools/call."""

    def __init__(self, path=None, opener=None, timeout=60):
        self.path, self.opener, self.session = path, opener, None
        self.timeout = timeout

    def _post(self, body, headers):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(read_url(self.path), data=data, headers=headers, method='POST')
        handler = self.opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with handler.open(request, timeout=self.timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
                session = response.headers.get('mcp-session-id')
        except urllib.error.HTTPError as error:
            if error.code in (408, 429, 500, 502, 503, 504):
                raise PiTransportUncertain('pi_desktop_temporarily_unavailable') from error
            raise ValueError('pi_desktop_http_' + str(error.code)) from error
        except OSError as error:
            raise PiTransportUncertain('pi_desktop_transport_unavailable') from error
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError('pi_desktop_response_too_large')
        return json.loads(raw), session

    def close(self):
        if self.session:
            try:
                url, token = read_descriptor(self.path)
                request = urllib.request.Request(url, headers=self._headers(token), method='DELETE')
                handler = self.opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with handler.open(request, timeout=self.timeout):
                    pass
            except (OSError, ValueError):
                pass
            finally:
                self.session = None

    def _headers(self, token):
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                   'Authorization': 'Bearer ' + token}
        if self.session:
            headers['Mcp-Session-Id'] = self.session
        return headers

    def call(self, tool, arguments):
        url, token = read_descriptor(self.path)
        if not self.session:
            _, session = self._post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                                     'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                                                'clientInfo': {'name': 'discord-mcp', 'version': '1'}}},
                                    self._headers(token))
            self.session = session
        reply, _ = self._post({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                               'params': {'name': tool, 'arguments': arguments}}, self._headers(token))
        if reply.get('error'):
            raise ValueError('pi_desktop_call_failed')
        result = reply.get('result') or {}
        if result.get('isError'):
            raise ValueError('pi_desktop_call_failed')
        text = '\n'.join(part.get('text', '') for part in result.get('content', [])
                         if part.get('type') == 'text')
        try:
            return json.loads(text)
        except ValueError:
            return {'text': text}


_PROVIDER_CACHE = {}


def provider_for_model(bridge, model):
    """Resolve the provider that serves a model id at run time; never hard-code it.

    A created chat without an explicit binding is not unpinned: PI-Desktop falls
    back to the legacy default provider, so the forward chat must name both.
    """
    if not model:
        return ''
    cached = _PROVIDER_CACHE.get(model)
    if cached:
        return cached
    try:
        listing = bridge.call('pi_desktop_invoke', {'operation': 'providers/list'})
    except ValueError:
        return ''  # An unresolvable provider must not block the forward.
    if isinstance(listing, dict) and isinstance(listing.get('result'), dict):
        listing = listing['result']
    found = ''
    for provider in (listing or {}).get('providers') or []:
        if not isinstance(provider, dict):
            continue
        ids = [item.get('id') for item in provider.get('models') or [] if isinstance(item, dict)]
        if not ids and provider.get('defaultModelId'):
            ids = [provider['defaultModelId']]
        if model in ids:
            found = provider.get('id') or ''
            break
    _PROVIDER_CACHE[model] = found
    return found


def read_url(path):
    return read_descriptor(path)[0]


def ensure_session(bridge, title, model='', provider=''):
    """Return the dedicated forwarding chat id, reusing an existing one by title."""
    listing = bridge.call('pi_session_list', {'limit': 100})
    for item in listing.get('sessions', []) if isinstance(listing, dict) else []:
        if isinstance(item, dict) and item.get('title') == title and isinstance(item.get('id'), str):
            return item['id']
    arguments = {'title': title, 'mode': 'agent'}
    if model:
        arguments['modelId'] = model
    if provider:
        arguments['providerId'] = provider
    result = bridge.call('pi_session_create', arguments)
    for key in ('sessionId', 'session_id', 'id'):
        value = result.get(key)
        if isinstance(value, str) and value:
            return value
    created = result.get('session') if isinstance(result.get('session'), dict) else {}
    value = created.get('id')
    if isinstance(value, str) and value:
        return value
    raise ValueError('pi_session_unavailable')