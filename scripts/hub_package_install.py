"""App-owned Hub package adapter. Never starts Discord, workers, or MCP servers."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
from importlib.metadata import version as dependency_version
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import types

APP_ID = 'org.hoppestudios.discord'
VERSION = '0.2.37'
DEPENDENCIES = ('mcp',)
TRANSPORT = 'discord-rest'
# A payload being replaced may still carry a transport this adapter previously reviewed.
RETIRED_TRANSPORTS = ('desktop-uia',)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def safe_path(value):
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise ValueError('absolute_path_required')
    path = Path(value)
    if '..' in path.parts or path.anchor.startswith('\\\\'):
        raise ValueError('local_canonical_path_required')
    for item in (path, *path.parents):
        if item.is_symlink() or (item.exists() and
                getattr(item.stat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('reparse_path_refused')
    if str(path.resolve()).casefold() != str(path).casefold():
        raise ValueError('canonical_path_required')
    return path


def validate_request(obj):
    if not isinstance(obj, dict) or type(obj.get('schema')) is not int or obj['schema'] != 1:
        raise ValueError('request_schema_invalid')
    if obj.get('id') != APP_ID or obj.get('version') != VERSION or obj.get('action') not in ('install', 'update'):
        raise ValueError('request_identity_invalid')
    if not isinstance(obj.get('operation_id'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', obj['operation_id']):
        raise ValueError('operation_id_invalid')
    for key in ('install_root', 'receipt_path', 'hub_executable', 'hub_data_dir'):
        safe_path(obj.get(key))
    if not Path(obj['hub_executable']).is_file():
        raise ValueError('hub_executable_missing')
    receipt_path = Path(obj['receipt_path'])
    if receipt_path in (Path(obj['hub_executable']), Path(obj['install_root']), Path(obj['hub_data_dir'])):
        raise ValueError('receipt_path_alias_refused')
    return obj


def atomic_json(path, obj):
    path = safe_path(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(obj, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_payload(launcher, runtime, allowed=(TRANSPORT,)):
    launcher = safe_path(str(launcher))
    root = launcher.parent
    manifest = json.loads((root / 'manifest.json').read_text('utf-8'))
    if manifest.get('transport') not in allowed or not isinstance(manifest.get('files'), dict):
        raise ValueError('reviewed_payload_required')
    if manifest.get('python_sha256') != digest(runtime):
        raise ValueError('runtime_integrity_mismatch')
    # Only the transport being installed has its runtime dependencies reviewed; a
    # retired payload is being replaced, so its old dependency set is not re-reviewed.
    if manifest.get('transport') == TRANSPORT:
        if set(manifest.get('dependencies', {})) != set(DEPENDENCIES):
            raise ValueError('runtime_dependencies_unreviewed')
        for name in DEPENDENCIES:
            if manifest['dependencies'][name] != dependency_version(name):
                raise ValueError('runtime_dependency_mismatch')
    for name, expected in manifest['files'].items():
        if not isinstance(name, str) or PurePosixPath(name).name != name or '\\' in name:
            raise ValueError('payload_manifest_path_invalid')
        path = safe_path(str(root / name))
        if digest(path) != expected:
            raise ValueError('payload_integrity_mismatch')
    if launcher.name not in manifest['files']:
        raise ValueError('launcher_not_manifested')
    data = safe_path(manifest.get('data_dir'))
    if data == root or root in data.parents:
        raise ValueError('receipts_inside_payload_refused')
    return manifest


def active_payload(root):
    # Return only process paths, never messages, account data, or process environment.
    script = "$ErrorActionPreference='Stop'; @(Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine) | ConvertTo-Json -Compress"
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, encoding='utf-8', timeout=60, check=True)
    processes = json.loads(result.stdout)
    if not isinstance(processes, list):
        raise ValueError('process_inventory_unavailable')
    needle = str(root).casefold()
    return any(needle in (item.get('CommandLine') or '').casefold() for item in processes)


@contextmanager
def installation_lock(path):
    import msvcrt
    path = safe_path(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        stream.seek(0)
        stream.write(b'0')
        stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ValueError('installation_busy') from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def receipt(request, status, installation, reason=None):
    obj = {key: request[key] for key in ('schema', 'operation_id', 'id', 'version')}
    obj.update(status=status, entry_id=APP_ID, installation=str(installation))
    if reason:
        obj['reason'] = reason
    return obj


def hub_health(request):
    result = subprocess.run([request['hub_executable'], '--data-dir', request['hub_data_dir'],
                             'provider', APP_ID, '--method', 'describe'], capture_output=True,
                            text=True, encoding='utf-8', timeout=120, check=True)
    if json.loads(result.stdout).get('ok') is not True:
        raise ValueError('hub_provider_not_healthy')


def execute(request, source, home=None, local=None):
    request = validate_request(request)
    home = Path.home() if home is None else Path(home)
    local = Path(os.environ['LOCALAPPDATA']) if local is None else Path(local)
    state = safe_path(str(local / 'HoppeHub/package-adapters/discord'))
    descriptor_path = safe_path(str(home / '.agents/servers/discord_personal.json'))
    state.mkdir(parents=True, exist_ok=True)
    with installation_lock(state / 'install.lock'):
        journal_path = state / 'operation.json'
        prior = json.loads(journal_path.read_text('utf-8')) if journal_path.exists() else None
        binding = {key: request[key] for key in ('operation_id', 'id', 'version', 'install_root',
                                                'receipt_path', 'hub_executable', 'hub_data_dir', 'action')}
        if prior:
            if prior['phase'] == 'mutating':
                raise ValueError('previous_operation_uncertain_inspect_registrations')
            if prior['binding']['operation_id'] == request['operation_id']:
                if prior['binding'] != binding:
                    raise ValueError('operation_id_reused')
                if prior['phase'] == 'installed':
                    # No installer replay after success, even if the caller lost the receipt.
                    verify_payload(prior['launcher'], Path(sys.executable))
                    hub_health(request)
                    atomic_json(request['receipt_path'], prior['receipt'])
                    return prior['receipt']
        descriptor_before = descriptor_path.read_text('utf-8')
        descriptor = json.loads(descriptor_before)
        args = descriptor.get('args', [])
        if (descriptor.get('id') != 'discord_personal' or descriptor.get('enabled') is False
                or len(args) != 4 or args[:3] != ['-B', '-X', 'utf8']
                or Path(args[-1]).name != 'launch-desktop.py'):
            raise ValueError('reviewed_registration_required')
        runtime = safe_path(descriptor.get('command'))
        if runtime.resolve() != Path(sys.executable).resolve():
            raise ValueError('reviewed_runtime_required')
        old = safe_path(args[-1])
        old_manifest = verify_payload(old, runtime, (TRANSPORT, *RETIRED_TRANSPORTS))
        destination = safe_path(str(Path(request['install_root']) / 'payloads' / VERSION))
        if destination.exists() and any(destination.iterdir()):
            raise ValueError('destination_not_empty')
        installer = load_module('discord_desktop_installer', source / 'scripts/install-desktop.py')
        # Preflight every existing registration BEFORE writing any app state.
        configs = {}
        for kind, path, updater in (
                ('pi_config', home / '.pi/agent/mcp.json', installer.updated_pi),
                ('codex_config', home / '.codex/config.toml', installer.updated_codex)):
            if path.exists():
                before = safe_path(str(path)).read_text('utf-8')
                parsed = json.loads(before) if kind == 'pi_config' else installer.tomllib.loads(before)
                servers = parsed.get('mcpServers' if kind == 'pi_config' else 'mcp_servers', {})
                if 'discord_personal' in servers:
                    if Path(servers['discord_personal']['command']).resolve() != runtime.resolve():
                        raise ValueError('client_runtime_mismatch')
                    updater(before, old, destination / 'launch-desktop.py')
                    configs[kind] = str(path)
        installer.updated_descriptor(descriptor_before, old, destination / 'launch-desktop.py', runtime)
        if active_payload(old.parent):
            result = receipt(request, 'deferred', old.parent, 'app_active')
            atomic_json(journal_path, dict(binding=binding, phase='deferred', receipt=result))
            atomic_json(request['receipt_path'], result)
            return result
        if descriptor_path.read_text('utf-8') != descriptor_before:
            raise ValueError('registration_changed_during_preflight')
        atomic_json(journal_path, dict(binding=binding, phase='mutating'))
        # A partial/crashed migration remains uncertain; never silently rerun it.
        installer.install(types.SimpleNamespace(
            install_dir=str(destination), previous_launcher=str(old), data_dir=old_manifest['data_dir'],
            pi_config=configs.get('pi_config'), codex_config=configs.get('codex_config'),
            server_descriptor=str(descriptor_path), descriptor_previous_launcher=None))
        new_launcher = destination / 'launch-desktop.py'
        verify_payload(new_launcher, runtime)
        registrar = load_module('discord_hub_registrar', source / 'scripts/register-hub.py')
        registrar.register(request['hub_executable'], descriptor_path, request['hub_data_dir'])
        hub_health(request)
        result = receipt(request, 'installed', destination)
        atomic_json(journal_path, dict(binding=binding, phase='installed', launcher=str(new_launcher), receipt=result))
        atomic_json(request['receipt_path'], result)
        # Prior payload is retained if any unknown registration/file may still depend on it.
        # It is never overwritten, made into a rollback copy, or force-removed.
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', required=True, type=Path)
    args = parser.parse_args()
    if args.request.stat().st_size > 65536:
        raise ValueError('request_too_large')
    execute(json.loads(args.request.read_text('utf-8-sig')), Path(__file__).resolve().parents[1])
    print(json.dumps({'status': 'receipt_written', 'messages_sent': 0, 'automation_started': False}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Only fixed safe reason codes may leave the private adapter boundary.
        reason = str(exc)
        if not re.fullmatch(r'[a-z_]{1,100}', reason):
            reason = 'operation_stopped_inspect_private_journal'
        print(reason + ': inspect the private operation journal; do not blindly retry.', file=sys.stderr)
        sys.exit(1)
