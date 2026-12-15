"""Synthetic package tests: no Discord access, tasks, servers, or live registrations."""
from contextlib import nullcontext
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch, Mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]

def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj

adapter = module('hub_package_adapter_tested', 'hub_package_install.py')
builder = module('hub_package_builder_tested', 'build-hub-package.py')
installer = module('hub_package_installer_tested', 'install-desktop.py')


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('PI_SCRATCH_DIR'))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'home'
        self.local = self.root / 'local'
        self.hub = self.root / 'hh.exe'
        self.hub.write_bytes(b'fixture')
        self.old = self.root / 'old/launch-desktop.py'
        self.old.parent.mkdir()
        self.old.write_bytes(b'fixture launcher')
        self.data = self.root / 'receipts'
        self.descriptor = self.home / '.agents/servers/discord_personal.json'
        self.descriptor.parent.mkdir(parents=True)
        self.descriptor.write_text(json.dumps(dict(id='discord_personal', command=sys.executable,
            args=['-B', '-X', 'utf8', str(self.old)], enabled=True, env={'fixture':'preserve'})), 'utf-8')
        self.request = dict(schema=1, operation_id='fixture-operation-1', action='install',
            id=adapter.APP_ID, version=adapter.VERSION, install_root=str(self.root / 'install'),
            receipt_path=str(self.root / 'operation/receipt.json'), hub_executable=str(self.hub),
            hub_data_dir=str(self.root / 'hub-data'))
        self.journal = self.local / 'HoppeHub/package-adapters/discord/operation.json'

    def run_execute(self, active=False, fail=False):
        fake = types.SimpleNamespace(updated_pi=installer.updated_pi, updated_codex=installer.updated_codex,
            updated_descriptor=installer.updated_descriptor, tomllib=installer.tomllib,
            install=Mock(side_effect=RuntimeError('synthetic crash') if fail else None))
        registrar = types.SimpleNamespace(register=Mock())
        with patch.object(adapter, 'installation_lock', return_value=nullcontext()), \
             patch.object(adapter, 'verify_payload', return_value={'data_dir':str(self.data)}), \
             patch.object(adapter, 'active_payload', return_value=active), \
             patch.object(adapter, 'hub_health') as health, \
             patch.object(adapter, 'load_module', side_effect=[fake, registrar]):
            result = adapter.execute(self.request, ROOT, self.home, self.local)
        return result, fake, registrar, health

    def test_request_validation_and_no_coercion(self):
        self.assertEqual(adapter.validate_request(self.request), self.request)
        for key, value in [('schema', True), ('id','other'), ('version','99.0.0'),
                ('operation_id','../escape'), ('install_root','relative'), ('action','execute')]:
            bad = dict(self.request, **{key:value})
            with self.subTest(key=key), self.assertRaises(ValueError):
                adapter.validate_request(bad)

    def test_active_payload_defers_without_app_mutation(self):
        before = self.descriptor.read_bytes()
        result, fake, registrar, health = self.run_execute(active=True)
        self.assertEqual(result['status'], 'deferred')
        self.assertEqual(json.loads(Path(self.request['receipt_path']).read_text()), result)
        self.assertEqual(self.descriptor.read_bytes(), before)
        self.assertFalse(Path(self.request['install_root']).exists())
        fake.install.assert_not_called()
        registrar.register.assert_not_called()
        health.assert_not_called()

    def test_deferred_same_id_retry_and_success(self):
        first, *_ = self.run_execute(active=True)
        second, fake, registrar, health = self.run_execute(active=False)
        self.assertEqual(first['operation_id'], second['operation_id'])
        self.assertEqual(second['status'], 'installed')
        fake.install.assert_called_once()
        registrar.register.assert_called_once_with(self.request['hub_executable'], self.descriptor,
                                                    self.request['hub_data_dir'])
        health.assert_called_once()

    def test_crash_blocks_all_installer_replay(self):
        with self.assertRaisesRegex(RuntimeError, 'synthetic crash'):
            self.run_execute(fail=True)
        self.assertEqual(json.loads(self.journal.read_text())['phase'], 'mutating')
        for operation in ('fixture-operation-1', 'different-operation'):
            self.request['operation_id'] = operation
            with self.assertRaisesRegex(ValueError, 'previous_operation_uncertain'):
                self.run_execute()

    def test_success_receipt_recovery_never_reinstalls(self):
        original, *_ = self.run_execute()
        Path(self.request['receipt_path']).unlink()
        recovered, fake, registrar, health = self.run_execute()
        self.assertEqual(recovered, original)
        fake.install.assert_not_called()
        registrar.register.assert_not_called()
        health.assert_called_once()

    def test_operation_id_cannot_be_rebound(self):
        self.run_execute(active=True)
        self.request['install_root'] = str(self.root / 'other')
        with self.assertRaisesRegex(ValueError, 'operation_id_reused'):
            self.run_execute()

    def test_unexpected_pi_registration_stops_before_mutation(self):
        config = self.home / '.pi/agent/mcp.json'
        config.parent.mkdir(parents=True)
        before = json.dumps({'mcpServers':{'discord_personal':{'command':sys.executable,'args':['changed']}}})
        config.write_text(before)
        with self.assertRaises(RuntimeError):
            self.run_execute()
        self.assertFalse(self.journal.exists())
        self.assertEqual(config.read_text(), before)

    def test_payload_integrity_runtime_dependencies_and_receipts(self):
        manifest = dict(transport='discord-rest', data_dir=str(self.data),
            python_sha256=adapter.digest(sys.executable), files={self.old.name:adapter.digest(self.old)},
            dependencies={name:'fixture' for name in adapter.DEPENDENCIES})
        path = self.old.parent / 'manifest.json'
        path.write_text(json.dumps(manifest))
        with patch.object(adapter, 'dependency_version', return_value='fixture'):
            self.assertEqual(adapter.verify_payload(self.old, sys.executable), manifest)
            self.old.write_bytes(b'tampered')
            with self.assertRaisesRegex(ValueError, 'payload_integrity'):
                adapter.verify_payload(self.old, sys.executable)
        self.old.write_bytes(b'fixture launcher')
        with patch.object(adapter, 'dependency_version', return_value='changed'):
            with self.assertRaisesRegex(ValueError, 'runtime_dependency'):
                adapter.verify_payload(self.old, sys.executable)

    def test_retired_transport_payload_can_still_be_replaced(self):
        manifest = dict(transport='desktop-uia', data_dir=str(self.data),
            python_sha256=adapter.digest(sys.executable), files={self.old.name:adapter.digest(self.old)},
            dependencies={name:'fixture' for name in adapter.DEPENDENCIES})
        (self.old.parent / 'manifest.json').write_text(json.dumps(manifest))
        with patch.object(adapter, 'dependency_version', return_value='fixture'):
            legacy = (adapter.TRANSPORT, *adapter.RETIRED_TRANSPORTS)
            self.assertEqual(adapter.verify_payload(self.old, sys.executable, legacy), manifest)
            with self.assertRaisesRegex(ValueError, 'reviewed_payload_required'):
                adapter.verify_payload(self.old, sys.executable)
            with self.assertRaisesRegex(ValueError, 'reviewed_payload_required'):
                adapter.verify_payload(self.old, sys.executable, (adapter.TRANSPORT,))

    def test_real_installer_preserves_settings_and_receipts(self):
        manifest = dict(transport='discord-rest', data_dir=str(self.data),
            python_sha256=adapter.digest(sys.executable), files={self.old.name:adapter.digest(self.old)},
            dependencies={name:'fixture' for name in adapter.DEPENDENCIES})
        (self.old.parent / 'manifest.json').write_text(json.dumps(manifest))
        self.data.mkdir()
        (self.data / 'receipt.json').write_bytes(b'original private receipt fixture')
        pi = self.home / '.pi/agent/mcp.json'
        pi.parent.mkdir(parents=True)
        original = dict(mcpServers=dict(discord_personal=json.loads(self.descriptor.read_text()),
            unrelated=dict(command='untouched', env=dict(fixture='preserve'))), ui='preserve')
        pi.write_text(json.dumps(original))
        codex = self.home / '.codex/config.toml'
        codex.parent.mkdir(parents=True)
        codex_before = b'[mcp_servers.discord_personal]\r\ncommand = "independent-codex-launcher"\r\nargs = ["other-version"]\r\n'
        codex.write_bytes(codex_before)
        registrar = types.SimpleNamespace(register=Mock())
        with patch.object(adapter, 'active_payload', return_value=False), \
             patch.object(adapter, 'dependency_version', return_value='fixture'), \
             patch.object(installer, 'version', return_value='fixture'), \
             patch.object(adapter, 'load_module', side_effect=[installer, registrar]), \
             patch.object(adapter, 'hub_health'):
            result = adapter.execute(self.request, ROOT, self.home, self.local)
        self.assertEqual(result['status'], 'installed')
        migrated = json.loads(pi.read_text())
        new_launcher = migrated['mcpServers']['discord_personal']['args'][-1]
        self.assertTrue(Path(new_launcher).is_file())
        migrated['mcpServers']['discord_personal']['args'][-1] = str(self.old)
        self.assertEqual(migrated, original)
        self.assertEqual(codex.read_bytes(), codex_before)
        self.assertEqual((self.data / 'receipt.json').read_bytes(), b'original private receipt fixture')
        self.assertTrue(self.old.is_file())
        self.assertFalse((Path(result['installation']) / 'auto-reply-settings.json').exists())

    def test_archive_reproducibility_and_exact_manifest(self):
        one, two = self.root / 'one.zip', self.root / 'two.zip'
        builder.build(ROOT, one)
        builder.build(ROOT, two)
        self.assertEqual(one.read_bytes(), two.read_bytes())
        with zipfile.ZipFile(one) as archive:
            manifest = json.loads(archive.read('hub-package.json'))
            self.assertEqual(manifest['id'], adapter.APP_ID)
            self.assertEqual(manifest['version'], adapter.VERSION)
            self.assertEqual(set(archive.namelist()), {'hub-package.json', 'hub-build.json', *builder.FILES})
            self.assertEqual({item['path'] for item in manifest['files']}, set(archive.namelist()) - {'hub-package.json'})
            for item in manifest['files']:
                self.assertEqual(item['sha256'], hashlib.sha256(archive.read(item['path'])).hexdigest())

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell entrypoint')
    def test_missing_runtime_receipt_is_safe_and_retryable(self):
        self.descriptor.unlink()
        request_path = self.root / 'request.json'
        request_path.write_text(json.dumps(self.request))
        package, stage = self.root / 'package.zip', self.root / 'stage'
        builder.build(ROOT, package)
        with zipfile.ZipFile(package) as archive:
            archive.extractall(stage)
        args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File',
                str(stage / 'Install-HubPackage.ps1'), '-RequestPath', str(request_path)]
        env = dict(os.environ, USERPROFILE=str(self.home), PSModulePath=str(self.root / 'foreign-modules'))
        for _ in range(2):
            result = subprocess.run(args, env=env, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            received = json.loads(Path(self.request['receipt_path']).read_text('utf-8-sig'))
            self.assertEqual(received['status'], 'deferred')
            self.assertEqual(received['reason'], 'runtime_missing')
            self.assertEqual(received['operation_id'], self.request['operation_id'])
        self.assertFalse(Path(self.request['install_root']).exists())
        self.assertFalse(self.descriptor.exists())
        self.assertFalse(self.journal.exists())

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell entrypoint')
    def test_bootstrap_verifies_runtime_before_dispatch(self):
        entrypoint = self.root / 'Install-HubPackage.ps1'
        entrypoint.write_bytes((ROOT / entrypoint.name).read_bytes())
        scripts = self.root / 'scripts'
        scripts.mkdir()
        marker = scripts / 'executed'
        (scripts / 'hub_package_install.py').write_text(
            "from pathlib import Path\nPath(__file__).with_name('executed').write_text('fixture')\n")
        manifest_path = self.old.parent / 'manifest.json'
        manifest = dict(transport='discord-rest', python_sha256='0' * 64)
        manifest_path.write_text(json.dumps(manifest))
        env = dict(os.environ, USERPROFILE=str(self.home), PSModulePath=str(self.root / 'foreign-modules'))
        args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(entrypoint),
                '-RequestPath', str(self.root / 'request.json')]
        result = subprocess.run(args, env=env, capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'runtime_integrity_mismatch', result.stderr)
        self.assertFalse(marker.exists())
        manifest['python_sha256'] = adapter.digest(sys.executable)
        manifest_path.write_text(json.dumps(manifest))
        result = subprocess.run(args, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertEqual(marker.read_text(), 'fixture')

    @unittest.skipUnless(sys.platform == 'win32', 'Windows app adapter uses an OS byte-range lock')
    def test_real_overlap_lock(self):
        path = self.root / 'lock'
        with adapter.installation_lock(path):
            with self.assertRaisesRegex(ValueError, 'installation_busy'):
                with adapter.installation_lock(path):
                    self.fail('overlapping lock acquired')


if __name__ == '__main__':
    unittest.main()
