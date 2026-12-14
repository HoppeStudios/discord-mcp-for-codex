"""Integrity checked Windows UI Automation Discord MCP launcher."""
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import runpy
import sys

root = Path(__file__).resolve().parent
manifest = json.loads((root / 'manifest.json').read_text('utf-8'))
for name, expected in manifest['files'].items():
    if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
        raise RuntimeError('Desktop adapter integrity changed; review and reinstall before use.')
if hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest() != manifest['python_sha256']:
    raise RuntimeError('The reviewed Python runtime changed; review before use.')
for name, expected in manifest['dependencies'].items():
    if version(name) != expected:
        raise RuntimeError('A reviewed UI Automation dependency changed: ' + name)
os.environ['DISCORD_DESKTOP_DATA_DIR'] = manifest['data_dir']
# run_path does not reliably add its directory to sys.path in embedded clients.
sys.path.insert(0, str(root))
runpy.run_path(str(root / 'desktop_adapter.py'), run_name='__main__')
