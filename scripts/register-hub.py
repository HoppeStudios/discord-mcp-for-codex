"""Register the installed Discord application's native pages, preserving an existing entry."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

APP_ID = 'org.hoppestudios.discord'


def register(hh, descriptor_path, data_directory=None):
    descriptor = json.loads(Path(descriptor_path).read_text('utf-8'))
    if descriptor.get('id') != 'discord_personal' or descriptor.get('enabled') is False:
        raise ValueError('Personal MCP registration unavailable.')
    args = descriptor.get('args', [])
    if len(args) != 4 or args[:3] != ['-B', '-X', 'utf8'] or Path(args[-1]).name != 'launch-desktop.py':
        raise ValueError('Reviewed desktop registration required.')
    root = Path(args[-1]).parent
    provider = root / 'hub-provider.py'
    manifest = json.loads((root / 'manifest.json').read_text('utf-8'))
    import hashlib
    for name in ('hub-provider.py', 'register-hub.py'):
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != manifest['files'][name]:
            raise ValueError('Installed provider integrity changed.')
    def cli(*arguments):
        prefix = [str(hh)]
        if data_directory is not None:
            prefix += ['--data-dir', str(data_directory)]
        result = subprocess.run([*prefix, *arguments], capture_output=True, text=True, encoding='utf-8', timeout=120)
        if result.returncode:
            raise ValueError('Hub CLI refused the operation; inspect entry state before retrying.')
        return json.loads(result.stdout)
    listing = cli('entry', 'list', '--json')
    entries = [e for e in listing['entries'] if e['id'] == APP_ID]
    desired = dict(program=descriptor['command'], args=['-B', '-X', 'utf8', str(provider)], timeout_seconds=120)
    if entries:
        entry = entries[0]
        if entry.get('provider') == desired:
            return {'status': 'already_registered', 'messages_sent': 0}
        entry['provider'] = desired
        with tempfile.TemporaryDirectory(dir=os.environ.get('PI_SCRATCH_DIR')) as temp:
            path = Path(temp) / 'entry.json'
            path.write_text(json.dumps(entry, ensure_ascii=False), 'utf-8')
            cli('entry', 'update', str(path))
    else:
        cli('entry', 'add', '--id', APP_ID, '--name', 'Discord', '--provider', descriptor['command'],
            '--provider-arg=-B', '--provider-arg=-X', '--provider-arg=utf8', '--provider-arg=' + str(provider))
        # Add supports a default timeout; update through the documented revisioned JSON.
        entry = next(e for e in cli('entry', 'list', '--json')['entries'] if e['id'] == APP_ID)
        entry['provider'] = desired
        with tempfile.TemporaryDirectory(dir=os.environ.get('PI_SCRATCH_DIR')) as temp:
            path = Path(temp) / 'entry.json'
            path.write_text(json.dumps(entry, ensure_ascii=False), 'utf-8')
            cli('entry', 'update', str(path))
    result = cli('provider', APP_ID, '--method', 'describe')
    if result.get('ok') is not True:
        raise ValueError('Provider not healthy; registration retained for inspection.')
    return {'status': 'registered', 'messages_sent': 0, 'automation_started': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hh', type=Path, default=Path(os.environ['LOCALAPPDATA']) / 'Programs/HoppeHub/hh.exe')
    parser.add_argument('--descriptor', type=Path, default=Path.home() / '.agents/servers/discord_personal.json')
    parser.add_argument('--data-dir', type=Path)
    arguments = parser.parse_args()
    print(json.dumps(register(arguments.hh, arguments.descriptor, arguments.data_dir)))
