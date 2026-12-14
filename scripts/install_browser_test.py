import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('installer', Path(__file__).with_name('install-browser.py'))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTests(unittest.TestCase):
    def test_markerless_skill_upgrade_preserves_settings_and_pins_launcher(self):
        with tempfile.TemporaryDirectory() as folder:
            # Windows runners may expose TEMP through an 8.3 alias.
            root = Path(folder).resolve()
            codex = root / 'codex'
            skill = codex / 'skills/discord-messages'
            (skill / 'scripts').mkdir(parents=True)
            skill_text = '# Owner instructions\nUse discord_personal. Preserve this text.\n'
            (skill / 'SKILL.md').write_text(skill_text, 'utf-8')
            (skill / 'scripts/send_discord_message.py').write_text('# reviewed helper', 'utf-8')
            previous = root / 'previous'
            python = str(Path(sys.executable).resolve())
            config = f"[mcp_servers.other]\ncommand = 'unchanged'\n[mcp_servers.discord_personal]\ncommand = '{python}'\nargs = ['-B', '-X', 'utf8', '{previous / 'launch-browser.py'}']\ntimeout = 120\n"
            (codex / 'config.toml').write_text(config, 'utf-8')
            args = argparse.Namespace(codex_home=str(codex), install_dir=str(root/'candidate'),
                                      data_dir=str(root/'receipts'), previous_install_dir=str(previous))
            with patch.object(installer, 'version', return_value='fixture-sdk'):
                installer.install(args)
            after = tomllib.loads((codex/'config.toml').read_text('utf-8'))
            self.assertEqual(after['mcp_servers']['other'], {'command':'unchanged'})
            self.assertEqual(after['mcp_servers']['discord_personal']['timeout'], 120)
            self.assertEqual((skill/'SKILL.md').read_text('utf-8'), skill_text)
            manifest = json.loads((root/'candidate/manifest.json').read_text('utf-8'))
            self.assertEqual(manifest['version'], '0.3.3')
            self.assertIn('launch-browser.py', [Path(row['path']).name for row in manifest['files']])
            for row in manifest['files']:
                self.assertEqual(hashlib.sha256(Path(row['path']).read_bytes()).hexdigest(), row['sha256'])
            with self.assertRaisesRegex(RuntimeError, 'empty installation'):
                installer.install(args)


if __name__ == '__main__':
    unittest.main()
