"""Registration migration tests; synthetic configuration only."""
import importlib.util
import json
from pathlib import Path
import unittest
import tomllib

spec = importlib.util.spec_from_file_location('desktop_installer', Path(__file__).with_name('install-desktop.py'))
if not Path(spec.origin).exists():
    spec = importlib.util.spec_from_file_location('desktop_installer', Path(__file__).parent / 'install-desktop.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
OLD = Path('C:/fixture/old/launch-browser.py')
NEW = Path('C:/fixture/new/launch-desktop.py')


class MigrationTests(unittest.TestCase):
    def test_pi_preserves_other_settings(self):
        before = {'mcpServers':{'discord_personal':{'command':'reviewed-python', 'args':['-B','-X','utf8',str(OLD)],'enabled':True},
                                 'other':{'command':'unchanged','env':{'SAFE_FIXTURE':'value'}}}, 'ui':'preserve'}
        after = json.loads(installer.updated_pi(json.dumps(before), OLD, NEW))
        after['mcpServers']['discord_personal']['args'][-1] = str(OLD)
        self.assertEqual(after,before)

    def test_pi_refuses_unexpected_launcher(self):
        before = {'mcpServers':{'discord_personal':{'args':['other']}}}
        with self.assertRaises(RuntimeError):
            installer.updated_pi(json.dumps(before),OLD,NEW)

    def test_codex_preserves_every_other_field(self):
        before = "# preserve comment\n[preferences]\nmodel = 'fixture'\n[mcp_servers.discord_personal]\ncommand = 'python'\nargs = ['-B', '-X', 'utf8', '"+str(OLD)+"']\n[mcp_servers.other]\ncommand = 'other'\n"
        after = installer.updated_codex(before,OLD,NEW)
        self.assertIn('# preserve comment',after)
        checked = tomllib.loads(after)
        checked['mcp_servers']['discord_personal']['args'][-1] = str(OLD)
        self.assertEqual(checked,tomllib.loads(before))

    def test_codex_refuses_changed_registration(self):
        with self.assertRaises(RuntimeError):
            installer.updated_codex("[mcp_servers.discord_personal]\nargs=['other']",OLD,NEW)

    def test_codex_refuses_ambiguous_path(self):
        before = "x='"+str(OLD)+"'\n[mcp_servers.discord_personal]\nargs=['-B','-X','utf8','"+str(OLD)+"']"
        with self.assertRaises(RuntimeError):
            installer.updated_codex(before,OLD,NEW)


    def test_descriptor_preserves_settings(self):
        before = {'id':'discord_personal','command':'old-python','args':['-B','-X','utf8',str(OLD)],'enabled':True,'env':{'SAFE_FIXTURE':'value'},'other':{'keep':1}}
        after = json.loads(installer.updated_descriptor(json.dumps(before),OLD,NEW,Path('new-python')))
        self.assertEqual(after['args'][-1],str(NEW))
        self.assertEqual(after['command'],'new-python')
        after['command']=before['command']
        after['args'][-1]=str(OLD)
        self.assertEqual(after,before)

    def test_descriptor_refuses_other_server_or_launcher(self):
        for server in [{'id':'other','args':['-B','-X','utf8',str(OLD)]}, {'id':'discord_personal','args':['other']}]:
            with self.assertRaises(RuntimeError):
                installer.updated_descriptor(json.dumps(server),OLD,NEW,Path('python'))


if __name__ == '__main__':
    unittest.main()
