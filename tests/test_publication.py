"""Portable historical paths and credential scanning; no network or real credentials."""
from pathlib import Path
import os
import runpy
import tempfile
import unittest
from unittest.mock import patch

from hk_agent.adapters import ROOT
from scripts.recorded_paths import project_file


class PublicationTests(unittest.TestCase):
    def test_old_windows_paths_resolve_to_new_checkout_even_if_original_exists(self):
        with tempfile.TemporaryDirectory(prefix='new checkout ') as directory:
            root=Path(directory).resolve()
            value=str(ROOT/'test-results/camera-b4190914bef5/view-a.png')
            self.assertEqual(project_file(value,root),root/'test-results/camera-b4190914bef5/view-a.png')

    def test_relative_paths_use_checkout_not_current_directory(self):
        root=ROOT/'tools/runtime/example'
        self.assertEqual(project_file('lmh/agent_tools.py',root),root/'lmh/agent_tools.py')
        with self.assertRaises(ValueError):project_file('test-results/../private',root)

    def test_secret_scan_reports_only_location_and_accepts_test_placeholders(self):
        scanner=runpy.run_path(str(ROOT/'scripts/prepare-release.py'))['findings']
        fake='sk-'+'x'*40
        report=scanner(('API_KEY="'+fake+'"').encode(),'example.py')
        self.assertTrue(report)
        self.assertNotIn(fake,str(report))
        self.assertEqual(scanner(b'password="unit-test-placeholder"','test.py'),[])

    def test_git_allowlist_excludes_credentials_environments_and_large_assets(self):
        module=runpy.run_path(str(ROOT/'scripts/prepare-release.py'))
        with tempfile.TemporaryDirectory(prefix='release allowlist ') as directory:
            root=Path(directory).resolve()
            (root/'.gitignore').write_bytes((ROOT/'.gitignore').read_bytes())
            for name in ('.env.example','.env','.env.local','visionlab.password','id_ed25519',
                         '.venv/pyvenv.cfg','xly/model.ply','reports/debug.txt'):
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('unit-test-placeholder')
            # Earlier environment-restoration tests can drop empty host-injected
            # GIT_CONFIG_VALUE entries on Windows. This fixture tests our ignore
            # rules, independently of the test host's command-line Git settings.
            with patch.dict(os.environ,{'GIT_CONFIG_COUNT':'0'}):
                self.assertEqual(module['candidates'](root),['.env.example','.gitignore'])


if __name__=='__main__':
    unittest.main()
