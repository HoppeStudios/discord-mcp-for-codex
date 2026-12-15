"""Build the reviewed, deterministic Windows Hub package without private configuration."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

APP_ID = 'org.hoppestudios.discord'
VERSION = '0.2.33'
FILES = (
    'Install-HubPackage.ps1', 'LICENSE', 'desktop_adapter.py', 'desktop_input.py',
    'auto_reply.py', 'auto_reply_runtime.py', 'hub_page.py', 'pi_bridge.py',
    'scripts/install-desktop.py', 'scripts/launch-desktop.py', 'scripts/register-hub.py',
    'scripts/hub-provider.py', 'scripts/desktop-schedule-worker.py',
    'scripts/desktop-schedule-run.ps1', 'scripts/hub_package_install.py',
    'integration/hub-package.md',
)


def provenance(source):
    """Record exactly which commit this payload was built from.

    Payloads used to carry no provenance, so a build from a stale tree could
    silently ship old code and no receipt could tell you which fix was inside.
    """
    import subprocess

    def git(*args):
        try:
            done = subprocess.run(['git', '-C', str(source), *args],
                                  capture_output=True, text=True, timeout=10)
        except Exception:
            return ''
        return done.stdout.strip() if done.returncode == 0 else ''

    return dict(schema=1, version=VERSION, commit=git('rev-parse', 'HEAD'),
                branch=git('rev-parse', '--abbrev-ref', 'HEAD'),
                dirty=bool(git('status', '--porcelain')), built_from=str(source))

def build(source, output):
    payload = {}
    for name in sorted(FILES):
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Package source must contain regular reviewed files: ' + name)
        payload[name] = path.read_bytes()
    manifest = dict(schema=1, id=APP_ID, version=VERSION, files=[
        dict(path=name, sha256=hashlib.sha256(data).hexdigest()) for name, data in payload.items()])
    payload['hub-package.json'] = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode('utf-8')
    payload['hub-build.json'] = (json.dumps(provenance(source), sort_keys=True, indent=2) + '\n').encode('utf-8')
    # The installer reads the working tree, not the archive, so the same provenance
    # has to sit next to the sources it describes; it is generated and git-ignored.
    (source / 'hub-build.json').write_bytes(payload['hub-build.json'])
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(payload.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compresslevel=9)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build(Path(__file__).resolve().parents[1], args.output)
    print(json.dumps(dict(asset=args.output.name, sha256=hashlib.sha256(args.output.read_bytes()).hexdigest())))
