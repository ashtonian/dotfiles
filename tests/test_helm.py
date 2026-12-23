"""tool.helm's hooks against a registry config of the test's own."""
import json
import stat
import subprocess

from tests.support import FEATURES, Fixture


class HelmRegistryConfig(Fixture):
    """tool.helm's check and apply hooks against a registry config of the test's own."""

    def setUp(self):
        super().setUp()
        self.config = self.path / 'home/.config/helm/registry/config.json'
        self.env['HELM_REGISTRY_CONFIG'] = str(self.config)

    def hook(self, name):
        return subprocess.run([str(FEATURES / 'tool.helm/hooks' / name)], cwd=self.path, env=self.env,
                              capture_output=True, text=True, timeout=20, check=False)

    def check(self):
        p = self.hook('check')
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def write(self, text, mode=0o600):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text)
        self.config.chmod(mode)

    def test_apply_creates_a_private_file_the_check_accepts(self):
        self.assertEqual(self.check(), {'state': 'missing',
                                        'detail': f'{self.config} does not exist; apply creates it with a placeholder entry'})
        p = self.hook('apply')
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        self.assertEqual(json.loads(self.config.read_text()), {'auths': {'registry.invalid': {}}})
        self.assertFalse(self.config.is_symlink())
        for path, mode in ((self.config, 0o600), (self.config.parent, 0o700), (self.config.parent.parent, 0o700)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode, path)
        self.assertEqual([p.name for p in self.config.parent.iterdir()], ['config.json'], 'no temporary file is left')
        self.assertEqual(self.check(), {'state': 'ok', 'detail': ''})

    def test_apply_never_changes_a_file_that_exists(self):
        for text, mode in (('{"auths": {"registry.example": {}}}', 0o600), ('{"auths": {}}', 0o600),
                           ('not json', 0o600), ('{"auths": {}}', 0o644)):
            with self.subTest(text=text, mode=oct(mode)):
                self.write(text, mode)
                p = self.hook('apply')
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(f'{self.config} exists, so it is left as it is', p.stderr)
                self.assertEqual(self.config.read_text(), text)
                self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), mode)

    def test_the_check_counts_registries_as_helm_does(self):
        # Any auths entry, credsStore or credHelpers stops helm's fallback to
        # the platform's credential helper; an empty or absent auths does not.
        for text in ('{"auths": {"registry.example": {}}}', '{"credsStore": "pass"}',
                     '{"credHelpers": {"registry.example": "pass"}}'):
            with self.subTest(text):
                self.write(text)
                self.assertEqual(self.check(), {'state': 'ok', 'detail': ''})
        for text in ('', ' \n', 'null', '{}', '{"auths": {}}', '{"auths": null, "credsStore": "", "credHelpers": {}}'):
            with self.subTest(text):
                self.write(text)
                self.assertEqual(self.check(), {'state': 'drift', 'detail':
                    f'{self.config} names no registry, so helm falls back to the system credential store '
                    '(on macOS, the keychain), which agent sessions cannot use; add "registry.invalid": {} '
                    'under "auths", or delete the file and run `dotfiles apply`'})
        for text in ('not json', '[]', '{"auths": []}', '{"credsStore": 1}'):
            with self.subTest(text):
                self.write(text)
                result = self.check()
                self.assertEqual(result['state'], 'error')
                self.assertIn('helm cannot load it', result['detail'])
        self.config.unlink()
        self.config.mkdir()
        self.assertEqual(self.check(), {'state': 'error', 'detail': f'{self.config} is not a regular file'})

    def test_a_file_other_users_can_read_is_drift(self):
        self.write('{"auths": {"registry.example": {}}}', 0o644)
        self.assertEqual(self.check(), {'state': 'drift', 'detail':
            f'{self.config} is open to other users (mode 0644) and holds registry logins; run chmod 600 {self.config}'})

    def test_a_relative_path_is_refused(self):
        self.env['HELM_REGISTRY_CONFIG'] = 'config.json'
        self.assertEqual(self.check(), {'state': 'error', 'detail':
            "HELM_REGISTRY_CONFIG 'config.json' is not an absolute path; set helm.registry_config to an absolute or ~/ path"})
        p = self.hook('apply')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertFalse((self.path / 'config.json').exists(), 'nothing is created')
