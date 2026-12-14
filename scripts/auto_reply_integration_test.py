"""Synthetic installer, native protocol and adapter-guard tests; never live sends."""
import asyncio
import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auto_reply import APP_ID, Store, defaults
from desktop_adapter import DesktopAdapter, WindowsUI
from desktop_adapter_test import FakeUI, URL, LABEL


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'auto-replies')
        self.ui = FakeUI()
        self.adapter = DesktopAdapter(self.ui, self.temp.name, lambda _: contextlib.nullcontext())
        self.args = dict(channel_url=URL, composer_label=LABEL, expected_sender='owner.test', content='Hello', request_id='auto-fixture')
        self.state = defaults()
        self.state.update(enabled=True, generation=2, expected_sender='owner.test', selected=[URL])
        self.state['deliveries']['auto-fixture'] = dict(status='pending', generation=2, args=self.args)
        self.store.save(self.state)

    def test_exact_reservation_required(self):
        self.adapter.automation_guard(2, 'auto-fixture', self.args)
        for generation, args in [(1, self.args), (2, dict(self.args, content='Different'))]:
            with self.assertRaises(RuntimeError):
                self.adapter.automation_guard(generation, 'auto-fixture', args)
        with self.assertRaisesRegex(RuntimeError, 'automation_guard_required'):
            self.adapter.deliver(**self.args)
        self.assertEqual(self.ui.writes, 0)

    def test_stop_after_typing_prevents_submit(self):
        original = self.ui.type_text
        def stop(*args):
            original(*args)
            self.state['enabled'] = False
            self.store.save(self.state)
        self.ui.type_text = stop
        with self.assertRaisesRegex(RuntimeError, 'automation_stopped'):
            self.adapter.deliver(**self.args, automation_generation=2)
        self.assertEqual(self.ui.sent, 0)
        self.assertEqual(self.ui.draft, 'Hello')

    def test_native_checkpoint_rechecks_stop_callback(self):
        # Invoke the method without creating a real Windows UI instance.
        WindowsUI.input_checkpoint(None, {'_automation_check': lambda: self.adapter.automation_guard(2, 'auto-fixture', self.args)})
        self.state['enabled'] = False
        self.store.save(self.state)
        with self.assertRaisesRegex(RuntimeError, 'automation_stopped'):
            WindowsUI.input_checkpoint(None, {'_automation_check': lambda: self.adapter.automation_guard(2, 'auto-fixture', self.args)})

    def test_discovery_dm_default_server_opt_in(self):
        server = 'https://discord.com/channels/234567890123456789/345678901234567890'
        self.ui.snapshot = lambda: dict(sender={'username': 'owner.test'}, channel_url=URL, links=[
            dict(url=URL, name='Fixture DM', control='dm'), dict(url=server, name='Fixture channel', control='channel')])
        self.assertEqual(len(self.adapter.list_conversations()['conversations']), 1)
        self.assertEqual(len(self.adapter.list_conversations(True)['conversations']), 2)
        self.assertEqual(len(self.adapter.find_conversations('Fixture')['matches']), 1)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_describe_read_and_blocked_start(self):
        provider = load('hub_provider_fixture', 'hub-provider.py')
        with tempfile.TemporaryDirectory() as temp, patch('auto_reply_runtime.installed_runtime', return_value=({}, Path(temp))):
            base = dict(version=1, app_id=APP_ID, request_id='fixture', page_id='settings')
            described = await provider.respond(dict(base, method='describe'))
            self.assertTrue(described['ok'])
            self.assertEqual([p['id'] for p in described['pages']], ['settings', 'help'])
            read = await provider.respond(dict(base, method='read'))
            self.assertTrue(read['ok'])
            self.assertFalse(read['values']['enabled'])
            self.assertFalse(any(k.startswith('channel_') for k in read['values']))
            blocked = await provider.respond(dict(base, method='action', action='start', revision='0'))
            self.assertFalse(blocked['ok'])
            self.assertEqual(blocked['message'], 'author_identity_unavailable')
            self.assertFalse(Store(temp).load()['enabled'])


class InstallTests(unittest.TestCase):
    def test_payload_manifest_and_original_receipts_preserved(self):
        installer = load('desktop_installer_fixture', 'install-desktop.py')
        with tempfile.TemporaryDirectory() as temp:
            # Registration fixtures must use the installer's canonical paths.
            root = Path(temp).resolve()
            old = root / 'old'
            old.mkdir()
            launcher = old / 'launch-desktop.py'
            launcher.write_text('# fixture', 'utf-8')
            data = root / 'receipts'
            data.mkdir()
            receipt = data / 'original.json'
            receipt.write_text('{"fixture":"preserve"}', 'utf-8')
            (old / 'manifest.json').write_text(json.dumps({'data_dir': str(data)}), 'utf-8')
            descriptor = root / 'descriptor.json'
            before = dict(id='discord_personal', command=sys.executable, args=['-B', '-X', 'utf8', str(launcher)], env={'FIXTURE': 'preserve'})
            descriptor.write_text(json.dumps(before), 'utf-8')
            dest = root / 'installed'
            args = SimpleNamespace(install_dir=str(dest), previous_launcher=str(launcher), data_dir=str(data),
                                   pi_config=None, codex_config=None, server_descriptor=str(descriptor), descriptor_previous_launcher=None)
            # Pin a real readable fixture rather than a Windows Store alias.
            runtime = root / 'python-fixture.exe'
            runtime.write_bytes(b'fixture-runtime')
            with patch.object(installer, 'version', return_value='fixture'), patch.object(installer.sys, 'executable', str(runtime)):
                installer.install(args)
            manifest = json.loads((dest / 'manifest.json').read_text('utf-8'))
            self.assertEqual(manifest['version'], '0.2.10')
            self.assertTrue({'auto_reply.py', 'auto_reply_runtime.py', 'hub_page.py', 'hub-provider.py', 'register-hub.py', 'pi_bridge.py'}.issubset(manifest['files']))
            for name, digest in manifest['files'].items():
                self.assertEqual(hashlib.sha256((dest / name).read_bytes()).hexdigest(), digest)
            after = json.loads(descriptor.read_text('utf-8'))
            self.assertEqual(after['env'], before['env'])
            self.assertEqual(receipt.read_text('utf-8'), '{"fixture":"preserve"}')
            self.assertFalse((data / 'auto-replies' / 'state.json').exists())
            self.assertEqual(launcher.read_text('utf-8'), '# fixture')


if __name__ == '__main__':
    unittest.main()
