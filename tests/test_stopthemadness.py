import hashlib
import json
import runpy
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
HOOK = runpy.run_path(str(REPO / 'bin/stopthemadness-firefox'))
FEATURE = REPO / 'features/browser.stopthemadness/home/Library/Application Support'
SETUP = runpy.run_path(str(REPO / 'features/browser.stopthemadness/home/.local/bin/stopthemadness-setup'))


class StopTheMadnessIntegration(unittest.TestCase):
    def test_only_enabled_persistent_registrations_complete_setup(self):
        ext = SETUP['EXTENSION']
        ext_id = SETUP['unpacked_id'](ext)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'Local State').write_text(json.dumps({'profile': {'last_used': 'Profile 3'}}))
            profile = SETUP['active_profile'](root)
            self.assertEqual(profile, root / 'Profile 3')
            profile.mkdir()
            record = {'path': str(ext), 'location': 8}
            prefs = {'extensions': {'settings': {ext_id: record}}}
            (profile / 'Preferences').write_text(json.dumps(prefs))
            self.assertFalse(SETUP['installed'](profile, ext_id))
            record['location'] = 4
            record['creation_flags'] = SETUP['INSTALLED_VIA_CDP']
            (profile / 'Secure Preferences').write_text(json.dumps(prefs))
            self.assertFalse(SETUP['installed'](profile, ext_id))
            record['creation_flags'] = 0
            (profile / 'Secure Preferences').write_text(json.dumps(prefs))
            self.assertTrue(SETUP['installed'](profile, ext_id))
            record['disable_reasons'] = [1]
            (profile / 'Secure Preferences').write_text(json.dumps(prefs))
            with self.assertRaisesRegex(ValueError, 'disabled'):
                SETUP['installed'](profile, ext_id)

    def test_chromium_host_accepts_the_id_of_the_bundled_directory(self):
        host = json.loads(next((FEATURE / 'Google').rglob('*.json')).read_text())
        contents = PurePosixPath(host['path']).parents[1]
        directory = contents / 'Resources/chromium'
        digest = hashlib.sha256(str(directory).encode('utf-8')).hexdigest()
        extension_id = digest[:32].translate(str.maketrans('0123456789abcdef', 'abcdefghijklmnop'))
        self.assertEqual(host['allowed_origins'], [f'chrome-extension://{extension_id}/'])

    def test_firefox_teardown_preserves_another_extension_policy(self):
        current = {HOOK['KEY']: HOOK['POLICY'], HOOK['ENABLE']: True,
                   'ExtensionSettings__another@example.org': {'installation_mode': 'allowed'}}
        teardown = HOOK['teardown']
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'markers'
            state.mkdir()
            for key in (HOOK['KEY'], HOOK['ENABLE']):
                (state / key).touch()
            command = Mock()
            with patch.dict(teardown.__globals__, STATE=state, externally_managed=lambda: False, run=command):
                teardown(current)
                teardown(current)
            command.assert_called_once_with('/usr/bin/defaults', 'delete', HOOK['DOMAIN'], HOOK['KEY'])
            self.assertTrue(current[HOOK['ENABLE']])
            self.assertFalse(state.exists())
