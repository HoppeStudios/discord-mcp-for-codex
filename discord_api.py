"""Fundamental Discord transport: reverse-engineered REST over the running desktop client.

The desktop client keeps its session token in the Electron main process, not in
renderer storage, so the token is recovered by observing the client's own
``Authorization`` header over CDP and then reused for plain HTTPS calls. Nothing
here touches the UI, so the conversation the user has open never changes.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

API = 'https://discord.com/api/v9'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'discord/1.0.9273 Chrome/152.0.7977.169 Electron/44.12.1 Safari/537.36')
CHANNEL_ID = re.compile(r'/channels/(?:@me/)?([0-9]+)')
GUID = re.compile(r'[0-9a-f-]{36}')
_TOKEN_RE = re.compile(r'^[A-Za-z0-9_.\-]{50,90}$')


def cdp_port():
    return int(os.environ.get('DISCORD_CDP_PORT') or 9223)


def _get_json(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


class _CDPSocket:
    """Minimal dependency-free WebSocket client; only text frames are needed."""

    def __init__(self, url, timeout=10):
        parsed = urlparse(url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (f'GET {parsed.path} HTTP/1.1\r\nHost: {parsed.netloc}\r\nUpgrade: websocket\r\n'
                     f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n')
        self.sock.sendall(handshake.encode())
        buffer = b''
        while b'\r\n\r\n' not in buffer:
            buffer += self.sock.recv(4096)
        self.buffer = buffer.split(b'\r\n\r\n', 1)[1]

    def send(self, text):
        payload = text.encode('utf-8')
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = struct.pack('!BB', 0x81, 0x80 | length)
        elif length < 65536:
            header = struct.pack('!BBH', 0x81, 0x80 | 126, length)
        else:
            header = struct.pack('!BBQ', 0x81, 0x80 | 127, length)
        self.sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _read(self, count):
        while len(self.buffer) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError('cdp_closed')
            self.buffer += chunk
        head, self.buffer = self.buffer[:count], self.buffer[count:]
        return head

    def recv(self):
        first = self._read(2)
        length = first[1] & 0x7F
        if length == 126:
            length = struct.unpack('!H', self._read(2))[0]
        elif length == 127:
            length = struct.unpack('!Q', self._read(8))[0]
        payload = self._read(length)
        return payload.decode('utf-8', 'replace')


def capture_token(timeout=25.0, port=None):
    """Read the client's token silently; verify it and cache the working one.

    The renderer's webpack token module is read first because an idle Discord
    client makes no authenticated HTTP request, so network capture alone can
    never succeed. Network capture stays as the fallback.
    """
    port = port or cdp_port()
    deadline = time.monotonic() + timeout
    candidates = []
    while time.monotonic() < deadline and not candidates:
        try:
            pages = [t for t in _get_json(f'http://127.0.0.1:{port}/json/list') if t.get('type') == 'page']
        except Exception:
            pages = []
            time.sleep(1.0)
            continue
        for page in pages:
            for value in _read_token_inline(page['webSocketDebuggerUrl']):
                if value not in candidates:
                    candidates.append(value)
            if candidates:
                break
        if candidates:
            break
        for page in pages:
            found = _capture_once(page['webSocketDebuggerUrl'], min(8.0, max(1.0, deadline - time.monotonic())))
            for value in found:
                if value not in candidates:
                    candidates.append(value)
            if candidates:
                break
    if not candidates:
        raise RuntimeError('token_capture_timeout: the Discord client exposed no token.')
    for value in candidates:
        if verifies(value):
            return value
    raise RuntimeError('token_unverified: no captured token authenticated.')


def _read_token_inline(url):
    """Silently read the token from every webpack bundle's cached token module."""
    js = (
        "(function(){window.__hht=[];"
        "window.webpackChunkdiscord_app.push([[Math.random()],{},function(req){"
        "var rec=[];"
        "try{"
        "var cache=req.c||{};var ids=Object.keys(cache);"
        "for(var i=0;i<ids.length;i++){"
        "var mod=cache[ids[i]];if(!mod)continue;var ex=mod.exports;if(!ex)continue;"
        "if(typeof ex.getToken==='function'){var v=ex.getToken();if(typeof v==='string')rec.push(v);continue;}"
        "var ks=Object.keys(ex);"
        "for(var j=0;j<ks.length;j++){var o=ex[ks[j]];"
        "if(o&&typeof o==='object'&&typeof o.getToken==='function'){var w=o.getToken();if(typeof w==='string')rec.push(w);}}"
        "}}catch(e){}"
        "window.__hht.push(rec);"
        "}]);"
        "return JSON.stringify(window.__hht);})()"
    )
    try:
        ws = _CDPSocket(url, timeout=20.0)
    except Exception:
        return []
    try:
        ws.send(json.dumps({'id': 1, 'method': 'Runtime.evaluate',
                            'params': {'expression': js, 'returnByValue': True}}))
        result = json.loads(ws.recv())['result']['result']
        groups = json.loads(result.get('value') or '[]')
    except Exception:
        return []
    finally:
        try:
            ws.sock.close()
        except Exception:
            pass
    found = []
    for group in groups:
        for value in group:
            if isinstance(value, str) and _TOKEN_RE.match(value) and value not in found:
                found.append(value)
    return found


