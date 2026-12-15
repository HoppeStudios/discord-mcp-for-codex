"""Install reviewed UIA payload and narrowly migrate existing personal MCP registrations."""
import argparse
import copy
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import sys
import tomllib


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def updated_pi(before, old_launcher, new_launcher):
    obj = json.loads(before)
    original = copy.deepcopy(obj)
    server = obj['mcpServers']['discord_personal']
    if server.get('args', []) != ['-B', '-X', 'utf8', str(old_launcher)]:
        raise RuntimeError('Pi personal registration changed; inspect before migration.')
    server['args'][-1] = str(new_launcher)
    other = copy.deepcopy(obj)
    other['mcpServers']['discord_personal'] = original['mcpServers']['discord_personal']
    if other != original:
        raise RuntimeError('Unrelated Pi configuration would change.')
    return json.dumps(obj, indent=2, ensure_ascii=False) + '\n'


def updated_codex(before, old_launcher, new_launcher):
    original = tomllib.loads(before)
    server = original['mcp_servers']['discord_personal']
    if server.get('args', []) != ['-B', '-X', 'utf8', str(old_launcher)]:
        raise RuntimeError('Codex personal registration changed; inspect before migration.')
    candidates = [("'"+str(old_launcher)+"'", "'"+str(new_launcher)+"'"),
                  (json.dumps(str(old_launcher)), json.dumps(str(new_launcher)))]
    matches = [(a,b) for a,b in candidates if before.count(a) == 1]
    if len(matches) != 1 or "'" in str(new_launcher) or '\n' in str(new_launcher):
        raise RuntimeError('Cannot narrowly replace the reviewed Codex launcher path.')
    after = before.replace(*matches[0], 1)
    parsed = tomllib.loads(after)
    parsed['mcp_servers']['discord_personal']['args'][-1] = str(old_launcher)
    if parsed != original:
        raise RuntimeError('Unrelated Codex configuration would change.')
    return after


def updated_descriptor(before, old_launcher, new_launcher, runtime):
    obj = json.loads(before)
    original = copy.deepcopy(obj)
    if obj.get('id') != 'discord_personal' or obj.get('args') != ['-B','-X','utf8',str(old_launcher)]:
        raise RuntimeError('Central personal registration changed; inspect before migration.')
    obj['command'] = str(runtime)
    obj['args'][-1] = str(new_launcher)
    other = copy.deepcopy(obj)
    for key in ('command','args'):
        other[key] = original[key]
    if other != original:
        raise RuntimeError('Unrelated central descriptor settings would change.')
    return json.dumps(obj,indent=2,ensure_ascii=False) + chr(10)


def install(args):
    source = Path(__file__).resolve().parents[1]
    dest = Path(args.install_dir).resolve()
    old = Path(args.previous_launcher).resolve()
    data = Path(args.data_dir).resolve()
    if not old.is_file():
        raise RuntimeError('The reviewed previous launcher is missing.')
    old_manifest = json.loads((old.parent/'manifest.json').read_text('utf-8'))
    if Path(old_manifest['data_dir']).resolve() != data:
        raise RuntimeError('Existing receipts must remain in their original directory.')
    dependencies = {name:version(name) for name in ('mcp','uiautomation','comtypes','pywin32')}
    if dest.exists() and any(dest.iterdir()):
        raise RuntimeError('Use a new empty directory; never overwrite active payloads.')
    changes = []
    for value, updater in [(args.pi_config, updated_pi), (args.codex_config, updated_codex)]:
        if value:
            path = Path(value).resolve()
            before = path.read_text('utf-8')
            changes.append((path, before, updater(before, old, dest/'launch-desktop.py')))
    if args.server_descriptor:
        descriptor_old = Path(args.descriptor_previous_launcher or args.previous_launcher).resolve()
        descriptor_manifest = json.loads((descriptor_old.parent/'manifest.json').read_text('utf-8'))
        if Path(descriptor_manifest['data_dir']).resolve() != data:
            raise RuntimeError('Central descriptor uses a different receipt directory; review migration.')
        path = Path(args.server_descriptor).resolve()
        before = path.read_text('utf-8')
        changes.append((path,before,updated_descriptor(before,descriptor_old,dest/'launch-desktop.py',Path(sys.executable))))
    if not changes:
        raise RuntimeError('At least one existing client registration is required.')
    dest.mkdir(parents=True, exist_ok=True)
    for name, origin in [('desktop_adapter.py',source/'desktop_adapter.py'), ('desktop_input.py',source/'desktop_input.py'),
                         ('launch-desktop.py',source/'scripts/launch-desktop.py'),
                         ('desktop-schedule-worker.py',source/'scripts/desktop-schedule-worker.py'),
                         ('desktop-schedule-run.ps1',source/'scripts/desktop-schedule-run.ps1'),
                         ('auto_reply.py',source/'auto_reply.py'), ('auto_reply_runtime.py',source/'auto_reply_runtime.py'),
                         ('hub_page.py',source/'hub_page.py'), ('hub-provider.py',source/'scripts/hub-provider.py'),
                         ('register-hub.py',source/'scripts/register-hub.py'), ('pi_bridge.py',source/'pi_bridge.py'), ('LICENSE',source/'LICENSE')]:
        shutil.copyfile(origin,dest/name)
    # Provenance travels with the payload so an installed build can be traced to its commit.
    provenance = source/'hub-build.json'
    if provenance.exists():
        shutil.copyfile(provenance,dest/'hub-build.json')
    manifest = {'transport':'desktop-uia', 'version':'0.2.10', 'data_dir':str(data),
                'files':{name:digest(dest/name) for name in ('desktop_adapter.py','desktop_input.py','launch-desktop.py','desktop-schedule-worker.py','desktop-schedule-run.ps1','auto_reply.py','auto_reply_runtime.py','hub_page.py','hub-provider.py','register-hub.py','pi_bridge.py','LICENSE')},
                'python_sha256':digest(sys.executable), 'dependencies':dependencies}
    (dest/'manifest.json').write_text(json.dumps(manifest,indent=2), 'utf-8')
    for path,before,_ in changes:
        if path.read_text('utf-8') != before:
            raise RuntimeError('Client configuration changed during installation; migration stopped.')
    for path,before,after in changes:
        if path.read_text('utf-8') != before:
            raise RuntimeError('Client configuration changed before commit; inspect migration state.')
        temp = path.with_name(path.name+'.desktop-tmp')
        with temp.open('x',encoding='utf-8',newline='') as f:
            f.write(after)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp,path)
    print(json.dumps({'status':'installed', 'transport':'Windows UI Automation', 'clients_updated':len(changes),
                      'old_payload_unchanged':True, 'receipt_directory_preserved':True, 'messages_sent':0}))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--install-dir',required=True)
    p.add_argument('--previous-launcher',required=True)
    p.add_argument('--data-dir',required=True)
    p.add_argument('--pi-config')
    p.add_argument('--codex-config')
    p.add_argument('--server-descriptor')
    p.add_argument('--descriptor-previous-launcher')
    install(p.parse_args())
