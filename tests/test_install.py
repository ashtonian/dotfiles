"""install.sh, piped into bash as a new machine runs it."""
import stat
import subprocess

from tests.support import ROOT, Fixture


class Install(Fixture):
    """install.sh piped into bash, as `curl ... | bash -s -- ...` runs it, with no terminal for prompts."""

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        dotfiles = self.home / '.dotfiles'
        (dotfiles / '.git').mkdir(parents=True)
        for theme in ('colorls',):
            (self.home / '.sync' / theme).mkdir(parents=True)
        (dotfiles / 'profiles').mkdir()
        (dotfiles / 'profiles/base.toml').write_text('# Every machine.\n')
        self.audit = self.path / 'audit'
        sync = dotfiles / 'sync.sh'
        sync.write_text('#!/bin/sh\nprintf "sync.sh %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\n'
                        'case " ${DOTFILES_TEST_SYNC_FAILS:-} " in *" $1 "*) exit 1 ;; esac\n')
        sync.chmod(0o755)
        for tool in ('sudo', 'xcode-select', 'brew', 'git', 'go', 'dotfiles'):
            self.cli(tool, f'printf "{tool} %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        self.machine = self.home / '.config/dotfiles/machine.toml'
        self.env.update(HOME=str(self.home), DOTFILES_TEST_AUDIT=str(self.audit),
                        DOTFILES_BIN=str(self.bin / 'dotfiles'))
        self.env.pop('XDG_CONFIG_HOME', None)
        self.env.pop('DOTFILES_PROFILES', None)

    def install(self, *args):
        return subprocess.run(['/bin/bash', '-s', '--', *args], input=(ROOT / 'install.sh').read_text(),
                              cwd=self.path, env=self.env, capture_output=True, text=True, timeout=60,
                              start_new_session=True, check=False)

    def sync_fails(self, *subcommands):
        """The sync.sh subcommands that fail from now on."""
        self.env['DOTFILES_TEST_SYNC_FAILS'] = ' '.join(subcommands)

    def apply_exits(self, status):
        self.cli('dotfiles', 'printf "dotfiles %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\n'
                             f'case "$1" in apply) exit {status} ;; esac')

    def steps(self):
        """What the install ran of sync.sh and the engine, in order."""
        if not self.audit.exists():
            return []
        return [line.split(' --')[0] for line in self.audit.read_text().splitlines()
                if line.startswith(('sync.sh', 'dotfiles'))]

    def test_installs_through_the_engine(self):
        p = self.install('--profiles', 'base,dev')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('Installation complete', p.stdout)
        steps = [line for line in self.audit.read_text().splitlines()
                 if line.startswith(('sync.sh', 'dotfiles'))]
        # The LaunchAgents load last: the sync job runs at load, and would take
        # the sync lock from the package steps.
        self.assertEqual(steps, ['sync.sh build',
                                 f'dotfiles init --repo {self.home}/.dotfiles --profiles base,dev',
                                 f'dotfiles apply --repo {self.home}/.dotfiles --launch-agents=false',
                                 'sync.sh brewfile', 'sync.sh mise', 'sync.sh github-mcp', 'sync.sh apply'])
        self.assertNotIn('stow', self.audit.read_text())

    def test_keeps_an_existing_machine_manifest(self):
        self.machine.parent.mkdir(parents=True)
        original = 'overlays = ["example"]\nprofiles = ["base"]\n[features]\ndisable = ["tool.gh"]\n'
        self.machine.write_text(original)
        for args, env_profiles in [((), ''), (('--profiles', 'dev'), ''), ((), 'dev')]:
            with self.subTest(args=args, env_profiles=env_profiles):
                self.env['DOTFILES_PROFILES'] = env_profiles
                p = self.install(*args)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertNotIn('dotfiles init', self.audit.read_text())
                self.assertIn('sync.sh apply', self.audit.read_text())
                self.assertEqual(self.machine.read_text(), original)

    def test_without_profiles_or_a_terminal_it_stops_before_installing(self):
        p = self.install()
        self.assertEqual(p.returncode, 64, p.stdout + p.stderr)
        self.assertIn('--profiles', p.stdout)
        self.assertNotIn('sync.sh', self.audit.read_text() if self.audit.exists() else '')

    def test_a_stage_that_fails_is_named_and_the_rest_still_run(self):
        self.sync_fails('brewfile')
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('packages failed (exit 1)\n', p.stdout)
        self.assertIn('Installation incomplete\n', p.stdout)
        self.assertIn('  failed: packages\n', p.stdout)
        self.assertNotIn('not run', p.stdout)
        self.assertNotIn('Installation complete', p.stdout)
        self.assertEqual(self.steps()[-4:], ['sync.sh brewfile', 'sync.sh mise', 'sync.sh github-mcp', 'sync.sh apply'])

    def test_every_stage_that_fails_is_named(self):
        self.sync_fails('brewfile', 'github-mcp')
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('  failed: packages github-mcp\n', p.stdout)
        self.assertEqual(self.steps()[-1], 'sync.sh apply')

    def test_a_stage_is_not_run_for_want_of_one_that_failed(self):
        self.sync_fails('build')
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('  failed: features\n', p.stdout)
        self.assertIn('  not run, for want of those: packages tools github-mcp launch-agents\n', p.stdout)
        self.assertIn('Not running packages: it needs features\n', p.stdout)
        self.assertEqual(self.steps(), ['sync.sh build'], 'nothing was installed on a build that failed')

    def test_what_needed_a_stage_that_was_not_run_is_not_run_either(self):
        self.cli('xcode-select', 'exit 1')
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('xcode-select --install could not start the installer', p.stdout)
        self.assertIn('  failed: xcode\n', p.stdout)
        self.assertIn('  not run, for want of those: homebrew dotfiles profiles themes go features packages tools '
                      'github-mcp launch-agents macos-preferences\n', p.stdout)
        self.assertEqual(self.steps(), [])

    def test_command_line_tools_that_never_arrive_end_the_wait(self):
        self.cli('xcode-select', '[ "$1" = --install ]')
        self.env['XCODE_INSTALL_TIMEOUT'] = '0'
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('The Xcode Command Line Tools were not installed within 0s', p.stdout)
        self.assertIn('  failed: xcode\n', p.stdout)

    def test_an_apply_that_leaves_items_for_the_owner_is_not_a_failure(self):
        self.apply_exits(1)
        attention = self.home / '.local/state/dotfiles/attention'
        attention.parent.mkdir(parents=True)
        attention.write_text('drive access: run dotfiles-drive-access grant\n')
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('Installation complete', p.stdout)
        self.assertIn(f"Waiting for you: features launch-agents. '{self.bin}/dotfiles doctor' lists what each needs.\n",
                      p.stdout)
        self.assertEqual(self.steps()[-4:], ['sync.sh brewfile', 'sync.sh mise', 'sync.sh github-mcp', 'sync.sh apply'],
                         'what needs the features still ran')

    def test_an_apply_that_cannot_finish_fails_its_stage(self):
        for status in (2, 70):
            with self.subTest(status=status):
                self.audit.unlink(missing_ok=True)
                self.apply_exits(status)
                p = self.install('--profiles', 'base')
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn(f'features failed (exit {status})\n', p.stdout)
                self.assertIn('  not run, for want of those: packages tools github-mcp launch-agents\n', p.stdout)
                self.assertEqual(self.steps(), ['sync.sh build', 'dotfiles init', 'dotfiles apply'])

    def test_a_rerun_after_the_fix_finishes(self):
        self.sync_fails('brewfile')
        self.assertEqual(self.install('--profiles', 'base').returncode, 1)
        self.sync_fails()
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('Installation complete', p.stdout)
        self.assertNotIn('Installation incomplete', p.stdout)

    def test_a_repeat_install_leaves_the_checkout_at_its_commit(self):
        """Sync receives, and checks who signed what it receives; the installer fetches nothing."""
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([line for line in self.audit.read_text().splitlines() if line.startswith('git ')], [])

    def test_says_when_this_machine_trusts_no_signing_key(self):
        missing = 'This machine trusts no signing key yet, so sync installs no commit it receives.'
        p = self.install('--profiles', 'base')
        self.assertIn(missing, p.stdout)
        self.assertIn(f'{self.home}/.config/dotfiles/trusted-signers', p.stdout)
        trusted = self.home / '.config/dotfiles/trusted-signers'
        trusted.parent.mkdir(parents=True, exist_ok=True)
        trusted.write_text('0123456789ABCDEF0123456789ABCDEF01234567\n')
        p = self.install('--profiles', 'base')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn(missing, p.stdout)


class PasswordlessSudo(Fixture):
    """install.sh's passwordless-sudo step against a sudoers file of the test's own, with a sudo
    that runs the command as this user and a visudo that rejects what the test says."""

    RULE = 'Defaults:fixture    !requiretty\nfixture ALL=(ALL) NOPASSWD: ALL\n'

    def setUp(self):
        super().setUp()
        self.sudoers = self.path / 'etc/sudoers'
        self.rules = self.path / 'etc/sudoers.d'
        self.sudoers.parent.mkdir()
        self.sudoers.write_text('root ALL=(ALL) ALL\n')
        self.drafts = self.path / 'tmp'
        self.drafts.mkdir()
        self.cli('sudo', 'exec "$@"')
        self.cli('visudo', '[ "$1" = -cf ] || exit 2\n'
                           'if [ -n "${DOTFILES_TEST_VISUDO_REJECTS:-}" ] && grep -q "$DOTFILES_TEST_VISUDO_REJECTS" "$2"; '
                           'then echo "syntax error" >&2; exit 1; fi')
        self.env.update(SUDOERS_FILE=str(self.sudoers), SUDOERS_DIR=str(self.rules), LOGNAME='fixture',
                        TMPDIR=str(self.drafts))

    def enable(self):
        return self.bash('enable_passwordless_sudo', source='install.sh')

    def files(self):
        """Every file under the fixture's /etc and its drafts."""
        return sorted(str(file.relative_to(self.path)) for root in (self.sudoers.parent, self.drafts)
                      for file in root.rglob('*') if file.is_file())

    def test_installs_the_rule_and_the_line_that_includes_it(self):
        p = self.enable()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rule = self.rules / 'fixture'
        self.assertEqual(rule.read_text(), self.RULE)
        self.assertEqual(stat.S_IMODE(rule.stat().st_mode), 0o440)
        self.assertEqual(self.sudoers.read_text(), f'root ALL=(ALL) ALL\n#includedir {self.rules}\n')
        self.assertEqual(stat.S_IMODE(self.sudoers.stat().st_mode), 0o440)
        self.assertEqual(self.files(), ['etc/sudoers', 'etc/sudoers.d/fixture'], 'no candidate or draft is left')

    def test_a_sudoers_file_that_includes_the_directory_is_left_alone(self):
        for include in (f'#includedir {self.rules}', f'@includedir {self.rules}/', f'#includedir   {self.rules}  '):
            with self.subTest(include):
                original = f'root ALL=(ALL) ALL\n{include}\n'
                self.sudoers.write_text(original)
                before = self.sudoers.stat().st_ino
                p = self.enable()
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(self.sudoers.read_text(), original)
                self.assertEqual(self.sudoers.stat().st_ino, before, 'it was not rewritten')
                self.assertEqual((self.rules / 'fixture').read_text(), self.RULE)

    def test_a_file_that_does_not_end_in_a_newline_gets_the_line_on_its_own(self):
        self.sudoers.write_text('root ALL=(ALL) ALL')
        p = self.enable()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.sudoers.read_text(), f'root ALL=(ALL) ALL\n#includedir {self.rules}\n')

    def test_a_rule_visudo_rejects_changes_nothing(self):
        self.env['DOTFILES_TEST_VISUDO_REJECTS'] = 'NOPASSWD'
        p = self.enable()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'visudo rejected the rule for {self.rules}/fixture; nothing was changed', p.stdout)
        self.assertEqual(self.sudoers.read_text(), 'root ALL=(ALL) ALL\n')
        self.assertEqual(self.files(), ['etc/sudoers'])

    def test_a_sudoers_file_visudo_rejects_with_the_line_added_changes_nothing(self):
        """The file every sudo reads: one that does not parse leaves no sudo to repair it."""
        self.env['DOTFILES_TEST_VISUDO_REJECTS'] = 'includedir'
        p = self.enable()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'visudo rejected {self.sudoers} with the line "#includedir {self.rules}" added; nothing was changed',
                      p.stdout)
        self.assertEqual(self.sudoers.read_text(), 'root ALL=(ALL) ALL\n')
        self.assertEqual(self.files(), ['etc/sudoers'], 'the rule that passed was not installed either')

    def test_an_existing_rule_is_replaced_whole(self):
        self.rules.mkdir()
        (self.rules / 'fixture').write_text('fixture ALL=(ALL) ALL\n')
        p = self.enable()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.rules / 'fixture').read_text(), self.RULE)

    def test_a_user_name_sudoers_could_misread_is_refused(self):
        for name in ('fix ture', 'fixture,other', 'ALL=(ALL)', '../fixture'):
            with self.subTest(name):
                self.env['LOGNAME'] = name
                p = self.enable()
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn(f'Invalid username: {name}', p.stdout)
                self.assertEqual(self.files(), ['etc/sudoers'])