def _capture_once(url, timeout):
    try:
        ws = _CDPSocket(url, timeout=timeout)
    except Exception:
        return []
    ws.send(json.dumps({'id': 1, 'method': 'Network.enable', 'params': {'maxTotalHeaderSize': 65536}}))
    found = []
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline and len(found) < 4:
            message = json.loads(ws.recv())
            if message.get('method') != 'Network.requestWillBeSent':
                continue
            request = message['params']['request']
            header = (request.get('headers') or {}).get('Authorization')
            if header and '/api/' in request.get('url', ''):
                value = header.replace('"', '').replace('Bearer ', '').strip()
                if value and value not in found:
                    found.append(value)
    except Exception:
        pass
    finally:
        try:
            ws.sock.close()
        except Exception:
            pass
    return found


def verifies(token):
    try:
        me(token)
        return True
    except Exception:
        return False


def me(token=None, api=None):
    api = api or DiscordAPI(None)
    value = api.call('GET', '/users/@me', token) if token else api.call('GET', '/users/@me')
    return {'id': value['id'], 'username': value['username'], 'global_name': value.get('global_name'),
            'avatar': value.get('avatar'), 'discriminator': value.get('discriminator', '0')}


class DiscordAPI:
    """Cached-token REST client. Raises RuntimeError with a stable code on failure."""

    def __init__(self, data_dir, port=None):
        self.data_dir = data_dir
        self.port = port or cdp_port()
        self.cache = (data_dir / 'discord-session.json') if data_dir else None

    def token(self, refresh=False):
        if not refresh and self.cache and self.cache.exists():
            try:
                value = json.loads(self.cache.read_text('utf-8')).get('token')
                if value:
                    return value
            except Exception:
                pass
        value = capture_token(port=self.port)
        if self.cache:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            temp = self.cache.with_suffix('.tmp')
            temp.write_text(json.dumps({'token': value, 'captured_ms': int(time.time() * 1000)}), 'utf-8')
            os.replace(temp, self.cache)
        return value

    def call(self, method, path, token=None, body=None, retry=True):
        token = token or self.token()
        request = urllib.request.Request(API + path, method=method,
                                         data=json.dumps(body).encode('utf-8') if body is not None else None,
                                         headers={'Authorization': token, 'User-Agent': USER_AGENT,
                                                  'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read().decode('utf-8')
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if error.code == 401 and retry:
                return self.call(method, path, self.token(refresh=True), body, retry=False)
            raise RuntimeError(f'discord_http_{error.code}: {path}') from error

    def channels(self, token=None):
        return self.call('GET', '/users/@me/channels', token) or []

    def messages(self, channel_id, limit=30, token=None):
        limit = max(1, min(100, int(limit)))
        return self.call('GET', f'/channels/{channel_id}/messages?limit={limit}', token) or []

    def send(self, channel_id, content, token=None):
        return self.call('POST', f'/channels/{channel_id}/messages', token, {'content': content})
    def typing(self, channel_id, token=None):
        """Show 'X is typing…' in a channel; the indicator only lasts seconds."""
        return self.call('POST', f'/channels/{channel_id}/typing', token)
    def channel_id(self, channel_url):
        match = CHANNEL_ID.search(channel_url or '')
        if not match:
            raise RuntimeError('channel_url_unreadable: expected a discord.com/channels/... route.')
        return match.group(1) or '@me'
