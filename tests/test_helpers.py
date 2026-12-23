"""The shell helpers in lib_sh, and the stages of dotfiles-update.sh."""
import os
import shutil
import stat
import subprocess

from tests.support import FEATURES, ROOT, ZSH_DIR, Fixture, cached_eval_helper


class Helpers(Fixture):
    def test_public_ssh_key_survives_upload_and_auth_failures(self):
        key = self.path / 'fixture.pub'
        key.write_text('ssh-ed25519 EXAMPLE fixture\n')
        for failure in ('', 'auth', 'upload'):
            self.env['DOTFILES_TEST_GH_FAILURE'] = failure
            self.cli('gh', 'case "$1" in auth) [ "$DOTFILES_TEST_GH_FAILURE" != auth ];; ssh-key) [ "$DOTFILES_TEST_GH_FAILURE" != upload ];; esac')
            p = self.zsh('upload_github_ssh_key -y --dir "$1"', str(self.path))
            self.assertEqual(p.returncode == 0, not failure, p.stderr)
            self.assertTrue(key.exists())

    def test_exporters_restore_stdout(self):
        self.cli('code', 'printf "publisher.extension\\n"')
        self.cli('curl', 'printf \'{"displayName":"Fixture","shortDescription":"Example"}\\n\'')
        self.cli('brew', 'exit 0')
        self.cli('mas', 'printf "123 Example App\\n"')
        self.cli('ls', 'printf "__dotfiles_missing_fixture__\\n"')
        for name in ('vscode_list_md', 'brew_list_md', 'mas_list_md', 'chrome_list_ext_md'):
            with self.subTest(name=name):
                p = self.zsh(name + ' -o "export.md"; print STDOUT_RESTORED')
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn('STDOUT_RESTORED', p.stdout)
                self.assertNotIn('STDOUT_RESTORED', (self.path / 'export.md').read_text())
        p = self.zsh('vscode_extensions_list')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('publisher.extension', (self.path / 'vscode_extensions_list.md').read_text())

    def test_terraform_rebuild_needs_a_whole_yes(self):
        audit = self.path / 'tf-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        self.cli('terraform', 'printf "%s\\n" "$1" >> "$DOTFILES_TEST_AUDIT"')
        for answer, calls in (('not yet', []), ('no', []), ('yes', ['destroy', 'apply']), ('Y', ['destroy', 'apply'])):
            with self.subTest(answer=answer):
                audit.unlink(missing_ok=True)
                p = self.zsh('tf_destroy_apply', input=answer + '\n')
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(audit.read_text().split() if audit.exists() else [], calls)

    def test_brewfile_selection_and_invalid_inputs(self):
        (self.path / 'Brewfile-one').write_text('brew "one"\n')
        (self.path / 'Brewfile-two').write_text('brew "two"\n')
        audit = self.path / 'brew-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        self.cli('brew', 'for arg do case "$arg" in --file=*) cat "${arg#--file=}" > "$DOTFILES_TEST_AUDIT";; esac; done')
        p = self.zsh('install_brewfiles', input='1-2,2\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(audit.read_text().count('brew "one"'), 1)
        self.assertEqual(audit.read_text().count('brew "two"'), 1)
        for selection in ('0', '3', '2-1', '1-x', 'all; touch injected'):
            audit.unlink(missing_ok=True)
            p = self.zsh('install_brewfiles "$1"', selection)
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(audit.exists())
        self.assertFalse((self.path / 'injected').exists())

    def test_gitnr_stops_when_directory_already_exists(self):
        existing = self.path / 'existing'
        existing.mkdir()
        audit = self.path / 'git-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        self.cli('git', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        p = self.zsh('gitnr "$1"', str(existing))
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(audit.exists())
        self.assertFalse((self.path / 'README').exists())

    def test_output_helpers_accept_missing_argument_under_nounset(self):
        p = self.bash('set -u; ok; print_success "done"', source='lib_sh/echos.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        p = subprocess.run(['/bin/zsh', '-fc', 'set -u; source "$1"; ok',
                            'test', str(ROOT / 'lib_sh/echos.sh')], capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_quiet_update_executes_commands_and_reports_errors(self):
        audit = self.path / 'brew-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        self.cli('brew', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\nprintf "command output\\n"\nexit "${DOTFILES_TEST_BREW_EXIT:-0}"')
        args = ['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', '--brew']
        p = subprocess.run(args, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, '')
        self.assertIn('upgrade --formula', audit.read_text())
        self.assertIn('upgrade --cask', audit.read_text())
        self.env['DOTFILES_TEST_BREW_EXIT'] = '7'
        p = subprocess.run(args, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, '')
        self.assertIn('brew update failed', p.stderr)
        self.assertIn('brew cleanup failed', p.stderr, 'every step runs after a failed one')

    def update_brew_unattended(self, script):
        """`dotfiles-update.sh --quiet --brew` with no terminal, brew answering from script."""
        audit = self.path / 'brew-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        self.cli('brew', 'printf "%s NO_SUDO=%s\\n" "$*" "${HOMEBREW_NO_SUDO:-}" >> "$DOTFILES_TEST_AUDIT"\n' + script)
        p = subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', '--brew'],
                           env=self.env, capture_output=True, text=True, timeout=60, start_new_session=True,
                           check=False)
        log = (self.path / 'logs/update.log').read_text()
        return p, audit.read_text().splitlines(), log

    def test_unattended_update_retries_each_item_alone_and_leaves_root_upgrades_for_a_terminal(self):
        p, calls, log = self.update_brew_unattended(r"""case "$*" in
  "upgrade --formula") echo "Error: Your Xcode (26.1.1) is too outdated." >&2; exit 1 ;;
  "outdated --formula --json=v2") echo '{"formulae":[{"name":"ripgrep","pinned":false},{"name":"tap/x/opencode","pinned":false},{"name":"held","pinned":true}],"casks":[]}' ;;
  "upgrade --formula tap/x/opencode") echo "Error: Your Xcode (26.1.1) is too outdated." >&2; exit 1 ;;
  "upgrade --cask") exit 1 ;;
  "outdated --cask --json=v2") echo '{"formulae":[],"casks":[{"name":"wireshark-app"},{"name":"parallels"},{"name":"slack"}]}' ;;
  "upgrade --cask wireshark-app") echo "Error: wireshark-app: The pkg artifact requires sudo, but HOMEBREW_NO_SUDO is set." >&2; exit 1 ;;
  "upgrade --cask parallels") echo "touch: /Applications/Parallels Desktop.app/.homebrew-write-test: Permission denied" >&2; exit 1 ;;
  doctor) echo "Warning: Your Xcode is too outdated." >&2; exit 1 ;;
esac
exit 0""")
        self.assertEqual(p.returncode, 1, p.stderr)
        upgrades = [c for c in calls if c.startswith('upgrade')]
        self.assertEqual(upgrades, ['upgrade --formula NO_SUDO=1', 'upgrade --formula ripgrep NO_SUDO=1',
                                    'upgrade --formula tap/x/opencode NO_SUDO=1', 'upgrade --cask NO_SUDO=1',
                                    'upgrade --cask wireshark-app NO_SUDO=1', 'upgrade --cask parallels NO_SUDO=1',
                                    'upgrade --cask slack NO_SUDO=1'], 'a pinned formula is never retried')
        self.assertIn('cleanup --prune=7 NO_SUDO=1', calls, 'cleanup runs after failed upgrades')
        self.assertIn('ERROR: brew upgrade --formula failed for tap/x/opencode;', log)
        self.assertIn('WARN: Left wireshark-app parallels for a terminal', log)
        self.assertIn('run: brew upgrade --cask wireshark-app parallels', log)
        self.assertNotIn('brew upgrade --cask failed', log, 'needing root is not a failure')
        self.assertIn('WARN: brew doctor reported problems', log)

    def test_unattended_update_with_only_root_upgrades_left_succeeds(self):
        p, _, log = self.update_brew_unattended(r"""case "$*" in
  "upgrade --cask") exit 1 ;;
  "outdated --cask --json=v2") echo '{"casks":[{"name":"nordvpn"}]}' ;;
  "upgrade --cask nordvpn") echo "Error: nordvpn: The pkg artifact requires sudo, but HOMEBREW_NO_SUDO is set." >&2; exit 1 ;;
esac
exit 0""")
        self.assertEqual(p.returncode, 0, p.stderr + log)
        self.assertIn('WARN: Left nordvpn for a terminal', log)
        self.assertIn('Homebrew update complete', log)

    def test_only_the_owner_reads_the_update_log(self):
        self.addCleanup(os.umask, os.umask(0o022))
        log = self.path / 'logs/update.log'
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    log.chmod(0o644)
                p, _, _ = self.update_brew_unattended('exit 0')
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_update_with_passwordless_sudo_lets_homebrew_use_it(self):
        self.cli('sudo', 'exit 0')
        p, calls, _ = self.update_brew_unattended('exit 0')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('upgrade --cask NO_SUDO=', calls)
        self.assertNotIn('NO_SUDO=1', '\n'.join(calls))

    def test_every_update_stage_runs_when_an_earlier_one_fails(self):
        home = self.path / 'home'
        (home / '.local/share/zinit/zinit.git').mkdir(parents=True)
        (self.path / '.git').mkdir()
        audit = self.path / 'audit'
        sync = self.path / 'sync.sh'
        sync.write_text('#!/bin/sh\nprintf "sync.sh %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\n')
        sync.chmod(0o755)
        self.cli('brew', 'printf "brew %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\nexit 1')
        for tool in ('git', 'zsh', 'uv'):
            self.cli(tool, f'printf "{tool} %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        self.env.update(HOME=str(home), DOTFILES_TEST_AUDIT=str(audit), XDG_DATA_HOME=str(home / '.local/share'))
        self.env.pop('DOTFILES_MISE_CANARY', None)  # not the canary: the Go stage has nothing to do
        p = subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', '--all'],
                           env=self.env, capture_output=True, text=True, timeout=60, start_new_session=True,
                           check=False)
        self.assertEqual(p.returncode, 1, p.stderr)
        steps = audit.read_text()
        self.assertIn('uv tool upgrade --all', steps)
        self.assertIn('zsh -ic zinit update --all --quiet', steps)
        self.assertIn('sync.sh sync', steps)
        self.assertIn('failed stages: brew\n', p.stderr)

    def update_uv(self, **env):
        """`dotfiles-update.sh --quiet --uv`, returning the run and its log."""
        p = subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', '--uv'],
                           env=dict(self.env, **env), capture_output=True, text=True, timeout=60,
                           start_new_session=True, check=False)
        log = (self.path / 'logs/update.log').read_text()
        return p, log

    def test_uv_stage_upgrades_every_tool_and_fails_when_uv_does(self):
        audit = self.path / 'uv-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        self.cli('uv', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\nexit "${DOTFILES_TEST_UV_EXIT:-0}"')
        p, log = self.update_uv()
        self.assertEqual(p.returncode, 0, p.stderr + log)
        self.assertEqual(p.stdout, '')
        self.assertEqual(audit.read_text(), 'tool upgrade --all\n')
        self.assertIn('uv tools update complete', log)
        p, log = self.update_uv(DOTFILES_TEST_UV_EXIT='2')
        self.assertEqual(p.returncode, 1)
        self.assertIn('uv tool upgrade --all failed', p.stderr)

    def test_uv_stage_without_uv_has_nothing_to_do(self):
        # No uv anywhere on PATH, as on a machine whose features never installed it.
        p, log = self.update_uv(PATH=os.pathsep.join([str(self.bin), '/usr/bin', '/bin']))
        self.assertEqual(p.returncode, 0, p.stderr + log)
        self.assertIn('uv is not installed, so there are no uv tools to update', log)

    def test_atuin_keeps_history_keys_after_fzf_loads(self):
        fzf = shutil.which('fzf')
        if not fzf:
            self.skipTest('fzf required')
        self.cli('atuin', "printf \"bindkey -M emacs '^R' atuin-search\\nbindkey -M emacs '^[[A' atuin-up-search\\n\"")
        code = cached_eval_helper() + 'source "$1"; eval "$("$2" --zsh)"; bindkey -M emacs "^R"; bindkey -M emacs "^[[A"'
        p = subprocess.run(['/bin/zsh', '-fc', code, 'test',
                            str(ZSH_DIR / '40-keybindings.zsh'), fzf],
                           env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('atuin-search', p.stdout)
        self.assertIn('atuin-up-search', p.stdout)

    def test_ssh_local_overrides_win(self):
        local = self.path / 'ssh.local'
        local.write_text('Host dotfiles-fixture\n ControlMaster no\n ControlPath none\n IdentitiesOnly no\n UseKeychain no\n')
        config = (FEATURES / 'ssh/home/.ssh/dotfiles.conf').read_text().replace('Include ~/.orbstack/ssh/config', '')
        config = config.replace('Include config.local', 'Include ' + str(local))
        file = self.path / 'ssh.config'
        file.write_text(config)
        p = subprocess.run(['/usr/bin/ssh', '-G', '-F', str(file), 'dotfiles-fixture'], capture_output=True, text=True,
                           check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('controlmaster false', p.stdout.replace('controlmaster no', 'controlmaster false'))
        self.assertIn('identitiesonly no', p.stdout)
        self.assertNotIn('controlpath /', p.stdout)

    def test_bootstrap_creates_no_commit_identity_or_backup_repository(self):
        for name in ('colorls',):
            (self.path / 'sync' / name).mkdir(parents=True)
        self.cli('git', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        audit = self.path / 'git-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        p = self.bash('SYNC_DIR="$1"; setup_sync_dir', str(self.path / 'sync'), source='install.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = audit.read_text() if audit.exists() else ''
        for forbidden in ('init', 'commit', 'user.email'):
            self.assertNotIn(forbidden, calls)
        self.assertFalse((self.path / 'sync' / 'mackup').exists())
