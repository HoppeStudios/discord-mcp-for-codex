"""Integrity-checked access to the existing personal MCP registration, never direct UI."""
import contextlib
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys


@contextlib.contextmanager
def file_lock(path, blocking=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, 2)
            if not handle.tell():
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def installed_runtime():
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / 'manifest.json').read_text('utf-8'))
    if manifest.get('transport') != 'discord-rest':
        raise ValueError('wrong_runtime_transport')
    required = {'auto_reply.py', 'auto_reply_runtime.py', 'hub_page.py', 'hub-provider.py', 'launch-desktop.py'}
    if not required.issubset(manifest['files']):
        raise ValueError('incomplete_runtime_manifest')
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
            or descriptor.get('transport') != 'stdio' or descriptor.get('args') != ['-B', '-X', 'utf8', str(root / 'launch-desktop.py')]
            or Path(descriptor.get('command', '')).resolve() != Path(sys.executable).resolve()):
        raise ValueError('registration_changed')
    return descriptor, Path(manifest['data_dir']) / 'auto-replies'


@contextlib.asynccontextmanager
async def registered_client():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    descriptor, _ = installed_runtime()
    env = dict(os.environ)
    env.update(descriptor.get('env', {}))
    params = StdioServerParameters(command=descriptor['command'], args=descriptor['args'], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            available = {tool.name for tool in (await session.list_tools()).tools}
            async def call(name, args):
                if name not in available:
                    raise ValueError('registered_tool_unavailable')
                result = await session.call_tool(name, args)
                if result.isError:
                    # A bare reason code hid which tool failed and why; keep the
                    # first line of the tool's own message so a block is diagnosable.
                    detail = (result.content[0].text if result.content else '').split('\n')[0][:160]
                    raise ValueError('registered_tool_error:%s:%s' % (name, detail))
                value = result.structuredContent or json.loads(result.content[0].text)
                if not isinstance(value, dict):
                    raise ValueError('invalid_tool_result')
                return value
            yield call


def launch_worker():
    # WMI owns the process creation. The short-lived Hub provider does not own
    # or supervise the backend, and exiting Hub does not end the application.
    import subprocess
    command = [sys.executable, '-B', '-X', 'utf8', str(Path(__file__).with_name('hub-provider.py')), '--worker']
    directory = str(Path(__file__).resolve().parent)
    try:
        import win32com.client
    except ImportError:
        # Not every installed runtime carries pywin32; a detached child outlives
        # this process just the same, so never lose the start over it.
        flags = getattr(subprocess, 'DETACHED_PROCESS', 0x00000008) | getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        subprocess.Popen(command, cwd=directory, creationflags=flags, close_fds=True)
        return
    service = win32com.client.GetObject('winmgmts:')
    parameters = service.Get('Win32_Process').Methods_('Create').InParameters.SpawnInstance_()
    parameters.CommandLine = subprocess.list2cmdline(command)
    parameters.CurrentDirectory = directory
    result = service.ExecMethod('Win32_Process', 'Create', parameters)
    if result.ReturnValue != 0:
        raise ValueError('worker_start_failed')
