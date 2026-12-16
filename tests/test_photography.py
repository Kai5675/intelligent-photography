"""Windows D3 menu. No test authorizes a render, API, SSH connection or browser."""
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'nt', 'Windows menu')
class PhotographyMenuTests(unittest.TestCase):
    def check(self, *args, answers='', success=True, env=None):
        command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                   '-File', str(ROOT/'scripts/photography.ps1'), '-CheckOnly', *args]
        environment = {k:v for k,v in os.environ.items()
                       if not k.startswith(('DASHSCOPE_', 'MCP_', 'HK_LOCAL_PROJECT', 'HK_BLENDER_EXE', 'HK_PHOTO_ASSETS'))}
        result = subprocess.run(command, input=answers.encode(), capture_output=True, timeout=25,
                                cwd=ROOT/'tests', env={**environment, **(env or {})})
        self.assertEqual(result.returncode==0, success, result.stdout+result.stderr)
        return result.stdout

    def test_history_without_config(self):
        self.assertIn(b'HISTORY_READY', self.check('-Mode','history',env={'HK_LOCAL_PROJECT':'invalid'}))
        self.assertIn(b'HISTORY_READY', self.check(answers='1\n'))

    def test_remote_gate(self):
        self.assertIn(b'REMOTE_ENTRY_ONLY', self.check('-Mode','remote'))
        self.check('-Mode','remote','-Strategy','semantic-lite', success=False)
        self.check('-Mode','remote','-Case','ba', success=False)
        self.check('-Mode','remote','-Task','match_view', success=False)

    def test_local_missing_data_never_falls_back_to_remote(self):
        out = self.check('-Mode','local',env={'HK_PHOTO_ASSETS':str(ROOT/'tests'),'HK_BLENDER_EXE':str(ROOT/'README.md')},success=False)
        self.assertNotIn(b'REMOTE_ENTRY_ONLY',out)

    @unittest.skipUnless(all((ROOT/'assets/local'/c/'scene.blend').is_file() for c in ('waterspeed','window_vase')),
                         'Optional local scene bundle required')
    def test_prepared_pairs(self):
        # -ResolveOnly checks the path without executing the file.
        env = {'HK_BLENDER_EXE':str(ROOT/'README.md')}
        self.assertIn(b'ab semantic-lite match_view', self.check(answers='2\n',env=env))
        self.assertIn(b'ba basic composition_only', self.check('-Mode','local','-Strategy','basic','-Case','ba',env=env))
        self.assertIn(b'vase semantic-lite keep_view', self.check('-Mode','local','-Case','vase',env=env))
        self.assertIn(b'ba semantic-lite composition_only',
                      self.check('-Mode','local','-Case','ba','-Task','composition_only',env=env))
        for args in [('-Strategy','basic','-Task','match_view'), ('-Case','vase','-Task','match_view'),
                     ('-Case','ab','-Task','keep_view')]:
            self.check('-Mode','local',*args,env=env,success=False)
