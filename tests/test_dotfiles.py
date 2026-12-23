import fcntl
import hashlib
import json
import os
import plistlib
import pty
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Final

import tomllib

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ROOT / 'features'
CLAUDE_PLUGINS = FEATURES / 'agents.claude.theme/plugins.json'
ZSH_DIR = FEATURES / 'shell.zsh/home/.config/zsh'


def install_shell(home, stubs):
    """The shell.env and shell.zsh features as `dotfiles apply` installs them:
    a link per tracked file, and the named entry-point stubs with the lines
    their manifests declare."""
    for feature in ('shell.env', 'shell.zsh'):
        root = FEATURES / feature / 'home'
        for source in root.rglob('*'):
            if source.is_file():
                target = home / source.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(source)
        manifest = tomllib.loads((FEATURES / feature / 'feature.toml').read_text())
        for stub in manifest['provides'].get('stub', []):
            if stub['path'] in stubs:
                (home / stub['path']).write_text(stub['line'] + '\n')


def cached_eval_helper():
    """_dotfiles_cached_eval exactly as 00-init.zsh defines it, without zinit."""
    source = (ZSH_DIR / '00-init.zsh').read_text()
    helper = source[source.index('_dotfiles_cached_eval() {'):]
    return helper[:helper.index('\n}\n') + 3]


# launchctl for tests: print, bootstrap, bootout, kickstart and list against
# $DOTFILES_TEST_LAUNCHD, with launchctl's exit statuses; every call is recorded.
LAUNCHCTL_STUB = r'''dir=${DOTFILES_TEST_LAUNCHD:?}
printf '%s\n' "$*" >> "$dir/.audit"
case $1 in
print) job=$dir/${2##*/}; [ -f "$job" ] || { echo "Could not find service" >&2; exit 113; }
       state="not running"; [ ! -e "$job.running" ] || state=running
       printf '%s = {\n\tstate = %s\n}\n' "$2" "$state" ;;
bootstrap) job=$dir/$(basename "$3" .plist)
       [ ! -f "$job" ] || { echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; }; cp "$3" "$job" ;;
bootout) job=$dir/${2##*/}; [ -f "$job" ] || { echo "Boot-out failed: 3: No such process" >&2; exit 3; }; rm "$job" ;;
kickstart) [ -f "$dir/${3##*/}" ] || exit 113 ;;
list) if [ -n "${2-}" ]; then
         [ -f "$dir/$2" ] || exit 113; [ ! -e "$dir/$2.running" ] || echo '{ "PID" = 42; }'
       else
         # Every loaded job: its PID, the exit status of its last run (LABEL.status) and its label.
         printf 'PID\tStatus\tLabel\n'
         for job in "$dir"/*; do
           case $job in *.running|*.status|"$dir/*") continue ;; esac
           pid=-; [ ! -e "$job.running" ] || pid=42
           status=0; [ ! -f "$job.status" ] || status=$(cat "$job.status")
           printf '%s\t%s\t%s\n' "$pid" "$status" "${job##*/}"
         done
       fi ;;
esac'''


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dotfiles-test-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.bin = self.path / 'bin'
        self.bin.mkdir()
        self.env = os.environ.copy()
        self.env.update(DOTFILES=str(ROOT), DOTFILES_DIR=str(self.path),
                        SYNC_DIR=str(self.path / 'sync'),
                        AWS_SHARED_CREDENTIALS_FILE=str(self.path / 'credentials'),
                        AWS_CONFIG_FILE=str(self.path / 'config'),
                        PATH=str(self.bin) + os.pathsep + self.env['PATH'],
                        XDG_CACHE_HOME=str(self.path / 'cache'),
                        XDG_CONFIG_HOME=str(self.path / 'config'),
                        TMPDIR=str(self.path),
                        PYTHONDONTWRITEBYTECODE='1')
        # Nor this computer's scratch base, whose claude-<uid> the Claude
        # launchers create and add to a session.
        self.env['CLAUDE_CODE_TMPDIR'] = str(self.path)
        # This machine's settings stay out: a client's machine exports them false.
        for name in ('DOTFILES_SYNC_PUBLISH', 'DOTFILES_SYNC_AUX_REPOS', 'DOTFILES_CLAUDE_REMOTE_CONTROL',
                     'DOTFILES_CODEX_REMOTE_CONTROL'):
            self.env.pop(name, None)
        # Nor a run's caches, when the suite runs inside a sync or update.
        self.env.pop('DOTFILES_RUN_CACHES', None)
        # Nor this computer's state: a script finds its own under the test's HOME.
        self.env.pop('XDG_STATE_HOME', None)
        # No test reaches the real sudo; one that needs root to be available stubs it again.
        self.cli('sudo', 'exit 1')
        # Nor the real launchd: a GUI domain kept as one file per loaded label,
        # holding the plist it was bootstrapped from. The engine and the scripts
        # both run this one.
        self.launchd = self.path / 'launchd'
        self.launchd.mkdir()
        self.cli('launchctl', LAUNCHCTL_STUB)
        self.env.update(DOTFILES_LAUNCHCTL=str(self.bin / 'launchctl'), DOTFILES_TEST_LAUNCHD=str(self.launchd))
        self.env.pop('XPC_SERVICE_NAME', None)
        # Nor this computer's drives: drive-exec sees none mounted, so its jobs start.
        self.env['DRIVE_EXEC_DRIVES'] = ''

    def launchctl_calls(self):
        audit = self.launchd / '.audit'
        return audit.read_text().splitlines() if audit.exists() else []

    def loaded(self, label, running=False):
        """launchd has LABEL loaded, as a run of dotfiles apply left it."""
        (self.launchd / label).write_text('plist')
        if running:
            (self.launchd / f'{label}.running').touch()

    def stub_engine(self, loads=(), unloads=()):
        """DOTFILES_BIN that records its arguments and, as apply would, loads
        LOADS and unloads UNLOADS in the stub launchd."""
        audit = self.path / 'engine-audit'
        code = f'printf "%s\\n" "$*" >> {audit}\n'
        code += ''.join(f'printf plist > "$DOTFILES_TEST_LAUNCHD/{label}"\n' for label in loads)
        code += ''.join(f'rm -f "$DOTFILES_TEST_LAUNCHD/{label}"\n' for label in unloads)
        self.cli('dotfiles', code)
        self.env['DOTFILES_BIN'] = str(self.bin / 'dotfiles')
        return lambda: audit.read_text().splitlines() if audit.exists() else []

    def cli(self, name, code):
        file = self.bin / name
        file.write_text('#!/bin/sh\n' + code + '\n')
        file.chmod(0o755)

    def stub_night_shift(self):
        """macos.night-shift builds its helper with this test's compiler, whose
        helper keeps Night Shift's temperature in a file, never this computer's."""
        self.cli('night-shift-cc', NIGHT_SHIFT_CC_STUB)
        self.env.update(NIGHT_SHIFT_CC=str(self.bin / 'night-shift-cc'),
                        NIGHT_SHIFT_TEST_STATE=str(self.path / 'night-shift-daemon'))

    def zsh(self, code, *args, input=None):
        return subprocess.run(['/bin/zsh', '-fc', 'source "$1"; shift; ' + code,
                               'test', str(ROOT / 'lib_sh/funcs.sh'), *args],
                              cwd=self.path, env=self.env, input=input,
                              capture_output=True, text=True, timeout=20, check=False)

    def bash(self, code, *args, source='sync.sh', timeout=20):
        """CODE in bash with SOURCE loaded, in a session of its own: without a
        terminal, as launchd and CI run the scripts, however the suite is started."""
        return subprocess.run(['/bin/bash', '-c', 'source "$1"; shift; ' + code,
                               'test', str(ROOT / source), *args],
                              cwd=self.path, env=self.env, capture_output=True,
                              text=True, timeout=timeout, start_new_session=True, check=False)


class Credentials(Fixture):
    def setUp(self):
        super().setUp()
        self.credentials = Path(self.env['AWS_SHARED_CREDENTIALS_FILE'])
        self.config = Path(self.env['AWS_CONFIG_FILE'])
        self.credentials.write_text('[other]\naws_access_key_id = EXAMPLE_OLD\n')
        self.credentials.chmod(0o600)
        self.env['DOTFILES_TEST_AWS'] = json.dumps({'Credentials': {
            'AccessKeyId': 'EXAMPLE_ACCESS', 'SecretAccessKey': 'EXAMPLE_SECRET',
            'SessionToken': 'EXAMPLE_TOKEN', 'Expiration': 'EXAMPLE_EXPIRATION'}})
        self.cli('aws', 'printf "%s\\n" "$DOTFILES_TEST_AWS"\nexit "${DOTFILES_TEST_AWS_EXIT:-0}"')

    def test_assume_preserves_other_profiles_and_private_mode(self):
        p = self.zsh('assume_role example-role example-session "review.prod"')
        self.assertEqual(p.returncode, 0, p.stderr)
        data = self.credentials.read_text()
        self.assertIn('[other]', data)
        self.assertIn('[review.prod]', data)
        self.assertEqual(stat.S_IMODE(self.credentials.stat().st_mode), 0o600)
        for value in ('EXAMPLE_ACCESS', 'EXAMPLE_SECRET', 'EXAMPLE_TOKEN'):
            self.assertNotIn(value, p.stdout + p.stderr)
        self.assertEqual([p.name for p in self.path.glob('.credentials.*') if p.name != '.credentials.lock'], [])

    def test_invalid_response_and_failed_aws_leave_file_unchanged(self):
        original = self.credentials.read_bytes()
        for response in ('{}', 'not json', '{"Credentials":null}',
                         '{"Credentials":{"AccessKeyId":"null"}}'):
            with self.subTest(response=response):
                self.env['DOTFILES_TEST_AWS'] = response
                p = self.zsh('assume_role role session review')
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(self.credentials.read_bytes(), original)
        self.env['DOTFILES_TEST_AWS_EXIT'] = '7'
        p = self.zsh('assume_role role session review')
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.credentials.read_bytes(), original)

    def test_concurrent_updates_keep_both_profiles(self):
        children = []
        for name in ('first', 'second'):
            children.append(subprocess.Popen(['/bin/zsh', '-fc',
                'source "$1"; assume_role role session "$2"', 'test',
                str(ROOT / 'lib_sh/funcs.sh'), name], cwd=self.path, env=self.env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        for child in children:
            _, error = child.communicate(timeout=20)
            self.assertEqual(child.returncode, 0, error)
        self.assertIn('[first]', self.credentials.read_text())
        self.assertIn('[second]', self.credentials.read_text())

    def test_symlink_is_preserved(self):
        real = self.path / 'real-credentials'
        self.credentials.rename(real)
        self.credentials.symlink_to(real)
        p = self.zsh('assume_role role session review')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.credentials.is_symlink())
        self.assertIn('[review]', real.read_text())
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o600)

    def test_rename_headers_and_default_profile(self):
        self.credentials.write_text('[old]\naws_access_key_id = EXAMPLE\n[other]\nx = keep\n')
        self.config.write_text('[profile old]\nregion = us-east-1\n')
        p = self.zsh('rename_aws_profile old default')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('[default]', self.credentials.read_text())
        self.assertIn('[default]', self.config.read_text())
        self.assertIn('[other]', self.credentials.read_text())
        p = self.zsh('rename_aws_profile default "new.prod"')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('[new.prod]', self.credentials.read_text())
        self.assertIn('[profile new.prod]', self.config.read_text())
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_rename_rejects_collisions_before_writing(self):
        self.config.write_text('[profile target]\nregion = us-east-1\n')
        before = (self.credentials.read_bytes(), self.config.read_bytes())
        p = self.zsh('rename_aws_profile other target')
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual((self.credentials.read_bytes(), self.config.read_bytes()), before)

    def test_rename_profile_present_in_only_one_file(self):
        p = self.zsh('rename_aws_profile other renamed')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('[renamed]', self.credentials.read_text())
        self.assertFalse(self.config.exists())

    def test_existing_section_without_final_newline_is_replaced(self):
        self.credentials.write_text('[review]')
        p = self.zsh('assume_role role session review')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.credentials.read_text().count('[review]'), 1)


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


@unittest.skipUnless(Path('/usr/bin/lockf').exists(), 'macOS lockf required')
class SyncLock(Fixture):
    """The sync lock sync.sh and dotfiles-update.sh share (lib_sh/sync-lock.sh)."""

    def setUp(self):
        super().setUp()
        (self.path / 'logs').mkdir()
        self.audit = self.path / 'audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(self.audit)

    def hold_lock(self):
        """A sync in progress: a process holding the lock until it is killed."""
        p = subprocess.Popen(['/bin/bash', '-c', 'source "$1"; acquire_lock; echo READY; read -r _',
                              'test', str(ROOT / 'sync.sh')], env=self.env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.communicate(timeout=5)))
        self.assertEqual(p.stdout.readline().strip(), 'READY')
        return p

    def update(self, *args, **env):
        return subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', *args],
                              env=dict(self.env, **env), capture_output=True, text=True,
                              timeout=60, start_new_session=True, check=False)

    def calls(self):
        return self.audit.read_text().splitlines() if self.audit.exists() else []

    def test_update_waits_for_a_sync_in_progress_then_gives_up_without_updating(self):
        self.cli('brew', 'printf "brew %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        holder = self.hold_lock()
        p = self.update('--brew', UPDATE_LOCK_WAIT='1')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('still held', p.stderr)
        self.assertIn('waiting up to 1s', (self.path / 'logs/update.log').read_text())
        self.assertEqual(self.calls(), [], 'no stage runs without the lock')
        holder.kill()
        holder.communicate(timeout=5)
        p = self.update('--brew')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('brew upgrade --formula', self.calls())

    def test_a_malformed_wait_is_refused(self):
        p = self.update('--brew', UPDATE_LOCK_WAIT='5m')
        self.assertEqual(p.returncode, 1)
        self.assertIn('whole number of seconds', p.stderr)

    def test_a_malformed_run_deadline_is_refused(self):
        self.cli('brew', 'printf "brew %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        p = self.update('--brew', UPDATE_RUN_TIMEOUT='4h')
        self.assertEqual(p.returncode, 1)
        self.assertIn("UPDATE_RUN_TIMEOUT must be a whole number of seconds, at least 1, not '4h'", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_an_update_that_hangs_is_stopped_at_its_deadline_and_frees_the_lock(self):
        child = self.path / 'child.pid'
        # Like a stage waiting on a prompt nobody sees under launchd.
        self.cli('brew', f'case "$*" in update) sleep 300 & echo $! > {child}; wait ;; esac')
        p = self.update('--brew', UPDATE_RUN_TIMEOUT='2')
        self.assertEqual(p.returncode, 124, p.stderr)
        self.assertIn('The update did not finish within 2s and was stopped with everything it started', p.stderr)
        pid = int(child.read_text())
        self.addCleanup(lambda: subprocess.run(['kill', str(pid)], capture_output=True, check=False))
        for _ in range(50):
            if subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode != 0:
                break
            time.sleep(0.1)
        self.assertNotEqual(subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode, 0,
                            'what the stage started is stopped with it')
        q = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=self.env,
                           capture_output=True, text=True, timeout=30, start_new_session=True, check=False)
        self.assertIn('lock is available', q.stdout)

    def test_the_updates_sync_uses_its_caches_and_the_update_removes_them(self):
        (self.path / '.git').mkdir()
        # The real sync, building the engine with a go that records the caches
        # it sees and every run cache directory there is meanwhile.
        self.cli('go', '''printf '%s\\n' "$DOTFILES_RUN_CACHES" "$GOCACHE" >> "$DOTFILES_TEST_AUDIT"
ls -d "$TMPDIR"/dotfiles-run-caches.* >> "$DOTFILES_TEST_AUDIT"
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
printf '#!/bin/sh\\n' > "$out" && chmod +x "$out"''')
        sync = self.path / 'sync.sh'
        sync.write_text(f'''#!/bin/sh
/bin/bash {ROOT / "sync.sh"} build || exit
[ -d "$DOTFILES_RUN_CACHES" ] && echo kept >> "$DOTFILES_TEST_AUDIT"
''')
        sync.chmod(0o755)
        for name in ('GOCACHE', 'GOMODCACHE', 'GOTMPDIR', 'DOTFILES_RUN_CACHES'):
            self.env.pop(name, None)
        p = self.update('--sync', DOTFILES_BIN=str(self.path / 'engine/dotfiles'))
        self.assertEqual(p.returncode, 0, p.stderr)
        run, gocache, *during, kept = self.calls()
        self.assertTrue(Path(run).name.startswith('dotfiles-run-caches.'), run)
        self.assertEqual(gocache, f'{run}/go-build')
        self.assertEqual(during, [run], 'sync makes no caches of its own')
        self.assertEqual(kept, 'kept', 'sync leaves the update\'s caches to the update')
        self.assertEqual(list(self.path.glob('dotfiles-run-caches.*')), [])

    def test_stopping_the_update_job_stops_its_stages_and_frees_the_lock(self):
        child = self.path / 'child.pid'
        self.cli('brew', f'case "$*" in update) sleep 300 & echo $! > {child}; wait ;; esac')
        p = subprocess.Popen(['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', '--brew'], env=self.env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        for _ in range(200):
            if child.exists() and child.read_text().strip():
                break
            time.sleep(0.1)
        # launchd stops a job by signalling its main process alone.
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 143)
        pid = int(child.read_text())
        self.addCleanup(lambda: subprocess.run(['kill', str(pid)], capture_output=True, check=False))
        self.assertNotEqual(subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode, 0,
                            'the stage is stopped before the update exits')
        q = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=self.env,
                           capture_output=True, text=True, timeout=30, start_new_session=True, check=False)
        self.assertIn('lock is available', q.stdout)
        self.assertEqual(list(self.path.glob('dotfiles-run-caches.*')), [], 'the stopped stages removed their caches')

    def test_no_sync_runs_while_the_update_upgrades_packages(self):
        # Mid-upgrade, brew starts a sync, as the 4-hourly job would.
        self.cli('brew', f'case "$*" in "upgrade --formula") /bin/bash {ROOT / "sync.sh"} check >> "$DOTFILES_TEST_AUDIT" 2>&1 ;; esac')
        p = self.update('--brew')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Another sync or update is already running', self.audit.read_text())

    def test_the_updates_own_sync_runs_inside_its_lock(self):
        (self.path / '.git').mkdir()
        sync = self.path / 'sync.sh'
        sync.write_text(f'#!/bin/sh\nexec /bin/bash {ROOT / "sync.sh"} check\n')
        sync.chmod(0o755)
        p = self.update('--sync')
        self.assertEqual(p.returncode, 0, p.stderr)
        log = (self.path / 'logs/sync.log').read_text()
        self.assertIn('Sync lock is available', log)
        self.assertNotIn('Another sync', log)

    def test_a_daemon_an_update_stage_starts_does_not_keep_the_lock(self):
        pidfile = self.path / 'daemon.pid'
        # Like a Homebrew service restarted by an upgrade: started by a stage, outliving the run.
        self.cli('brew', f'case "$*" in update) sleep 300 </dev/null >/dev/null 2>&1 & echo $! > {pidfile} ;; esac')
        self.addCleanup(lambda: pidfile.exists() and subprocess.run(['kill', pidfile.read_text().strip()], check=False))
        p = self.update('--brew')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(pidfile.exists(), 'the stage started its daemon')
        q = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=self.env,
                           capture_output=True, text=True, timeout=30, check=False)
        self.assertIn('lock is available', q.stdout, 'the daemon must not hold the sync lock')

    def test_an_unrelated_descriptor_9_is_not_taken_for_the_lock(self):
        self.hold_lock()
        p = self.bash('exec 9>/dev/null; sync_lock_take "$1" 0; echo "status $?"',
                      str(self.path / 'logs'), source='lib_sh/sync-lock.sh')
        self.assertIn('status 75', p.stdout, p.stderr)


class Sync(Fixture):
    def setUp(self):
        super().setUp()
        (self.path / 'logs').mkdir()
        # Never the developer's home: its machine.toml and overlays would
        # decide what these runs publish.
        (self.path / 'empty-home').mkdir()
        self.env['HOME'] = str(self.path / 'empty-home')

    @unittest.skipUnless(Path('/usr/bin/lockf').exists(), 'macOS lockf required')
    def test_kernel_lock_blocks_concurrency_and_recovers_after_crash(self):
        p = subprocess.Popen(['/bin/bash', '-c', 'source "$1"; acquire_lock; echo READY; read -r _',
                              'test', str(ROOT / 'sync.sh')], env=self.env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        self.assertEqual(p.stdout.readline().strip(), 'READY')
        args = ['/bin/bash', str(ROOT / 'sync.sh'), 'check']
        q = subprocess.run(args, env=self.env, capture_output=True, text=True, check=False)
        self.assertIn('Another sync', q.stdout)
        p.kill()
        p.communicate(timeout=5)
        q = subprocess.run(args, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertIn('lock is available', q.stdout)

    def test_a_daemon_a_step_starts_does_not_keep_the_lock(self):
        home = self.path / 'home'
        (home / '.config/dotfiles/generated').mkdir(parents=True)
        (home / '.config/dotfiles/generated/Brewfile').write_text('brew "git"\n')
        pidfile = self.path / 'daemon.pid'
        # Like `op daemon` or gpg-agent: started by a step, outliving the run.
        self.cli('brew', f'sleep 300 </dev/null >/dev/null 2>&1 &\necho $! > {pidfile}\nexit 0')
        self.addCleanup(lambda: pidfile.exists() and subprocess.run(['kill', pidfile.read_text().strip()], check=False))
        env = dict(self.env, HOME=str(home))
        p = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'brewfile'], env=env, capture_output=True, text=True,
                           timeout=30, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(pidfile.exists(), 'the step started its daemon')
        q = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=env, capture_output=True, text=True,
                           timeout=30, check=False)
        self.assertIn('lock is available', q.stdout, 'the daemon must not hold the sync lock')

    def test_real_git_operation_states_are_not_staged_or_committed(self):
        subprocess.run(['git', 'clone', '--shared', '--quiet', str(ROOT), str(self.path / 'repo')], check=True)
        repo = self.path / 'repo'
        original_index = (repo / '.git/index').read_bytes()
        for state in ('MERGE_HEAD', 'rebase-merge', 'CHERRY_PICK_HEAD', 'BISECT_LOG'):
            with self.subTest(state=state):
                marker = repo / '.git' / state
                marker.write_text('fixture')
                p = self.bash('sync_git_repo "$1"', str(repo))
                self.assertNotEqual(p.returncode, 0)
                self.assertIn('Git operation in progress', p.stdout)
                self.assertEqual((repo / '.git/index').read_bytes(), original_index)
                marker.unlink()

    def test_sync_only_installs_missing_packages_without_upgrade(self):
        audit = self.path / 'brew-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        home = self.path / 'home'
        generated = home / '.config/dotfiles/generated'
        generated.mkdir(parents=True)
        (generated / 'Brewfile').write_text('brew "example"\n')
        self.env['HOME'] = str(home)
        self.cli('brew', 'printf "%s AUTO_UPDATE=%s\\n" "$*" "$HOMEBREW_NO_AUTO_UPDATE" >> "$DOTFILES_TEST_AUDIT"\ncase "$*" in *check*) exit 1;; esac')
        p = self.bash('sync_brewfile')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('install --no-upgrade', audit.read_text())
        self.assertIn('AUTO_UPDATE=1', audit.read_text())

    def brewfile_with_root_entries(self):
        home = self.path / 'home'
        generated = home / '.config/dotfiles/generated'
        generated.mkdir(parents=True)
        (generated / 'Brewfile').write_text('cask "karabiner-elements" # tool.karabiner\ncask "slack" # brew.apps\n'
                                            'cask "alfred" # brew.apps\n'
                                            'mas "Keynote", id: 361285480 # brew.mas\n'
                                            'mas "Parallels Desktop", id: 1085114709 # brew.mas\n')
        audit = self.path / 'brew-audit'
        self.env.update(HOME=str(home), DOTFILES_TEST_AUDIT=str(audit))
        info = json.dumps({'formulae': [], 'casks': [
            {'token': 'karabiner-elements', 'full_token': 'karabiner-elements',
             'artifacts': [{'uninstall': [{'script': {'sudo': True}}]}, {'pkg': ['Karabiner-Elements.pkg']}]},
            {'token': 'slack', 'full_token': 'slack',
             'artifacts': [{'uninstall': [{'delete': ['/x'], 'sudo': True}]}, {'app': ['Slack.app']}]}]})
        self.cli('brew', f'''case "$*" in
  "bundle check"*) exit 1 ;;
  "bundle list --cask"*) printf 'karabiner-elements\\nslack\\nalfred\\n' ;;
  "list --cask -1") echo alfred ;;
  "info --json=v2 --cask karabiner-elements slack") echo '{info}' ;;
  "bundle install"*) printf 'install CASK_SKIP=%s MAS_SKIP=%s NO_SUDO=%s\\n' "$HOMEBREW_BUNDLE_CASK_SKIP" "$HOMEBREW_BUNDLE_MAS_SKIP" "${{HOMEBREW_NO_SUDO:-}}" >> "$DOTFILES_TEST_AUDIT" ;;
  *) echo "unexpected brew $*" >&2; exit 2 ;;
esac''')
        self.cli('mas', 'printf "361285480  Keynote  (16.0)\\n"')
        return audit

    def test_unattended_sync_leaves_root_installs_for_a_terminal(self):
        audit = self.brewfile_with_root_entries()
        p = subprocess.run(['/bin/bash', '-c', 'source "$1"; sync_brewfile', 'test', str(ROOT / 'sync.sh')],
                           cwd=self.path, env=self.env, capture_output=True, text=True, timeout=30,
                           start_new_session=True, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(audit.read_text(), 'install CASK_SKIP=karabiner-elements MAS_SKIP=1085114709 NO_SUDO=1\n',
                         'a cask that needs root only to uninstall still installs; an installed app is not skipped')
        self.assertIn('WARN: Left cask karabiner-elements, mas Parallels Desktop (1085114709) for a terminal', p.stdout)
        self.assertIn('run: brew bundle install --file=', p.stdout)

    def test_sync_with_passwordless_sudo_installs_everything(self):
        audit = self.brewfile_with_root_entries()
        self.cli('sudo', 'exit 0')
        p = subprocess.run(['/bin/bash', '-c', 'source "$1"; sync_brewfile', 'test', str(ROOT / 'sync.sh')],
                           cwd=self.path, env=self.env, capture_output=True, text=True, timeout=30,
                           start_new_session=True, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(audit.read_text(), 'install CASK_SKIP= MAS_SKIP= NO_SUDO=\n')
        self.assertNotIn('WARN', p.stdout)

    def test_sync_installs_mise_tools_only_when_some_are_missing(self):
        audit = self.path / 'mise-audit'
        home = self.path / 'home'
        home.mkdir()
        self.env.update(HOME=str(home), DOTFILES_TEST_AUDIT=str(audit))
        self.cli('mise', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\n'
                 'case "$*" in *"ls --missing"*) printf "%s" "${MISE_MISSING:-}" ;; esac')
        p = self.bash('sync_mise_tools')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn('install', audit.read_text())
        self.env['MISE_MISSING'] = 'go  1.27.5 (missing)'
        p = self.bash('sync_mise_tools')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'-C {home} install --yes', audit.read_text())

    def claude_code_fixture(self, name, enabled=True, installed=False, installer=None):
        """A home for sync_claude_code: an engine reporting agents.claude as
        ENABLED, a curl that serves INSTALLER (by default one that installs a
        stand-in claude), and the stand-in already there when INSTALLED."""
        home = self.path / name
        home.mkdir()
        if installed:
            (home / '.local/bin').mkdir(parents=True)
            (home / '.local/bin/claude').write_text('#!/bin/sh\n')
            (home / '.local/bin/claude').chmod(0o755)
        audit = self.path / f'{name}-curl'
        status = {'features': [{'id': 'agents.claude', 'enabled': enabled, 'source': 'profile:dev'},
                               {'id': 'agents.codex', 'enabled': True, 'source': 'profile:dev'}]}
        self.cli('dotfiles', f"printf '%s\\n' '{json.dumps(status)}'")
        self.cli('curl', 'out=; url=\n'
                 'while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift ;; -*) ;; *) url=$1 ;; esac; shift; done\n'
                 'printf "%s\\n" "$url" >> "$DOTFILES_TEST_AUDIT"\n'
                 'printf "%s\\n" "$DOTFILES_TEST_INSTALLER" > "$out"')
        installer = installer or ('mkdir -p "$HOME/.local/bin" && printf "#!/bin/sh\\n" > "$HOME/.local/bin/claude"'
                                  ' && chmod +x "$HOME/.local/bin/claude"')
        self.env.update(HOME=str(home), DOTFILES_BIN=str(self.bin / 'dotfiles'), DOTFILES_TEST_AUDIT=str(audit),
                        DOTFILES_TEST_INSTALLER=installer)
        return home, lambda: audit.read_text().splitlines() if audit.exists() else []

    def test_claude_code_is_installed_natively_only_where_wanted_and_missing(self):
        url = 'https://claude.ai/install.sh'
        cases = [
            ('missing', {}, 0, [url], True),
            ('installed', {'installed': True}, 0, [], True),
            ('not-wanted', {'enabled': False}, 0, [], False),
            ('installer-fails', {'installer': 'exit 3'}, 1, [url], False),
        ]
        for name, kwargs, code, fetched, claude_after in cases:
            with self.subTest(name):
                home, curl_calls = self.claude_code_fixture(name, **kwargs)
                p = self.bash('sync_claude_code')
                self.assertEqual(p.returncode, code, p.stdout + p.stderr)
                self.assertEqual(curl_calls(), fetched)
                self.assertEqual((home / '.local/bin/claude').exists(), claude_after)
                if code:
                    self.assertIn('the Claude Code installer failed (exit 3)', p.stdout)
        self.assertEqual(list(self.path.glob('claude-install.*')), [], 'the downloaded installer is removed')

    def test_a_stalled_claude_code_installer_is_stopped_at_its_deadline(self):
        child = self.path / 'child.pid'
        self.claude_code_fixture('stalled', installer=f'sleep 300 & echo $! > {child}; wait')
        self.env['CLAUDE_CODE_INSTALL_TIMEOUT'] = '2'
        p = self.bash('sync_claude_code')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('did not finish within 2s and was stopped', p.stdout)
        pid = int(child.read_text())
        self.addCleanup(lambda: subprocess.run(['kill', str(pid)], capture_output=True, check=False))
        time.sleep(0.5)
        self.assertNotEqual(subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode, 0,
                            'what the installer started is stopped with it')

    def github_mcp_home(self, name):
        """A home for sync_github_mcp, with the agent-mcp launcher it registers,
        and a function returning the agent CLI calls made from it."""
        home = self.path / name
        (home / '.local/bin').mkdir(parents=True)
        launcher = home / '.local/bin/agent-mcp'
        launcher.write_text('#!/bin/sh\n')
        launcher.chmod(0o755)
        audit = self.path / f'{name}-audit'
        self.env.update(HOME=str(home), HOMEBREW_PREFIX=str(self.path / 'no-homebrew'),
                        DOTFILES_TEST_AUDIT=str(audit))
        self.env.pop('CLAUDE_CONFIG_DIR', None)
        return home, lambda: audit.read_text().splitlines() if audit.exists() else []

    def agent_cli(self, home, name, code=''):
        """A stand-in agent CLI that records its arguments. It goes in HOME's
        ~/.local/bin, which sync_github_mcp puts ahead of Homebrew's, so no test
        reaches a real claude or codex."""
        file = home / '.local/bin' / name
        file.write_text(f'#!/bin/sh\nprintf "{name} %s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\n{code}\n')
        file.chmod(0o755)

    def test_github_mcp_is_registered_only_with_the_clients_missing_it(self):
        for case in ('missing', 'managed', 'custom'):
            with self.subTest(case):
                home, calls = self.github_mcp_home(case)
                launcher = str(home / '.local/bin/agent-mcp')
                servers = {
                    'missing': [],
                    'managed': [{'name': 'github', 'transport': {'command': launcher, 'args': ['github']}}],
                    'custom': [{'name': 'github', 'transport': {'command': '/elsewhere/mcp', 'args': []}}],
                }[case]
                self.agent_cli(home, 'claude')
                self.agent_cli(home, 'codex', f'''case "$*" in "mcp list --json") printf '%s' '{json.dumps(servers)}' ;; esac''')
                p = self.bash('sync_github_mcp')
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                server = json.dumps({'type': 'http', 'url': 'https://api.githubcopilot.com/mcp/',
                                     'headers': {'X-MCP-Readonly': 'true'},
                                     'headersHelper': str(home / '.claude/mcp/github-headers.sh')},
                                    separators=(',', ':'))
                expected = [f'claude mcp add-json --scope user github {server}', 'codex mcp list --json']
                if case == 'missing':
                    expected.append(f'codex mcp add github -- {launcher} github')
                self.assertEqual(calls(), expected)
                if case == 'custom':
                    self.assertIn('keeping the existing Codex user MCP server named github', p.stdout)

    def test_a_hung_agent_cli_is_stopped_at_its_deadline(self):
        home, calls = self.github_mcp_home('hung')
        child = self.path / 'child.pid'
        self.agent_cli(home, 'claude')
        # Like a launch stuck in the loader while Homebrew replaces the binary.
        self.agent_cli(home, 'codex', f'sleep 300 & echo $! > {child}; wait')
        self.env['SYNC_AGENT_CLI_TIMEOUT'] = '2'
        p = self.bash('sync_github_mcp')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('codex mcp list did not answer within 2s and was stopped', p.stderr)
        self.assertEqual(calls()[1], 'codex mcp list --json')
        self.assertTrue(calls()[0].startswith('claude mcp add-json'), 'claude registers before codex hangs')
        pid = int(child.read_text())
        self.addCleanup(lambda: subprocess.run(['kill', str(pid)], capture_output=True, check=False))
        time.sleep(0.5)
        self.assertNotEqual(subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode, 0,
                            'what the CLI started is stopped with it')

    def hanging_curl(self):
        """A curl that never returns, so a sync hangs at its first step, the
        connectivity check; the file it returns gets the pid of its child."""
        child = self.path / 'child.pid'
        self.cli('curl', f'sleep 300 & echo $! > {child}; wait')
        return child

    def assert_stopped(self, child):
        pid = int(child.read_text())
        self.addCleanup(lambda: subprocess.run(['kill', str(pid)], capture_output=True, check=False))
        # A supervisor stopped by a signal stops its group at its next poll, within a second.
        for _ in range(50):
            if subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode != 0:
                break
            time.sleep(0.1)
        self.assertNotEqual(subprocess.run(['kill', '-0', str(pid)], capture_output=True, check=False).returncode, 0,
                            'what the step started is stopped with it')

    def assert_stopped_and_unlocked(self, child):
        self.assert_stopped(child)
        q = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=self.env,
                           capture_output=True, text=True, timeout=30, check=False)
        self.assertIn('lock is available', q.stdout)

    def test_a_build_that_hangs_is_stopped_at_its_deadline(self):
        child = self.path / 'child.pid'
        # Like Go waiting on a macOS privacy prompt that nobody sees under launchd.
        self.cli('go', f'sleep 300 & echo $! > {child}; wait')
        engine = self.path / 'engine/dotfiles'
        self.env.update(DOTFILES_BIN=str(engine), SYNC_BUILD_TIMEOUT='2')
        p = self.bash('build_engine')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('go build did not finish within 2s and was stopped', p.stdout)
        self.assertIn(f'Building {engine} failed', p.stdout)
        self.assertFalse(Path(f'{engine}.tmp').exists())
        self.assert_stopped(child)

    def test_a_run_that_hangs_is_stopped_at_its_deadline_and_frees_the_lock(self):
        child = self.hanging_curl()
        p = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'sync'], env=dict(self.env, SYNC_RUN_TIMEOUT='2'),
                           capture_output=True, text=True, timeout=60, start_new_session=True, check=False)
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        self.assertIn('the run did not finish within 2s and was stopped with everything it started', p.stdout)
        self.assert_stopped_and_unlocked(child)

    def test_stopping_a_run_stops_what_it_started(self):
        # launchd stops a job by signalling its main process, and kill(1) a
        # process group; the run is in a group of its own either way.
        for target in ('process', 'group'):
            with self.subTest(target):
                child = self.hanging_curl()
                p = subprocess.Popen(['/bin/bash', str(ROOT / 'sync.sh'), 'sync'], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self.addCleanup(lambda p=p: p.poll() is None and p.kill())
                for _ in range(200):
                    if child.exists() and child.read_text().strip():
                        break
                    time.sleep(0.1)
                if target == 'process':
                    p.send_signal(signal.SIGTERM)
                else:
                    os.killpg(p.pid, signal.SIGTERM)
                self.assertEqual(p.wait(timeout=30), 143)
                self.assert_stopped_and_unlocked(child)
                child.unlink()

    def test_a_deadline_stops_what_a_deadline_nested_in_it_started(self):
        child = self.path / 'child.pid'
        # The inner step ignores TERM, and its own deadline is far off.
        p = self.bash(f'run_with_deadline 2 run_with_deadline 300 /bin/sh -c \'trap "" TERM; echo $$ > {child}; '
                      f'while :; do sleep 1; done\'', source='lib_sh/deadline.sh', timeout=60)
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        self.assert_stopped(child)

    def test_a_malformed_deadline_is_refused(self):
        for name in ('SYNC_RUN_TIMEOUT', 'SYNC_AGENT_CLI_TIMEOUT', 'SYNC_BUILD_TIMEOUT', 'CLAUDE_CODE_INSTALL_TIMEOUT'):
            with self.subTest(name):
                p = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=dict(self.env, **{name: '2h'}),
                                   capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(p.returncode, 1)
                self.assertIn(f"{name} must be a whole number of seconds, at least 1, not '2h'", p.stdout)

    def test_a_step_in_a_terminal_can_read_it_past_its_deadline(self):
        # sudo asks for a password on the terminal, which stops a reader in a
        # background group; the person at it answers after the deadline.
        code = ('source "$1"; run_with_deadline 1 /bin/bash -c \'IFS= read -r x </dev/tty; echo "read:$x"\'; '
                'echo "status:$?"; set -m; { has_terminal && echo background:yes || echo background:no; } & wait')
        pid, fd = pty.fork()
        if pid == 0:
            os.execve('/bin/bash', ['/bin/bash', '-c', code, 'test', str(ROOT / 'lib_sh/deadline.sh')], self.env)
        output, answered, start = b'', False, time.monotonic()
        while time.monotonic() - start < 15:
            if not answered and time.monotonic() - start > 2:
                os.write(fd, b'secret\n')
                answered = True
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
        os.close(fd)
        _, status = os.waitpid(pid, 0)
        text = output.decode().replace('\r', '')
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, text)
        self.assertIn('read:secret\nstatus:0', text)
        self.assertIn('background:no', text, 'a run started with & keeps its deadlines')

    def go_recording_caches(self):
        """A go that, like Go, writes to its caches and leaves its module cache
        read-only, then makes the -o output; the file it returns lists the
        GOCACHE, GOMODCACHE, GOTMPDIR, MISE_CACHE_DIR, UV_CACHE_DIR and
        DOTFILES_RUN_CACHES it ran with."""
        audit = self.path / 'go-caches'
        self.cli('go', f'''printf '%s\\n' "$GOCACHE" "$GOMODCACHE" "$GOTMPDIR" "$MISE_CACHE_DIR" "$UV_CACHE_DIR" "$DOTFILES_RUN_CACHES" > {audit}
mkdir -p "$GOCACHE/00" "$GOMODCACHE/example.com/m@v1.0.0" || exit 1
touch "$GOCACHE/00/entry" "$GOMODCACHE/example.com/m@v1.0.0/go.mod" || exit 1
chmod -R a-w "$GOMODCACHE"
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
printf '#!/bin/sh\\n' > "$out" && chmod +x "$out"''')
        for name in ('GOCACHE', 'GOMODCACHE', 'GOTMPDIR', 'MISE_CACHE_DIR', 'UV_CACHE_DIR', 'DOTFILES_RUN_CACHES'):
            self.env.pop(name, None)
        self.env['DOTFILES_BIN'] = str(self.path / 'engine/dotfiles')
        return audit

    def sync_build(self):
        return subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'build'], env=self.env,
                              capture_output=True, text=True, timeout=60, start_new_session=True, check=False)

    def test_a_run_gives_go_mise_and_uv_caches_of_its_own_and_removes_them(self):
        audit = self.go_recording_caches()
        p = self.sync_build()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        caches = audit.read_text().splitlines()
        run = Path(caches[5])
        self.assertEqual(run.parent, self.path, 'under TMPDIR, on the internal disk')
        self.assertTrue(run.name.startswith('dotfiles-run-caches.'), run)
        self.assertEqual(caches[:5], [str(run / name) for name in ('go-build', 'go-mod', 'go-tmp', 'mise', 'uv')])
        self.assertFalse(run.exists(), 'the run removes its caches, read-only modules included')
        self.assertTrue((self.path / 'engine/dotfiles').exists())

    def test_a_run_keeps_the_caches_its_environment_names(self):
        audit = self.go_recording_caches()
        mine = self.path / 'mine'
        self.env['GOCACHE'] = str(mine)
        p = self.sync_build()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        caches = audit.read_text().splitlines()
        self.assertEqual(caches[0], str(mine))
        self.assertEqual(caches[1], str(Path(caches[5]) / 'go-mod'), 'the others are still the run\'s own')
        self.assertTrue((mine / '00/entry').exists(), 'a cache the environment named stays')

    def run_caches_prefix(self, logs):
        """The name lib_sh/run-caches.sh gives the runs under the lock in LOGS."""
        st = os.stat(logs)
        return f'dotfiles-run-caches.{st.st_dev}-{st.st_ino}'

    def test_a_run_removes_the_caches_a_stopped_run_left(self):
        left = self.path / f'{self.run_caches_prefix(self.path / "logs")}.left'
        (left / 'go-mod/example.com/m@v1.0.0').mkdir(parents=True)
        (left / 'go-mod/example.com/m@v1.0.0/go.mod').touch()
        subprocess.run(['chmod', '-R', 'a-w', str(left / 'go-mod')], check=True)
        p = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=self.env,
                           capture_output=True, text=True, timeout=30, start_new_session=True, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(list(self.path.glob('dotfiles-run-caches.*')), [])

    def test_a_run_leaves_another_checkouts_caches(self):
        # Another checkout's run, in progress under its own lock.
        other = self.path / 'other/logs'
        other.mkdir(parents=True)
        p = self.bash('run_caches_open "$1" && echo "$DOTFILES_RUN_CACHES"', str(other), source='lib_sh/run-caches.sh')
        theirs = Path(p.stdout.strip())
        self.assertTrue(theirs.is_dir(), p.stdout + p.stderr)
        q = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'check'], env=self.env,
                           capture_output=True, text=True, timeout=30, start_new_session=True, check=False)
        self.assertEqual(q.returncode, 0, q.stdout + q.stderr)
        self.assertTrue(theirs.is_dir())

    @unittest.skipUnless(shutil.which('go'), 'Go required to build the engine')
    def test_the_engine_builds_when_go_env_puts_the_caches_where_the_job_cannot_write(self):
        # Like `go env -w GOCACHE=/Volumes/<drive>/...` on a drive a LaunchAgent cannot read.
        modules = go_caches()['GOMODCACHE']
        # Not TMPDIR itself: Go ignores a go.mod at the temporary directory's root.
        repo = self.path / 'repo'
        (repo / 'logs').mkdir(parents=True)
        copy_engine_sources(repo)
        self.env['DOTFILES_DIR'] = str(repo)
        drive = self.path / 'drive'
        drive.mkdir(mode=0o500)
        self.addCleanup(drive.chmod, 0o700)
        goenv = Path(self.env['HOME']) / 'Library/Application Support/go/env'
        goenv.parent.mkdir(parents=True)
        goenv.write_text(f'GOCACHE={drive}/go-build\nGOTMPDIR={drive}/tmp\n')
        for name in ('GOCACHE', 'GOTMPDIR', 'GOENV', 'GOFLAGS', 'DOTFILES_RUN_CACHES'):
            self.env.pop(name, None)
        # The machine's module cache, named in the environment, saves a download.
        self.env.update(GOMODCACHE=modules, DOTFILES_BIN=str(self.path / 'engine/dotfiles'))
        p = self.sync_build()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.path / 'engine/dotfiles').exists())
        self.assertEqual(list(drive.iterdir()), [])

    def test_sync_converges_the_telemetry_collector_and_reports_failure(self):
        audit = self.path / 'otel-audit'
        self.env['DOTFILES_TEST_AUDIT'] = str(audit)
        # DOTFILES_DIR is the fixture, so its bin/ is the checkout's bin/.
        self.cli('otel-agent', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"\nexit "${OTEL_EXIT:-0}"')
        p = self.bash('sync_otel_agent')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(audit.read_text(), 'converge\n')
        self.env['OTEL_EXIT'] = '78'
        p = self.bash('sync_otel_agent')
        self.assertEqual(p.returncode, 1)
        self.assertIn('telemetry collector did not converge', p.stdout)

    def test_sync_never_runs_mackup(self):
        audit = self.path / 'mackup-audit'
        home = self.path / 'home'
        home.mkdir()
        self.env.update(HOME=str(home), DOTFILES_TEST_AUDIT=str(audit))
        self.cli('mackup', 'printf "%s\\n" "$*" >> "$DOTFILES_TEST_AUDIT"')
        self.cli('curl', 'exit 0')
        self.cli('brew', 'exit 0')
        for command in ('sync', 'all'):
            subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), command], cwd=self.path, env=self.env,
                           capture_output=True, text=True, timeout=60, check=False)
        self.assertFalse(audit.exists())
        p = subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'mackup'], cwd=self.path, env=self.env,
                           capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn('Usage', p.stdout)
        self.assertNotIn('mackup', p.stdout)

    def mock_sync(self, failure=''):
        (self.path / '.git').mkdir()
        (self.path / '.git/index').touch()
        self.env['DOTFILES_TEST_FAILURE'] = failure
        self.env['DOTFILES_TEST_AUDIT'] = str(self.path / 'git-audit')
        return self.bash(MOCK_GIT + '\nsync_git_repo "$DOTFILES_DIR"')

    def test_signing_failure_stops_publication(self):
        p = self.mock_sync('commit')
        self.assertNotEqual(p.returncode, 0)
        audit = (self.path / 'git-audit').read_text()
        self.assertIn('git commit -S ', audit)
        self.assertNotIn('git push ', audit)

    def test_secret_scan_failure_stops_commit_and_push(self):
        p = self.mock_sync('scan')
        self.assertNotEqual(p.returncode, 0)
        audit = (self.path / 'git-audit').read_text()
        self.assertNotIn('git commit ', audit)
        self.assertNotIn('git push ', audit)

    def test_merge_failure_aborts_and_never_pushes(self):
        p = self.mock_sync('merge')
        self.assertNotEqual(p.returncode, 0)
        audit = (self.path / 'git-audit').read_text()
        self.assertIn('git merge --abort', audit)
        self.assertNotIn('git push ', audit)

    def test_local_verification_failure_stops_publication(self):
        p = self.mock_sync('verify')
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn('git push ', (self.path / 'git-audit').read_text())

    def test_trailing_slash_does_not_bypass_secret_scan(self):
        self.env['DOTFILES_DIR'] = str(self.path) + '/'
        p = self.mock_sync('scan')
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn('git push ', (self.path / 'git-audit').read_text())

    def test_signed_publication_checks_github_verification(self):
        p = self.mock_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        audit = (self.path / 'git-audit').read_text()
        self.assertIn('git add -u -- . ', audit)
        self.assertNotIn('git add -A', audit)
        self.assertIn('git commit -S ', audit)
        self.assertIn('git verify-commit ', audit)
        self.assertIn('git merge --no-edit --gpg-sign', audit)
        # The commit that was checked, by name: HEAD may have moved since.
        self.assertIn('git verify-commit fixture-new', audit)
        self.assertIn('git push origin fixture-new:refs/heads/master', audit)
        self.assertNotIn('git push origin HEAD', audit)
        self.assertIn('gh api repos/example/dotfiles/commits/fixture-new', audit)

    def test_github_bad_email_is_reported_as_failure(self):
        p = self.mock_sync('github')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('bad_email', p.stdout)
        self.assertIn('user.email', p.stdout)


def age(path, minutes=120):
    then = time.time() - minutes * 60
    os.utime(path, (then, then))


class SignedRepo(Fixture):
    """A real repository that signs with a throwaway SSH key."""

    def setUp(self):
        super().setUp()
        (self.path / 'logs').mkdir()
        home = self.path / 'home'
        home.mkdir()
        self.env.update(HOME=str(home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        self.env.pop('SYNC_QUIET_MINUTES', None)
        key = self.path / 'signing'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'fixture', '-f', str(key)],
                       check=True, env=self.env)
        signers = self.path / 'allowed_signers'
        signers.write_text('fixture@example.com ' + (self.path / 'signing.pub').read_text())
        self.signing = {'user.name': 'Fixture', 'user.email': 'fixture@example.com',
                        'user.signingkey': str(key), 'gpg.format': 'ssh', 'gpg.program': '/usr/bin/true',
                        'gpg.ssh.allowedSignersFile': str(signers), 'commit.gpgsign': 'true'}
        # This machine installs what the fixture's key signed.
        self.trusted = home / '.config/dotfiles/trusted-signers'
        self.trusted.parent.mkdir(parents=True)
        self.trusted.write_text(self.fingerprint(key) + '\n')
        self.repo = self.path / 'repo'
        subprocess.run(['git', 'init', '-q', '-b', 'master', str(self.repo)], check=True, env=self.env)
        self.configure_signing(self.repo)
        (self.repo / 'sub').mkdir()
        for name in ('tracked', 'sub/app.local'):
            (self.repo / name).write_text('one\n')
        self.git('add', 'tracked', 'sub/app.local')
        self.git('commit', '-q', '-m', 'initial')

    def configure_signing(self, repo):
        for name, value in self.signing.items():
            subprocess.run(['git', '-C', str(repo), 'config', name, value], check=True, env=self.env)

    def fingerprint(self, key):
        """The fingerprint of the SSH key pair at KEY, as Git names it."""
        listed = subprocess.run(['ssh-keygen', '-lf', f'{key}.pub'], check=True, env=self.env,
                                capture_output=True, text=True).stdout
        return listed.split()[1]

    def key(self, name):
        """Another SSH key, NAME's, which this machine does not list until a test does."""
        key = self.path / name
        if not key.exists():
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', name, '-f', str(key)],
                           check=True, env=self.env)
        return key

    def stranger(self):
        """An SSH key this machine does not trust."""
        return self.key('stranger')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def edit(self, name, minutes_ago=120):
        (self.repo / name).write_text('two\n')
        if minutes_ago:
            age(self.repo / name, minutes_ago)



class SyncGit(SignedRepo):
    """sync_git_repo publishing tracked edits."""

    def sync(self):
        return self.bash('sync_git_repo "$1"', str(self.repo))

    def test_publishes_tracked_edits_and_never_new_files(self):
        self.edit('tracked')
        self.edit('sub/app.local')
        (self.repo / 'new-file').write_text('dropped here by a tool\n')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(self.git('log', '-1', '--format=%B'), r'\Aauto: sync \d{4}-\d{2}-\d{2} \d{2}:\d{2}\n+\Z',
                         'the message names no machine')
        self.assertEqual(self.git('show', '--name-only', '--format=', 'HEAD').split(), ['tracked'])
        self.assertIn('?? new-file', self.git('status', '--porcelain'))
        self.assertIn('1 untracked file', p.stdout)

    def test_staged_work_is_left_for_its_author(self):
        remote = self.path / 'upstream.git'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'master', str(remote)], env=self.env, check=True)
        self.git('remote', 'add', 'origin', str(remote))
        self.git('push', '-qu', 'origin', 'master')
        head = self.git('rev-parse', 'HEAD')
        self.edit('new-file')
        self.git('add', 'new-file')
        self.edit('tracked')
        self.git('add', 'tracked')
        (self.repo / 'tracked').write_text('still editing\n')
        age(self.repo / 'tracked')
        staged = self.git('diff', '--cached')
        unstaged = self.git('diff')
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git('diff', '--cached'), staged)
        self.assertEqual(self.git('diff'), unstaged)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertTrue(self.git('ls-remote', 'origin', 'refs/heads/master').startswith(head.strip() + '\t'))

    def test_intent_to_add_is_left_for_its_author(self):
        self.edit('draft')
        self.git('add', '-N', 'draft')
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git('status', '--porcelain'), ' A draft\n')

    def test_scan_uses_a_reserved_index_and_failure_can_be_retried(self):
        self.edit('tracked')
        self.edit('draft')
        result = self.bash('''scan_dotfiles() {
            (unset GIT_INDEX_FILE; git add draft) && return 2
            git diff --cached --name-only
            return 1
        }
        sync_git_repo "$1"''', str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('index.lock', result.stderr)
        self.assertIn('tracked', result.stdout)
        self.assertEqual(self.git('diff', '--cached'), '')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'initial\n')
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git('show', '--pretty=format:', '--name-only', 'HEAD').strip(), 'tracked')

    def test_recent_edit_is_left_for_a_later_run(self):
        self.edit('tracked', minutes_ago=0)
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('changed in the last 30 minutes', p.stdout)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'initial\n')

    def test_index_lock_is_left_for_a_later_run(self):
        self.edit('tracked')
        (self.repo / '.git/index.lock').write_text('')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('index lock', p.stdout)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'initial\n')


class SyncOverlays(SignedRepo):
    """sync_overlays: the overlays the engine names are synced before apply."""

    def setUp(self):
        super().setUp()
        origin = self.path / 'overlay.git'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'master', str(origin)], check=True, env=self.env)
        self.git('remote', 'add', 'origin', str(origin))
        self.git('push', '-q', '-u', 'origin', 'master')
        self.origin = origin
        machine = Path(self.env['HOME']) / '.config/dotfiles/machine.toml'
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text('overlays = ["repo", "missing"]\nprofiles = ["base"]\n')
        self.missing = self.path / 'missing'
        engine_calls = self.stub_engine()
        self.cli('dotfiles', f'printf "%s\\n" "$*" >> {self.path / "engine-audit"}\n'
                             f'[ "$1" = overlays ] && printf "%s\\n%s\\n" {self.repo} {self.missing}\nexit 0')
        self.engine_calls = engine_calls

    def test_listed_overlays_publish_and_a_missing_one_is_reported(self):
        self.edit('tracked')
        p = self.bash('sync_overlays')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.engine_calls(), [f'overlays --machine {self.env["HOME"]}/.config/dotfiles/machine.toml'])
        pushed = subprocess.run(['git', '--git-dir', str(self.origin), 'log', '-1', '--format=%s'],
                                env=self.env, capture_output=True, text=True, check=True).stdout
        self.assertTrue(pushed.startswith('auto: sync'), "the overlay's tracked edit is published to its own remote")
        self.assertIn(f'lists overlay missing, which is not cloned at {self.missing}', p.stdout)

    def test_a_machine_without_a_manifest_has_no_overlays(self):
        (Path(self.env['HOME']) / '.config/dotfiles/machine.toml').unlink()
        p = self.bash('sync_overlays')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.engine_calls(), [])


class ReceivingRepo(SignedRepo):
    """A signed repository with an origin that another clone publishes to."""

    def setUp(self):
        super().setUp()
        origin = self.path / 'origin.git'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'master', str(origin)], check=True, env=self.env)
        self.git('remote', 'add', 'origin', str(origin))
        self.git('push', '-q', '-u', 'origin', 'master')
        self.other = self.path / 'other'
        subprocess.run(['git', 'clone', '-q', str(origin), str(self.other)], check=True, env=self.env)
        self.configure_signing(self.other)

    def upstream_commit(self, name, signer='fixture'):
        """Another machine publishes NAME, a new file, signed with the key this machine
        trusts, with one it does not ('stranger'), or unsigned (None)."""
        (self.other / name).parent.mkdir(parents=True, exist_ok=True)
        (self.other / name).write_text('upstream\n')
        signing = {'fixture': [], 'stranger': ['-c', f'user.signingkey={self.stranger()}'],
                   None: ['-c', 'commit.gpgsign=false']}[signer]
        for args in (['add', name],
                     ['-c', 'user.name=Other', '-c', 'user.email=other@example.com', *signing,
                      'commit', '-q', '-m', 'upstream ' + name],
                     ['push', '-q', 'origin', 'master']):
            subprocess.run(['git', '-C', str(self.other), *args], check=True, env=self.env)
        return subprocess.run(['git', '-C', str(self.other), 'rev-parse', 'HEAD'], env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def origin_head(self):
        return self.git('ls-remote', 'origin', 'refs/heads/master').split()[0] + '\n'


class SyncWithoutIdentity(ReceivingRepo):
    """sync_git_repo on a repository that cannot sign: it receives, and publishes nothing."""

    def sync(self):
        return self.bash('sync_git_repo "$1"', str(self.repo))

    def test_fast_forwards_to_what_brings_the_identity(self):
        upstream = self.upstream_commit('identity')
        self.git('config', '--unset', 'user.email')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('receiving only', p.stdout)
        self.assertEqual(self.git('rev-parse', 'HEAD'), upstream)

    def test_local_edits_wait_for_the_identity_and_fail_the_run(self):
        upstream = self.upstream_commit('identity')
        self.edit('tracked')
        self.git('config', '--unset', 'user.signingkey')
        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('committing them needs a signing identity', p.stdout)
        self.assertEqual(self.git('rev-parse', 'HEAD'), upstream, 'what does not touch the edit still arrives')
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=no'), ' M tracked\n')

    def test_a_diverged_branch_is_left_as_it_is(self):
        self.upstream_commit('identity')
        (self.repo / 'local').write_text('local\n')
        self.git('add', 'local')
        self.git('commit', '-q', '-m', 'local')
        before = self.git('rev-parse', 'HEAD')
        self.git('config', '--unset', 'user.email')
        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('cannot fast-forward', p.stdout)
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        self.assertEqual(self.git('status', '--porcelain'), '')


class SyncWithoutPublishing(ReceivingRepo):
    """sync.publish = false: the dotfiles checkout receives, whatever identity it has."""

    def setUp(self):
        super().setUp()
        self.env['DOTFILES_SYNC_PUBLISH'] = 'false'

    def sync(self):
        return self.bash('DOTFILES_DIR=$(cd "$1" && pwd -P); sync_git_repo "$DOTFILES_DIR"', str(self.repo))

    def test_fast_forwards_with_an_identity(self):
        upstream = self.upstream_commit('incoming')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('publishes nothing from this machine (sync.publish is false); receiving only', p.stdout)
        self.assertNotIn('signing identity', p.stdout, 'the setting decides, not the identity')
        self.assertEqual(self.git('rev-parse', 'HEAD'), upstream)

    def test_local_edits_stay_and_fail_the_run(self):
        upstream = self.upstream_commit('incoming')
        self.edit('tracked')
        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('committing them needs sync.publish on this machine', p.stdout)
        self.assertEqual(self.git('rev-parse', 'HEAD'), upstream, 'nothing was committed')
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=no'), ' M tracked\n')
        self.assertEqual(self.origin_head(), upstream, 'nothing was pushed')

    def test_the_value_apply_generated_counts(self):
        del self.env['DOTFILES_SYNC_PUBLISH']
        generated = Path(self.env['HOME']) / '.config/dotfiles/generated'
        generated.mkdir(parents=True)
        (generated / 'env.sh').write_text("export DOTFILES_SYNC_PUBLISH='false'\n")
        self.edit('tracked')
        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('needs sync.publish on this machine', p.stdout)

    def test_other_repositories_still_publish(self):
        self.edit('tracked')
        p = self.bash('sync_git_repo "$1"', str(self.repo))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('receiving only', p.stdout)
        self.assertEqual(self.origin_head(), self.git('rev-parse', 'HEAD'), 'an auxiliary repository published')


class AuxiliaryRepos(Fixture):
    """sync_auxiliary_repos over SYNC_DIR, and sync.aux_repos leaving it alone."""

    def setUp(self):
        super().setUp()
        (self.path / 'logs').mkdir()
        (Path(self.env['SYNC_DIR']) / 'backup/.git').mkdir(parents=True)
        self.env['HOME'] = str(self.path / 'home')  # no generated env.sh

    def sync(self, **env):
        self.env.update(env)
        return self.bash('sync_git_repo() { echo "synced ${1##*/}"; }; sync_auxiliary_repos')

    def test_every_repository_syncs_by_default(self):
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('synced backup', p.stdout)

    def test_the_setting_leaves_them_alone(self):
        p = self.sync(DOTFILES_SYNC_AUX_REPOS='false')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('synced', p.stdout)
        self.assertIn('Not syncing', p.stdout)
        self.assertIn('sync.aux_repos is false on this machine', p.stdout)


class PrivateNames(SignedRepo):
    """The public checkout names nothing an overlay's denylist.txt keeps private."""

    def setUp(self):
        super().setUp()
        overlay = self.path / 'overlays/personal'
        overlay.mkdir(parents=True)
        (overlay / 'denylist.txt').write_text('# private repositories\nsecret-repo\n\nclient-org  # a client\n')
        machine = Path(self.env['HOME']) / '.config/dotfiles/machine.toml'
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text('overlays = ["personal"]\nprofiles = ["base"]\n')
        self.cli('dotfiles', f'[ "$1" = overlays ] && echo {overlay} && echo {self.path / "overlays/unlisted"}\nexit 0')
        self.env['DOTFILES_BIN'] = str(self.bin / 'dotfiles')

    def check(self):
        return subprocess.run([str(ROOT / 'bin/check-private-names'), str(self.repo)], env=self.env,
                              capture_output=True, text=True, timeout=20, check=False)

    def test_a_tracked_line_with_a_listed_name_fails(self):
        self.assertEqual(self.check().returncode, 0, 'a clean tree passes')
        (self.repo / 'tracked').write_text('see Client-Org/infra\nsecret-repository is fine\n')
        p = self.check()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('tracked:1:see Client-Org/infra', p.stdout)
        self.assertNotIn('secret-repository', p.stdout, 'names match whole words only')

    def test_sync_publishes_nothing_that_names_one(self):
        self.env['DOTFILES_DIR'] = str(self.repo)
        (self.repo / 'logs').mkdir()
        if not shutil.which('gitleaks'):
            self.skipTest('gitleaks required by the publish scan')
        self.edit('tracked')
        (self.repo / 'tracked').write_text('moved to secret-repo\n')
        age(self.repo / 'tracked', 120)
        p = self.bash('sync_dotfiles')
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('name what an overlay keeps private', p.stdout)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'initial\n')


class WholeSync(ReceivingRepo):
    """`sync.sh sync` as the LaunchAgent starts it, in a dotfiles checkout of its
    own with a stand-in engine, network and package managers."""

    def setUp(self):
        super().setUp()
        (self.repo / 'logs').mkdir()
        # Not enrolled with a cluster: nothing for the collector to do.
        (self.repo / 'bin').mkdir()
        (self.repo / 'bin/otel-agent').write_text('#!/bin/sh\nexit 0\n')
        (self.repo / 'bin/otel-agent').chmod(0o755)
        self.git('add', 'bin/otel-agent')
        self.git('commit', '-q', '-m', 'collector')
        self.git('push', '-q', 'origin', 'master')
        subprocess.run(['git', '-C', str(self.other), 'pull', '-q'], check=True, env=self.env)
        self.engine_calls = self.stub_engine()
        machine = Path(self.env['HOME']) / '.config/dotfiles/machine.toml'
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text('profiles = ["base"]\n')
        self.env['DOTFILES_DIR'] = str(self.repo)
        for tool in ('gitleaks', 'curl', 'brew', 'mise'):
            self.cli(tool, 'exit 0')
        self.apply = f'apply --repo {self.repo.resolve()}'

    def run_sync(self, **env):
        return subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'sync'], cwd=self.path, env=dict(self.env, **env),
                              capture_output=True, text=True, timeout=120, start_new_session=True, check=False)


class SyncDefaultBranch(WholeSync):
    """A checkout apply reads syncs only on its remote's default branch."""

    def on_a_pushed_branch(self):
        self.git('switch', '-q', '-c', 'feature')
        self.git('push', '-q', '-u', 'origin', 'feature')

    def remote_branches(self):
        return self.git('ls-remote', '--heads', 'origin')

    def test_the_default_branch_syncs_and_applies(self):
        upstream = self.upstream_commit('incoming')
        self.edit('tracked')
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.git('rev-parse', 'HEAD^2'), upstream)
        self.assertEqual(self.origin_head(), self.git('rev-parse', 'HEAD'))
        self.assertIn(self.apply, self.engine_calls())

    def test_another_branch_is_left_alone_and_nothing_is_applied(self):
        self.on_a_pushed_branch()
        self.upstream_commit('incoming')
        self.edit('tracked')
        head, remote, edits = self.git('rev-parse', 'HEAD'), self.remote_branches(), self.git('diff')
        p = self.run_sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('repo is on branch feature, and sync follows only master', p.stdout)
        self.assertIn(f'git -C {self.repo.resolve()} switch master', p.stdout)
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD'), 'feature\n')
        self.assertEqual((self.git('rev-parse', 'HEAD'), self.remote_branches(), self.git('diff')),
                         (head, remote, edits), 'the branch, the remote and the edits are as they were')
        self.assertNotIn(self.apply, self.engine_calls(), 'nothing is applied')
        self.assertIn("Not applying this machine's features: repo is not on its default branch", p.stdout)

    def test_a_detached_head_is_left_alone(self):
        self.git('switch', '-q', '--detach')
        p = self.run_sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('repo is on no branch (a detached HEAD), and sync follows only master', p.stdout)
        self.assertNotIn(self.apply, self.engine_calls())

    def test_an_overlay_on_another_branch_stops_the_apply_too(self):
        overlay = self.path / 'overlays/personal'
        subprocess.run(['git', 'clone', '-q', str(self.path / 'origin.git'), str(overlay)], check=True, env=self.env)
        self.configure_signing(overlay)
        subprocess.run(['git', '-C', str(overlay), 'switch', '-q', '-c', 'feature'], check=True, env=self.env)
        self.cli('dotfiles', f'printf "%s\\n" "$*" >> {self.path / "engine-audit"}\n'
                             f'[ "$1" = overlays ] && echo {overlay}\nexit 0')
        p = self.run_sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('personal is on branch feature, and sync follows only master', p.stdout)
        self.assertNotIn(self.apply, self.engine_calls())

    def test_other_repositories_sync_the_branch_they_are_on(self):
        self.env['DOTFILES_DIR'] = str(self.path)
        self.on_a_pushed_branch()
        self.edit('tracked')
        p = self.bash('sync_git_repo "$1" true', str(self.repo))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(self.git('rev-parse', 'HEAD').strip() + '\trefs/heads/feature', self.remote_branches())


class SyncPublishedRange(ReceivingRepo):
    """sync_dotfiles checks the commits it is about to push, and pushes those."""

    def setUp(self):
        super().setUp()
        overlay = self.path / 'overlays/personal'
        overlay.mkdir(parents=True)
        (overlay / 'denylist.txt').write_text('secret-repo\n')
        machine = Path(self.env['HOME']) / '.config/dotfiles/machine.toml'
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text('overlays = ["personal"]\nprofiles = ["base"]\n')
        self.cli('dotfiles', f'[ "$1" = overlays ] && echo {overlay}\nexit 0')
        (self.repo / 'logs').mkdir()
        self.scans = self.path / 'scans'
        self.env.update(DOTFILES_BIN=str(self.bin / 'dotfiles'), DOTFILES_DIR=str(self.repo),
                        FIXTURE_SCANS=str(self.scans), FIXTURE_REPO=str(self.repo), FIXTURE_OTHER=str(self.other))
        # The secret scan passes, records the range it was given, and runs
        # FIXTURE_DURING_SCAN on its first call: what happens while a run checks.
        self.cli('gitleaks', r'''for arg in "$@"; do case $arg in --log-opts=*) range=${arg#--log-opts=} ;; esac; done
[ -n "${range:-}" ] || exit 0
first=true; [ ! -e "$FIXTURE_SCANS" ] || first=false
printf "%s\n" "$range" >> "$FIXTURE_SCANS"
if $first && [ -n "${FIXTURE_DURING_SCAN:-}" ]; then eval "$FIXTURE_DURING_SCAN" >/dev/null 2>&1 || exit 3; fi''')

    def sync(self):
        # No waiting between a refused push and its retry.
        return self.bash('sleep() { :; }; sync_dotfiles')

    def commit(self, text, message):
        (self.repo / 'tracked').write_text(text)
        self.git('commit', '-q', '-am', message)
        return self.git('rev-parse', 'HEAD')

    def test_a_name_in_a_commit_a_later_one_removes_is_not_published(self):
        published = self.origin_head()
        named = self.commit('moved to secret-repo\n', 'note where it moved').strip()
        self.commit('moved\n', 'drop the note')
        p = self.sync()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('Outgoing commits name what an overlay keeps private', p.stdout)
        self.assertIn(f'{named}:tracked:1:moved to secret-repo', p.stdout)
        self.assertEqual(self.origin_head(), published, 'nothing was pushed')

    def test_a_name_in_a_commit_message_is_not_published(self):
        published = self.origin_head()
        named = self.commit('moved\n', 'tidy\n\nIt lives in Secret-Repo now.').strip()
        p = self.sync()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f'{named}:message:3:It lives in Secret-Repo now.', p.stdout)
        self.assertEqual(self.origin_head(), published, 'nothing was pushed')

    def test_the_remote_receives_the_commit_that_was_checked(self):
        published = self.origin_head().strip()
        checked = self.commit('two\n', 'an edit')
        self.env['FIXTURE_DURING_SCAN'] = 'git -C "$FIXTURE_REPO" commit -q --allow-empty -m "made during the scan"'
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.scans.read_text(), f'{published}..{checked}')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'made during the scan\n')
        self.assertEqual(self.origin_head(), checked, 'the commit made during the scan waits for a run that checks it')

    def test_a_retried_push_checks_what_it_fetched(self):
        published = self.origin_head().strip()
        first = self.commit('two\n', 'an edit').strip()
        self.env['FIXTURE_DURING_SCAN'] = (
            'cd "$FIXTURE_OTHER" && echo upstream > arrived && git add arrived && '
            'git commit -q -m "arrived during the scan" && git push -q origin master')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        arrived = subprocess.run(['git', '-C', str(self.other), 'rev-parse', 'HEAD'], env=self.env, check=True,
                                 capture_output=True, text=True).stdout.strip()
        merged = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.scans.read_text().split(), [f'{published}..{first}', f'{arrived}..{merged.strip()}'])
        self.assertEqual(self.git('rev-list', '--parents', '-1', 'HEAD').split()[1:], [first, arrived])
        self.assertEqual(self.origin_head(), merged)


MISE_PIN = 'features/tool.mise/home/.config/mise/conf.d/dotfiles.toml'


class GoPin(SignedRepo):
    """dotfiles-update.sh --go moving the Go pin to its minor's newest patch."""

    def setUp(self):
        super().setUp()
        self.pin = self.repo / MISE_PIN
        self.pin.parent.mkdir(parents=True)
        self.pin.write_text((ROOT / MISE_PIN).read_text().replace(self.current_pin(ROOT / MISE_PIN), '1.27.4'))
        self.git('add', MISE_PIN)
        self.git('commit', '-q', '-m', 'pin')
        origin = self.path / 'origin.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(self.repo), str(origin)], check=True, env=self.env)
        self.git('remote', 'add', 'origin', str(origin))
        self.git('fetch', '-q', 'origin')
        self.git('branch', '-q', '--set-upstream-to=origin/master')
        self.audit = self.path / 'mise-audit'
        self.env.update(DOTFILES_DIR=str(self.repo), DOTFILES_TEST_AUDIT=str(self.audit),
                        DOTFILES_MISE_CANARY='canary-host', MISE_LATEST='1.27.5', MISE_GO_VERSION='1.27.5')
        self.cli('scutil', 'printf "%s\\n" "${FIXTURE_HOST:-canary-host}"')
        # latest prints MISE_LATEST; install records its arguments; exec runs
        # `go version` as the Go release MISE_GO_VERSION.
        self.cli('mise', r'''printf "%s\n" "$*" >> "$DOTFILES_TEST_AUDIT"
case "$1" in
  latest) printf "%s\n" "$MISE_LATEST" ;;
  install) exit "${MISE_INSTALL_EXIT:-0}" ;;
  exec) printf "go version go%s darwin/arm64\n" "$MISE_GO_VERSION" ;;
esac''')

    @staticmethod
    def current_pin(path):
        return re.search(r'^go = "([0-9.]+)"$', path.read_text(), re.MULTILINE).group(1)

    def update(self):
        return subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-update.sh'), '--quiet', '--go'],
                              env=self.env, capture_output=True, text=True, timeout=30, check=False)

    def test_moves_to_the_newest_patch_and_commits_it_signed(self):
        p = self.update()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.current_pin(self.pin), '1.27.5')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'mise: pin Go 1.27.5\n')
        self.assertEqual(self.git('show', '--name-only', '--format=', 'HEAD').split(), [MISE_PIN])
        self.git('verify-commit', 'HEAD')
        calls = self.audit.read_text()
        self.assertIn('latest go@1.27', calls)
        self.assertIn('install --yes go@1.27.5', calls)

    def test_changes_nothing_off_the_canary_or_when_already_newest(self):
        for env in ({'FIXTURE_HOST': 'other-host'}, {'DOTFILES_MISE_CANARY': ''}, {'MISE_LATEST': '1.27.4'}):
            with self.subTest(env=env):
                saved = {k: self.env.get(k) for k in env}
                self.env.update(env)
                p = self.update()
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.current_pin(self.pin), '1.27.4')
                self.assertEqual(self.git('log', '-1', '--format=%s'), 'pin\n')
                for k, v in saved.items():
                    if v is None:
                        self.env.pop(k, None)
                    else:
                        self.env[k] = v
        self.assertNotIn('install', self.audit.read_text())

    def test_reads_the_canary_from_the_generated_settings(self):
        del self.env['DOTFILES_MISE_CANARY']
        generated = Path(self.env['HOME']) / '.config/dotfiles/generated'
        generated.mkdir(parents=True)
        (generated / 'env.sh').write_text(
            "[ -n \"${DOTFILES_MISE_CANARY:-}\" ] || DOTFILES_MISE_CANARY='canary-host'; export DOTFILES_MISE_CANARY\n")
        p = self.update()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.current_pin(self.pin), '1.27.5')

    def test_leaves_an_edited_pin_file_alone(self):
        self.pin.write_text(self.pin.read_text() + '# a local note\n')
        p = self.update()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('uncommitted edits', (self.repo / 'logs/update.log').read_text())
        self.assertEqual(self.current_pin(self.pin), '1.27.4')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'pin\n')

    def test_a_release_that_does_not_install_or_run_keeps_the_pin(self):
        for env in ({'MISE_INSTALL_EXIT': '3'}, {'MISE_GO_VERSION': '1.27.4'}):
            with self.subTest(env=env):
                self.env.update(env)
                p = self.update()
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(self.current_pin(self.pin), '1.27.4')
                self.assertEqual(self.git('log', '-1', '--format=%s'), 'pin\n')
                self.env.pop('MISE_INSTALL_EXIT', None)
                self.env['MISE_GO_VERSION'] = '1.27.5'

    def test_a_commit_that_fails_restores_the_pin(self):
        self.git('config', 'user.signingkey', str(self.path / 'no-such-key'))
        p = self.update()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.current_pin(self.pin), '1.27.4')
        self.assertEqual(self.git('status', '--porcelain', '--', MISE_PIN), '')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'pin\n')


# A stand-in for an upstream checkout's engine: `check` and `apply` record
# their arguments, and `check` exits with CHECK_EXIT.
FAKE_ENGINE = """package main

import (
	"os"
	"strings"
)

const checkExit = CHECK_EXIT

func main() {
	args := []byte(strings.Join(os.Args[1:], "\\n"))
	switch os.Args[1] {
	case "check":
		os.WriteFile(os.Getenv("DOTFILES_TEST_CHECKED"), args, 0o644)
		os.Exit(checkExit)
	case "apply":
		os.WriteFile(os.Getenv("DOTFILES_TEST_APPLIED"), args, 0o644)
	}
}
"""


@unittest.skipUnless(shutil.which('go'), 'Go required to build the upstream engine')
class SyncFeaturesLayout(SignedRepo):
    """The run that first pulls the features layout: gated on a machine manifest and on the
    upstream engine building and planning it, then applied in the same run."""

    def setUp(self):
        super().setUp()
        self.origin = self.path / 'origin.git'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'master', str(self.origin)], check=True, env=self.env)
        self.git('remote', 'add', 'origin', str(self.origin))
        self.git('push', '-q', '-u', 'origin', 'master')
        (self.repo / 'logs').mkdir()
        self.machine = Path(self.env['HOME']) / '.config/dotfiles/machine.toml'
        self.applied = self.path / 'applied'
        self.checked = self.path / 'checked'
        self.engine = self.path / 'engine/dotfiles'
        gocache = subprocess.run(['go', 'env', 'GOCACHE'], capture_output=True, text=True, check=True).stdout.strip()
        self.env.pop('XDG_CONFIG_HOME', None)
        self.env.update(DOTFILES_DIR=str(self.repo),
                        DOTFILES_BIN=str(self.engine), DOTFILES_TEST_APPLIED=str(self.applied),
                        DOTFILES_TEST_CHECKED=str(self.checked), GOCACHE=gocache)

    def publish_upstream(self, check_exit=0, engine=FAKE_ENGINE):
        """Upstream gains the features layout and its engine; this machine has not pulled it yet."""
        files = {'features/shell.env/feature.toml': 'id = "shell.env"\n', 'profiles/base.toml': '',
                 'profiles/dev.toml': '', 'go.mod': 'module example.invalid/engine\n\ngo 1.21\n',
                 'cmd/dotfiles/main.go': engine.replace('CHECK_EXIT', str(check_exit))}
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git('add', *files)
        self.git('commit', '-q', '-m', 'features layout')
        self.git('push', '-q', 'origin', 'master')
        self.git('reset', '-q', '--hard', 'HEAD~1')
        self.upstream = self.git('rev-parse', 'origin/master').strip()

    def write_machine(self):
        self.machine.parent.mkdir(parents=True, exist_ok=True)
        self.machine.write_text('profiles = ["base"]\n')

    def run_sync(self):
        return self.bash('sync_dotfiles; s=$?; apply_features || s=1; exit $s')

    def assert_not_merged(self, p):
        self.assertNotEqual(p.returncode, 0)
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.upstream)
        self.assertFalse(self.applied.exists())

    def test_without_a_machine_manifest_nothing_is_merged_or_applied(self):
        self.publish_upstream()
        p = self.run_sync()
        self.assert_not_merged(p)
        self.assertIn('has no ' + str(self.machine), p.stdout)
        self.assertIn('available: base dev', p.stdout)
        self.assertFalse(self.checked.exists())

    def test_with_a_machine_manifest_the_same_run_merges_and_applies(self):
        self.publish_upstream()
        self.write_machine()
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.upstream)
        checked = self.checked.read_text().split('\n')
        self.assertEqual((checked[0], checked[1], checked[3], checked[4]), ('check', '--repo', '--machine', str(self.machine)))
        self.assertFalse(Path(checked[2]).exists(), 'the upstream tree is removed after the check')
        self.assertEqual(self.applied.read_text().split(), ['apply', '--repo', str(self.repo.resolve())])
        self.assertIn('Building ' + str(self.engine), p.stdout, 'the merged engine is built for the apply')

    def test_an_upstream_engine_that_cannot_plan_this_machine_is_not_merged(self):
        self.publish_upstream(check_exit=2)
        self.write_machine()
        p = self.run_sync()
        self.assert_not_merged(p)
        self.assertIn('cannot plan', p.stdout)

    def test_an_upstream_engine_that_does_not_build_is_not_merged(self):
        self.publish_upstream(engine=FAKE_ENGINE.replace('func main() {', 'func main() { undefined()'))
        self.write_machine()
        p = self.run_sync()
        self.assert_not_merged(p)
        self.assertIn('does not build', p.stdout)
        self.assertFalse(self.checked.exists())


# A stand-in engine for a sync's checkouts: `overlays` names the first LISTED
# paths in DOTFILES_TEST_OVERLAYS, and `check` fails as the real engine does
# while the first of them, read from --overlay-dir as the real engine reads
# it, does not define the feature machine.toml enables.
CHECKOUTS_ENGINE = """package main

import (
	"os"
	"path/filepath"
	"strings"
)

const overlays = LISTED

func main() {
	listed := strings.Fields(os.Getenv("DOTFILES_TEST_OVERLAYS"))[:overlays]
	switch os.Args[1] {
	case "overlays":
		os.Stdout.WriteString(strings.Join(listed, "\\n") + "\\n")
	case "check":
		first := listed[0]
		for i, arg := range os.Args[:len(os.Args)-1] {
			if arg == "--overlay-dir" {
				first = filepath.Join(os.Args[i+1], filepath.Base(listed[0]))
			}
		}
		if _, err := os.Stat(first + "/features/personal.tool/feature.toml"); err != nil {
			os.Stderr.WriteString("dotfiles: feature resolution failed: machine enables unknown feature \\"personal.tool\\"\\n")
			os.Exit(2)
		}
	}
}
"""


class SyncTrustedSigners(WholeSync):
    """A checkout apply reads takes only what a key this machine trusts signed, on the path
    that publishes and on the one that only receives, and nothing reads a commit before
    that is known: no engine is built from it and no manifest is planned with it."""

    PATHS = (('publishing', {}), ('receiving', {'DOTFILES_SYNC_PUBLISH': 'false'}))

    def setUp(self):
        super().setUp()
        # Go, building the engine a commit brings: the stand-in one.
        self.builds = self.path / 'go-audit'
        self.cli('go', f'printf "%s\\n" "$*" >> {self.builds}\n'
                       'while [ $# -gt 0 ]; do [ "$1" != -o ] || cp "$DOTFILES_BIN" "$2"; shift; done')

    def planned(self):
        return [call for call in self.engine_calls() if call.startswith('check ')]

    def refused(self, why, signer='fixture', upstream=None):
        """A commit that brings an engine, UPSTREAM or a new one SIGNER signed, is left
        where it is, unread, and the machine keeps converging on what it has."""
        before = self.git('rev-parse', 'HEAD')
        upstream = upstream or self.upstream_commit('features/pkg/feature.toml', signer)
        for path, env in self.PATHS:
            with self.subTest(path):
                p = self.run_sync(**env)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn(f'ERROR: repo stays at its current commit: origin/master ({upstream[:12]}) {why}; '
                              'skipping merge and push\n', p.stdout)
                self.assertEqual(self.git('rev-parse', 'HEAD'), before)
                self.assertEqual(self.git('status', '--porcelain', '--untracked-files=no'), '')
                self.assertFalse(self.builds.exists(), 'no engine was built from it')
                self.assertEqual(self.planned(), [], 'no manifest was planned with it')
                self.assertIn(self.apply, self.engine_calls())

    def test_a_commit_a_trusted_key_signed_is_planned_and_merged(self):
        for number, (path, env) in enumerate(self.PATHS, 1):
            with self.subTest(path):
                upstream = self.upstream_commit(f'features/pkg{number}/feature.toml')
                p = self.run_sync(**env)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(self.git('rev-parse', 'HEAD'), upstream)
                self.assertEqual(len(self.builds.read_text().splitlines()), number, 'its engine was built')
                self.assertEqual(len(self.planned()), number, 'and planned this machine')

    def test_an_unsigned_commit_is_refused_before_anything_reads_it(self):
        self.refused('is not signed', signer=None)

    def test_a_commit_signed_with_a_key_this_machine_does_not_list_is_refused(self):
        stranger = self.fingerprint(self.stranger())
        self.refused(f'is signed with {stranger}, a key {self.trusted} does not list', signer='stranger')

    def test_a_machine_without_the_list_installs_nothing_new(self):
        self.trusted.unlink()
        self.refused(f'cannot be trusted: this machine has no {self.trusted}, the list of the keys whose commits it installs')

    def test_a_list_that_names_no_key_trusts_none(self):
        self.trusted.write_text('# nobody yet\n\n')
        self.refused(f'cannot be trusted: {self.trusted} lists no key')

    def test_a_list_with_a_line_that_is_no_fingerprint_trusts_none(self):
        """Read past the slip, the list would trust fewer keys than it says, and never say so."""
        self.trusted.write_text(self.trusted.read_text() + '0123456789ABCDEF\n')
        self.refused(f"cannot be trusted: {self.trusted} line 2 holds '0123456789ABCDEF', which is not a key's "
                     "fingerprint: 40 hex digits, or an SSH key's SHA256:... (gpg --fingerprint, ssh-keygen -lf)")

    def test_the_list_cannot_be_a_file_a_commit_could_change(self):
        """Linked into the checkout, the list would be whatever the next commit says."""
        tracked = self.repo / 'tracked'
        tracked.write_text(self.trusted.read_text())
        self.git('commit', '-q', '-am', 'a list in the checkout')
        self.git('push', '-q', 'origin', 'master')
        subprocess.run(['git', '-C', str(self.other), 'pull', '-q'], check=True, env=self.env)
        self.trusted.unlink()
        self.trusted.symlink_to(tracked)
        self.refused(f"cannot be trusted: {self.trusted} is a link, and the list of trusted keys has to be a file of this machine's own")

    def merged_on_the_host(self, name, slip_in=False):
        """Another machine's signed branch NAME, merged into master on the host, which signs
        the merge; with SLIP_IN, the merge also changes a file of its own."""
        host = self.key('host')
        self.trusted.write_text(f'{self.fingerprint(self.path / "signing")}\n{self.fingerprint(host)} merges\n')
        git = lambda *args: subprocess.run(['git', '-C', str(self.other), *args], check=True, env=self.env,
                                           capture_output=True, text=True).stdout
        git('checkout', '-q', '-b', name)
        (self.other / 'features' / name).mkdir(parents=True)
        (self.other / 'features' / name / 'feature.toml').write_text('upstream\n')
        git('add', 'features')
        git('commit', '-q', '-m', name)
        git('checkout', '-q', 'master')
        git('-c', f'user.signingkey={host}', 'merge', '-q', '-S', '--no-ff', '-m', f'Merge pull request from {name}', name)
        if slip_in:
            (self.other / 'tracked').write_text('by whoever holds the account\n')
            git('-c', f'user.signingkey={host}', 'commit', '-q', '-a', '--amend', '--no-edit')
        git('push', '-q', 'origin', 'master')
        return git('rev-parse', 'HEAD')

    def test_a_pull_request_merged_on_the_host_is_planned_and_merged(self):
        upstream = self.merged_on_the_host('pkg')
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.git('rev-parse', 'HEAD'), upstream)
        self.assertEqual(len(self.planned()), 1)

    def test_a_merge_on_the_host_that_holds_changes_of_its_own_is_refused(self):
        upstream = self.merged_on_the_host('pkg', slip_in=True)
        self.refused(f'is a merge signed with a key {self.trusted} trusts for merges only, '
                     'and is not the plain merge of the two commits it joins', upstream=upstream)

    def test_nothing_is_published_past_a_commit_that_is_refused(self):
        before = self.git('rev-parse', 'HEAD')
        upstream = self.upstream_commit('incoming', signer=None)
        self.edit('tracked')
        p = self.run_sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.git('rev-parse', 'HEAD~1'), before, 'the edit was committed here, on what the checkout had')
        self.assertEqual(self.git('show', '--name-only', '--format=', 'HEAD'), 'tracked\n')
        self.assertEqual(self.origin_head(), upstream, 'and waits: nothing was pushed')

    def test_a_machine_with_nothing_to_receive_needs_no_list(self):
        """The list decides what comes in; a machine that is up to date still publishes its own edits."""
        self.trusted.unlink()
        self.edit('tracked')
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.origin_head(), self.git('rev-parse', 'HEAD'))

    def test_a_repository_nothing_runs_is_not_checked(self):
        """An auxiliary repository holds no code sync runs: it syncs whoever signed, or nobody."""
        upstream = self.upstream_commit('incoming', signer=None)
        self.env['DOTFILES_DIR'] = str(self.path)
        p = self.bash('sync_git_repo "$1" true', str(self.repo))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.git('rev-parse', 'HEAD'), upstream)


class TrustedSignersList(Fixture):
    """lib_sh/trusted-signers.sh reading the list."""

    SSH = 'SHA256:AbCdEf0123+/xyzAbCdEf0123+/xyzAbCdEf0123+/x'
    VERSION_5 = '0123456789abcdef' * 4

    def listed(self, text):
        listed = self.path / 'trusted-signers'
        listed.write_text(text)
        return self.bash('trusted_signers "$1"', str(listed), source='lib_sh/trusted-signers.sh')

    def test_reads_one_fingerprint_a_line_however_it_was_typed(self):
        p = self.listed('# the laptop\n'
                        'abcd ef01 2345 6789 abcd  ef01 2345 6789 abcd ef01\n'
                        '\n'
                        '  0123456789ABCDEF0123456789ABCDEF01234567  # the desktop\n'
                        '9684 79a1 aff9 27e3 7d1a  566b b569 0eee bb95 2194   merges  # the host, for pull requests\n'
                        f'{self.SSH} merges\n'
                        f'{self.VERSION_5}\n'
                        f'{self.SSH[:-1]}y')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.splitlines(), ['all ABCDEF0123456789ABCDEF0123456789ABCDEF01',
                                                 'all 0123456789ABCDEF0123456789ABCDEF01234567',
                                                 'merges 968479A1AFF927E37D1A566BB5690EEEBB952194',
                                                 f'merges {self.SSH}', f'all {self.VERSION_5.upper()}',
                                                 f'all {self.SSH[:-1]}y'])

    def test_names_the_line_that_is_not_a_fingerprint(self):
        for entry, shown in (('B5690EEEBB952194', 'B5690EEEBB952194'), ('0x968479A1AFF927E37D1A566BB5690EEEBB952194',) * 2,
                             ('968479A1AFF927E37D1A566BB5690EEEBB95219', ) * 2, ('SHA256:short', ) * 2,
                             ('someone@example.com', ) * 2, ('merges', ) * 2,
                             ('9684 79a1 aff9 27e3 7d1a  566b b569 0eee bb95 2194 merge',
                              '968479a1aff927e37d1a566bb5690eeebb952194merge')):
            with self.subTest(entry):
                p = self.listed(f'0123456789ABCDEF0123456789ABCDEF01234567\n# a comment\n{entry}\n')
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertEqual(p.stdout, f"line 3 holds '{shown}', which is not a key's fingerprint: 40 hex digits, "
                                           "or an SSH key's SHA256:... (gpg --fingerprint, ssh-keygen -lf)\n")

class TrustedMerges(SignedRepo):
    """A key trusted for merges only, as the one a Git host signs with when a pull request is
    merged there: it vouches for a merge that adds nothing to the two commits it joins."""

    def setUp(self):
        super().setUp()
        self.host = self.key('host')
        self.trusted.write_text(f'{self.fingerprint(self.path / "signing")}\n{self.fingerprint(self.host)} merges\n')
        # What every machine follows; this checkout stays where it is.
        self.git('branch', 'upstream')

    def signed_by(self, signer):
        if signer == 'fixture':
            return []
        if signer is None:
            return ['-c', 'commit.gpgsign=false']
        return ['-c', f'user.signingkey={self.key(signer)}']

    def change(self, branch, name, signer='fixture', start='master'):
        """A commit on BRANCH, which starts at START, that adds the file NAME."""
        if self.git('branch', '--list', branch):
            self.git('checkout', '-q', branch)
        else:
            self.git('checkout', '-q', '-b', branch, start)
        (self.repo / name).write_text(name + '\n')
        self.git('add', name)
        self.git(*self.signed_by(signer), 'commit', '-q', '-m', name)
        return self.git('rev-parse', 'HEAD').strip()

    def host_merge(self, branch, into='upstream'):
        """The host merges BRANCH into INTO, as it merges a pull request, and signs the merge."""
        self.git('checkout', '-q', into)
        self.git('-c', f'user.signingkey={self.host}', 'merge', '-q', '-S', '--no-ff', '-m', f'Merge pull request from {branch}',
                 branch)
        return self.git('rev-parse', 'HEAD').strip()

    def judge(self, rev):
        self.git('checkout', '-q', 'master')
        return self.bash('commit_trusted "$1" "$2" "$3"', str(self.repo), rev, str(self.trusted),
                         source='lib_sh/trusted-signers.sh')

    def verdict(self, rev):
        p = self.judge(rev)
        return p.returncode, p.stdout + p.stderr

    MERGES_ONLY = 'a key {} trusts for merges only'

    def test_a_merge_of_a_publishers_commits_is_trusted(self):
        self.change('feature', 'feature')
        self.assertEqual(self.verdict(self.host_merge('feature')), (0, ''))

    def test_merges_are_followed_back_to_what_the_checkout_has(self):
        self.change('first', 'first')
        self.host_merge('first')
        self.change('second', 'second')
        # The host brings the pull request up to date, then merges it.
        self.host_merge('upstream', into='second')
        self.assertEqual(self.verdict(self.host_merge('second')), (0, ''))

    def test_a_merge_that_holds_changes_of_its_own_is_refused(self):
        self.change('feature', 'feature')
        self.host_merge('feature')
        (self.repo / 'slipped-in').write_text('by whoever holds the account\n')
        self.git('add', 'slipped-in')
        self.git('-c', f'user.signingkey={self.host}', 'commit', '-q', '--amend', '--no-edit')
        evil = self.git('rev-parse', 'HEAD').strip()
        refusal = (f'is a merge signed with {self.MERGES_ONLY.format(self.trusted)}, '
                   'and is not the plain merge of the two commits it joins\n')
        self.assertEqual(self.verdict(evil), (1, refusal))

    def test_a_commit_the_host_made_itself_is_refused(self):
        """An edit made on the host, or a pull request it squashed: content only the host signed."""
        edit = self.change('upstream', 'edited-there', signer='host')
        refusal = (f'is signed with {self.MERGES_ONLY.format(self.trusted)}, '
                   'and is not a merge of two commits\n')
        self.assertEqual(self.verdict(edit), (1, refusal))

    def test_a_merge_vouches_for_nothing_it_joins(self):
        stranger = self.fingerprint(self.stranger())
        for signer, why in ((None, 'is not signed'),
                            ('stranger', f'is signed with {stranger}, a key {self.trusted} does not list')):
            with self.subTest(signer=signer):
                joined = self.change(f'by-{signer}', f'by-{signer}', signer=signer)
                merge = self.host_merge(f'by-{signer}')
                self.assertEqual(self.verdict(merge), (1, f'brings {joined[:12]}, which {why}\n'))
                self.git('branch', '-f', 'upstream', 'master')

    def test_a_signature_git_has_no_way_to_check_is_not_called_missing(self):
        signed = self.change('upstream', 'signed')
        self.git('config', '--unset', 'gpg.ssh.allowedSignersFile')
        p = self.judge(signed)
        # Git writes its own account of the missing setting to stderr.
        refusal = ('has a signature Git could not check: an SSH signature needs '
                   "gpg.ssh.allowedSignersFile in Git's configuration\n")
        self.assertEqual((p.returncode, p.stdout), (1, refusal))

    def test_a_publishers_commit_vouches_for_everything_behind_it(self):
        """How a publisher accepts what the host did: a signed commit on top of it."""
        self.change('upstream', 'edited-there', signer='host')
        accepted = self.change('upstream', 'accepted')
        self.assertEqual(self.verdict(accepted), (0, ''))

    def test_a_host_key_listed_alone_is_trusted_like_a_publishers(self):
        self.trusted.write_text(self.trusted.read_text().replace(' merges', ''))
        edit = self.change('upstream', 'edited-there', signer='host')
        self.assertEqual(self.verdict(edit), (0, ''))


@unittest.skipUnless(shutil.which('gpg'), 'GnuPG required')
class TrustedOpenPGPSigners(Fixture):
    """commit_trusted on OpenPGP signatures, made by throwaway keys in a keyring of their own."""

    def setUp(self):
        super().setUp()
        # Short: gpg-agent's socket path has to fit in a sockaddr.
        self.gnupg = Path(tempfile.mkdtemp(prefix='gpg-', dir='/tmp'))
        self.gnupg.chmod(0o700)
        self.addCleanup(shutil.rmtree, self.gnupg, ignore_errors=True)
        self.addCleanup(self.gpgconf, '--kill', 'all')
        self.env.update(GNUPGHOME=str(self.gnupg), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        self.repo = self.path / 'repo'
        subprocess.run(['git', 'init', '-q', '-b', 'master', str(self.repo)], check=True, env=self.env)
        self.listed = self.path / 'trusted-signers'
        self.commit('installed')

    def gpgconf(self, *args):
        subprocess.run(['gpgconf', '--homedir', str(self.gnupg), *args], env=self.env, capture_output=True, check=False)

    def gpg(self, *args):
        return subprocess.run(['gpg', '--batch', '--quiet', '--pinentry-mode', 'loopback', '--passphrase', '', *args],
                              env=self.env, check=True, capture_output=True, text=True).stdout

    def key(self, name):
        """A new key for NAME: its primary key's fingerprint and its signing subkey's."""
        self.gpg('--quick-generate-key', f'{name} <{name}@example.com>', 'ed25519', 'cert', 'never')
        primary = self.fingerprints(name)[0]
        self.gpg('--quick-add-key', primary, 'ed25519', 'sign', 'never')
        subkey = self.fingerprints(name)[1]
        return primary, subkey

    def fingerprints(self, name):
        """The fingerprints of NAME's key, primary first."""
        listed = self.gpg('--list-keys', '--with-colons', f'{name}@example.com')
        return [line.split(':')[9] for line in listed.splitlines() if line.startswith('fpr:')]

    def commit(self, name, signer=None):
        """A commit by NAME, signed with the key SIGNER when given, and its id."""
        signing = ['-c', f'user.signingkey={signer}', 'commit', '-S'] if signer else ['commit']
        subprocess.run(['git', '-C', str(self.repo), '-c', f'user.name={name}', '-c', f'user.email={name}@example.com',
                        *signing, '-q', '--allow-empty', '-m', name], check=True, env=self.env)
        return subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], check=True, env=self.env,
                              capture_output=True, text=True).stdout.strip()

    def incoming(self, name, signer=None):
        """A commit by NAME that the checkout does not have yet."""
        commit = self.commit(name, signer)
        subprocess.run(['git', '-C', str(self.repo), 'reset', '-q', '--soft', 'HEAD~1'], check=True, env=self.env)
        return commit

    def trusted(self, commit, keyring=None):
        """commit_trusted's verdict on COMMIT, with the fixture's keyring or KEYRING."""
        self.env['GNUPGHOME'] = str(keyring or self.gnupg)
        return self.bash('commit_trusted "$1" "$2" "$3"', str(self.repo), commit, str(self.listed),
                         source='lib_sh/trusted-signers.sh')

    def test_a_signature_counts_when_the_list_names_its_key(self):
        primary, subkey = self.key('laptop')
        other, _ = self.key('desktop')
        signed = self.incoming('laptop', primary)
        spaced = ' '.join(primary[i:i + 4] for i in range(0, 40, 4)).lower()
        empty = Path(tempfile.mkdtemp(prefix='gpg-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        empty.chmod(0o700)
        cases = (
            ('its primary key', primary + '\n', None, None),
            ('its signing subkey', subkey + '\n', None, None),
            ('as gpg prints a fingerprint', spaced + '\n', None, None),
            ('another key', other + '\n', None, f'is signed with {primary}, a key {self.listed} does not list\n'),
            ('a key this keyring lacks', primary + '\n', empty,
             (f'is signed with {subkey[-16:]}, and this machine cannot check that signature: '
              'the key is not in its keyring (gpg --import)\n')),
        )
        for name, listed, keyring, refusal in cases:
            with self.subTest(name):
                self.listed.write_text(listed)
                p = self.trusted(signed, keyring)
                self.assertEqual((p.returncode, p.stdout), (1, refusal) if refusal else (0, ''), p.stderr)

    def test_an_unsigned_commit_is_never_trusted(self):
        primary, _ = self.key('laptop')
        self.listed.write_text(primary + '\n')
        p = self.trusted(self.incoming('nobody'))
        self.assertEqual((p.returncode, p.stdout), (1, 'is not signed\n'), p.stderr)


class SyncOutcome(WholeSync):
    """What a full sync leaves for a new terminal and the host's metrics: when
    it last completed, and when it last failed, with the errors."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.env['HOME'])
        self.state = self.home / '.local/state/dotfiles'
        self.agents = self.home / 'Library/LaunchAgents'
        self.agents.mkdir(parents=True)

    def record(self, name):
        file = self.state / name
        return file.read_text().splitlines() if file.exists() else None

    def apply_exits(self, status):
        self.cli('dotfiles', f'case "$1" in apply) exit {status} ;; esac')

    def unreachable_origin(self):
        self.git('remote', 'set-url', 'origin', str(self.path / 'moved.git'))

    def agent(self, label, log, applied):
        """An installed LaunchAgent logging to LOG; APPLIED records it as dotfiles apply's."""
        plist = (f'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
                 f'<key>Label</key><string>{label}</string>'
                 f'<key>StandardOutPath</key><string>{log}</string>'
                 f'<key>StandardErrorPath</key><string>{log}</string></dict></plist>\n')
        installed = self.agents / f'{label}.plist'
        installed.write_text(plist)
        if applied:
            applied_json = self.state / 'applied.json'
            state = json.loads(applied_json.read_text()) if applied_json.exists() else {'version': 1}
            state.setdefault('agents', {})[label] = {'path': str(installed), 'sha256': '', 'loaded': ''}
            self.state.mkdir(parents=True, exist_ok=True)
            applied_json.write_text(json.dumps(state))

    def notice(self):
        """What a new terminal says."""
        return subprocess.run(['/bin/zsh', '-fc', f'source {ROOT}/features/dotfiles.sync/zshrc.zsh'],
                              env=dict(self.env, DOTFILES_DIR=str(self.repo)), capture_output=True, text=True,
                              timeout=20, check=False).stderr

    def test_a_run_that_completes_records_when(self):
        before = int(time.time())
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        completed = self.record('sync-completed')
        self.assertEqual(len(completed), 1)
        self.assertGreaterEqual(int(completed[0]), before)
        self.assertIsNone(self.record('sync-failed'))
        self.assertEqual(self.notice(), '')

    def test_what_apply_leaves_for_the_owner_does_not_fail_the_run(self):
        self.apply_exits(1)
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('WARN: dotfiles apply left problems only you can resolve', p.stdout)
        self.assertIn('Sync complete', p.stdout)
        self.assertIsNotNone(self.record('sync-completed'))
        self.assertIsNone(self.record('sync-failed'))

    def test_an_apply_that_fails_fails_the_run(self):
        self.apply_exits(70)
        p = self.run_sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        failed = self.record('sync-failed')
        self.assertEqual(failed[1:], ['dotfiles apply failed (exit 70)', 'Sync completed with failures'])
        self.assertIsNone(self.record('sync-completed'))

    def test_a_fetch_that_fails_is_recorded_until_a_run_completes(self):
        origin = self.git('remote', 'get-url', 'origin').strip()
        self.unreachable_origin()
        p = self.run_sync()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        failed = self.record('sync-failed')
        self.assertRegex(failed[0], r'^\d+$')
        self.assertGreaterEqual(len(failed), 2, 'the time, then what failed')
        self.assertTrue(all(line and not line.startswith('[') for line in failed[1:]), failed)
        self.assertIn(failed[1], p.stdout)
        self.assertIsNone(self.record('sync-completed'))
        notice = self.notice()
        self.assertIn(f'its first error: {failed[1]}', notice)
        self.assertIn(f'see the rest in: {self.repo}/logs/sync.log', notice)

        # The next run completes: the failure stays on record, and is no longer the news.
        self.git('remote', 'set-url', 'origin', origin)
        (self.state / 'sync-failed').write_text('\n'.join([str(int(failed[0]) - 60), *failed[1:]]) + '\n')
        p = self.run_sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertGreater(int(self.record('sync-completed')[0]), int(self.record('sync-failed')[0]))
        self.assertEqual(self.notice(), '')

    def test_a_run_without_a_network_is_neither(self):
        self.cli('curl', 'exit 7')
        self.agent('com.example.ours', self.path / 'ours.log', applied=True)
        (self.path / 'ours.log').write_text('line\n' * 400)
        p = self.run_sync(SYNC_AGENT_LOG_MAX_BYTES='1000')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('No network connectivity', p.stdout)
        self.assertIsNone(self.record('sync-completed'))
        self.assertIsNone(self.record('sync-failed'))
        self.assertEqual(self.engine_calls(), [])
        self.assertLessEqual((self.path / 'ours.log').stat().st_size, 500, 'the logs are capped all the same')

    def test_caps_the_logs_of_the_agents_apply_installed_in_place_from_a_line_boundary(self):
        ours, theirs = self.path / 'ours.log', self.path / 'theirs.log'
        lines = ''.join(f'line {n:04d}\n' for n in range(400))
        for log in (ours, theirs):
            log.write_text(lines)
        self.agent('com.example.ours', ours, applied=True)
        self.agent('com.example.theirs', theirs, applied=False)
        inode = ours.stat().st_ino
        p = self.run_sync(SYNC_AGENT_LOG_MAX_BYTES='1000')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        capped = ours.read_text()
        self.assertEqual(ours.stat().st_ino, inode, 'launchd would go on writing to a moved file')
        self.assertLessEqual(len(capped), 500)
        self.assertTrue(capped.startswith('line ') and capped.endswith('line 0399\n'), capped[:20])
        self.assertEqual(theirs.read_text(), lines)
        self.assertIn(f'INFO: capped {ours} (3 KiB to 0 KiB)', p.stdout)

    def test_an_apply_state_that_cannot_be_read_fails_the_run(self):
        """Without the installed agents no log is capped, which nothing else would report."""
        log = self.path / 'ours.log'
        log.write_text('line\n' * 400)
        self.agent('com.example.ours', log, applied=True)
        (self.state / 'applied.json').write_text('{"agents": ')
        p = self.run_sync(SYNC_AGENT_LOG_MAX_BYTES='1000')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'ERROR: Cannot read the installed LaunchAgents from {self.state}/applied.json', p.stdout)
        self.assertEqual(log.stat().st_size, 2000)
        self.assertIn('Sync complete', p.stdout, 'the rest of the run goes on')
        self.assertIn(f'Cannot read the installed LaunchAgents from {self.state}/applied.json', self.record('sync-failed')[1])

    def test_the_log_size_must_be_whole_bytes(self):
        for value in ('0', '-1', '1.5', '1m', ' '):
            with self.subTest(value=value):
                p = self.run_sync(SYNC_AGENT_LOG_MAX_BYTES=value)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn('SYNC_AGENT_LOG_MAX_BYTES must be a whole number of bytes, at least 1', p.stdout)
                self.assertEqual(self.engine_calls(), [])

    def test_a_failed_run_keeps_a_bounded_record_of_its_errors(self):
        log = self.repo / 'logs/sync.log'
        earlier = '[2026-01-01 00:00:00] ERROR: from the run before\n'
        ours = ''.join(f'[2026-01-01 04:00:{n:02d}] ERROR: failure {n} ' + 'x' * 600 + '\n'
                       f'[2026-01-01 04:00:{n:02d}] INFO: not an error\n' for n in range(30))
        log.write_text(earlier + ours)
        p = self.bash('record_run 1 "$1"', str(len(earlier)))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        failed = self.record('sync-failed')
        self.assertEqual(len(failed), 21, 'the time and the first 20 errors')
        self.assertEqual([line.split(' x')[0] for line in failed[1:]], [f'failure {n}' for n in range(20)])
        self.assertTrue(all(len(line) == 500 for line in failed[1:]))
        self.assertEqual(sorted(file.name for file in self.state.iterdir()), ['sync-failed'], 'no draft is left')


class Checkouts(SignedRepo):
    """Repositories with an origin that another machine publishes to."""

    def run_git(self, repo, *args):
        return subprocess.run(['git', '-C', str(repo), *args], env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, repo, files, message):
        """Commit FILES, a text per path, or None to delete it."""
        for name, text in files.items():
            if text is None:
                self.run_git(repo, 'rm', '-q', name)
                continue
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
            self.run_git(repo, 'add', name)
        self.run_git(repo, 'commit', '-q', '-m', message)

    def with_origin(self, repo):
        origin = self.path / f'{repo.name}.git'
        self.run_git(self.path, 'init', '-q', '--bare', '-b', 'master', str(origin))
        self.run_git(repo, 'remote', 'add', 'origin', str(origin))
        self.run_git(repo, 'push', '-q', '-u', 'origin', 'master')

    def published(self, repo, files, message):
        """REPO commits and publishes FILES: both this machine and its origin have it."""
        self.commit(repo, files, message)
        self.run_git(repo, 'push', '-q', 'origin', 'master')

    def incoming(self, repo, files, message):
        """Another machine publishes MESSAGE to REPO's origin, which REPO has fetched but not merged."""
        self.published(repo, files, message)
        self.run_git(repo, 'reset', '-q', '--hard', 'HEAD~1')
        return self.run_git(repo, 'rev-parse', 'origin/master')

    def head(self, repo):
        return self.run_git(repo, 'rev-parse', 'HEAD')


@unittest.skipUnless(shutil.which('go'), 'Go required to build the engines')
class SyncCheckouts(Checkouts):
    """sync_checkouts: the dotfiles merge is checked against the overlays apply will read, and
    an overlay only the merged engine names is synced in the same run."""

    def setUp(self):
        super().setUp()
        self.engine = self.path / 'engine/dotfiles'
        self.overlays = [self.path / 'overlays/personal', self.path / 'overlays/client']
        gocache = subprocess.run(['go', 'env', 'GOCACHE'], capture_output=True, text=True, check=True).stdout.strip()
        self.env.pop('XDG_CONFIG_HOME', None)
        self.env.update(DOTFILES_DIR=str(self.repo), DOTFILES_BIN=str(self.engine), GOCACHE=gocache,
                        DOTFILES_TEST_OVERLAYS=' '.join(map(str, self.overlays)))
        machine = Path(self.env['HOME']) / '.config/dotfiles/machine.toml'
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text('overlays = ["personal", "client"]\nprofiles = ["base"]\n\n'
                           '[features]\nenable = ["personal.tool"]\n')
        (self.repo / 'logs').mkdir()
        self.commit(self.repo, self.engine_files(1), 'engine')
        self.with_origin(self.repo)
        self.dotfiles_upstream = self.incoming(self.repo, self.engine_files(2), 'the engine names a second overlay')
        for overlay in self.overlays:
            self.run_git(self.path, 'init', '-q', '-b', 'master', str(overlay))
            self.configure_signing(overlay)
            self.commit(overlay, {'README.md': overlay.name + '\n'}, 'initial')
            self.with_origin(overlay)
        self.overlay_upstream = [
            self.incoming(self.overlays[0], {'features/personal.tool/feature.toml': 'id = "personal.tool"\n'},
                          'personal.tool'),
            self.incoming(self.overlays[1], {'README.md': 'client, updated\n'}, 'update'),
        ]

    @staticmethod
    def engine_files(overlays):
        return {'features/shell.env/feature.toml': 'id = "shell.env"\n', 'profiles/base.toml': '',
                'go.mod': 'module example.invalid/engine\n\ngo 1.21\n',
                'cmd/dotfiles/main.go': CHECKOUTS_ENGINE.replace('LISTED', str(overlays))}

    def sync(self):
        return self.bash('sync_checkouts', timeout=120)

    def test_a_feature_only_an_incoming_overlay_commit_defines_does_not_hold_the_merge_back(self):
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.run_git(self.overlays[0], 'rev-parse', 'HEAD'), self.overlay_upstream[0])
        self.assertEqual(self.run_git(self.repo, 'rev-parse', 'HEAD'), self.dotfiles_upstream)
        self.assertNotIn('cannot plan', p.stdout)

    def test_an_overlay_only_the_merged_engine_names_is_synced_in_the_same_run(self):
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.run_git(self.overlays[1], 'rev-parse', 'HEAD'), self.overlay_upstream[1])
        self.assertEqual(p.stdout.count('INFO: Syncing personal'), 1, 'each overlay is synced once per run')


ENGINE_SOURCES = ('go.mod', 'go.sum', 'cmd', 'internal')


def copy_engine_sources(repo):
    """Copy the engine's sources into REPO, a dotfiles checkout of a test's own, so that
    sync builds the real engine there."""
    for name in ENGINE_SOURCES:
        if (ROOT / name).is_dir():
            shutil.copytree(ROOT / name, repo / name)
        else:
            shutil.copy2(ROOT / name, repo / name)


def go_caches():
    """This machine's Go build and module caches, for a test whose HOME is its own."""
    return {name: subprocess.run(['go', 'env', name], capture_output=True, text=True, check=True).stdout.strip()
            for name in ('GOCACHE', 'GOMODCACHE')}


def feature(id):
    return {f'features/{id}/feature.toml': f'id = "{id}"\ndescription = "{id}"\ncategory = "tools"\n'}


def enabling(*ids):
    return '[features]\nenable = [' + ', '.join(f'"{id}"' for id in ids) + ']\n'


@unittest.skipUnless(shutil.which('go'), 'Go required to build the engine')
class SyncOverlayGate(Checkouts):
    """The real engine in a dotfiles checkout of its own, and one overlay: an overlay
    commit merges only when the dotfiles the run leaves on disk plan machine.toml with it,
    so apply, doctor and check keep working."""

    def setUp(self):
        super().setUp()
        home = Path(self.env['HOME'])
        self.overlay = home / '.dotfiles-overlays/personal'
        self.engine = home / '.local/bin/dotfiles'
        self.machine = home / '.config/dotfiles/machine.toml'
        self.env.pop('XDG_CONFIG_HOME', None)
        self.env.update(DOTFILES_DIR=str(self.repo), DOTFILES_BIN=str(self.engine),
                        DOTFILES_SYSTEM_ROOT=str(self.path / 'system'), **go_caches())
        self.machine.parent.mkdir(parents=True, exist_ok=True)
        self.machine.write_text('overlays = ["personal"]\nprofiles = ["base", "personal"]\n')
        (self.repo / 'logs').mkdir()
        copy_engine_sources(self.repo)
        self.run_git(self.repo, 'add', *ENGINE_SOURCES)
        self.commit(self.repo, {**feature('tool.one'), 'profiles/base.toml': enabling('tool.one')}, 'engine')
        self.with_origin(self.repo)
        self.run_git(self.path, 'init', '-q', '-b', 'master', str(self.overlay))
        self.configure_signing(self.overlay)
        self.commit(self.overlay, {'profiles/personal.toml': ''}, 'initial')
        self.with_origin(self.overlay)

    def sync(self):
        return self.bash('sync_checkouts', timeout=300)

    def engine_run(self, command):
        return subprocess.run([str(self.engine), command, '--repo', str(self.repo)], env=self.env,
                              capture_output=True, text=True, timeout=60, check=False)

    def assert_engine_plans(self, features):
        for command in ('check', 'apply', 'doctor'):
            p = self.engine_run(command)
            self.assertEqual(p.returncode, 0, f'{command}: {p.stdout}{p.stderr}')
        self.assertIn(f'ok: {features} features plan', self.engine_run('check').stdout)

    def test_an_overlay_commit_enabling_a_feature_dotfiles_lacks_waits_until_dotfiles_has_it(self):
        before = self.head(self.overlay)
        enables = self.incoming(self.overlay, {'profiles/personal.toml': enabling('tool.example')}, 'tool.example')
        p = self.bash('build_engine', timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # Merged as sync merged every overlay before, it leaves nothing that plans.
        self.run_git(self.overlay, 'merge', '-q', '--ff-only', enables)
        for command in ('check', 'apply', 'doctor'):
            p = self.engine_run(command)
            self.assertEqual(p.returncode, 2, f'{command}: {p.stdout}{p.stderr}')
            self.assertIn('enables unknown feature "tool.example"', p.stderr)
        self.run_git(self.overlay, 'reset', '-q', '--hard', before)

        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.head(self.overlay), before)
        self.assertIn('enables unknown feature "tool.example"', p.stdout, "the engine's reason is in the log")
        self.assertIn('Overlay personal stays at its current commit', p.stdout)
        self.assert_engine_plans(1)

        # The run that brings the feature merges both.
        upstream = self.incoming(self.repo, feature('tool.example'), 'tool.example')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.head(self.repo), self.head(self.overlay)), (upstream, enables))
        self.assert_engine_plans(2)

    def test_an_overlay_commit_waits_while_the_dotfiles_merge_it_needs_is_held_back(self):
        before = self.head(self.overlay)
        upstream = self.incoming(self.repo, feature('tool.example'), 'tool.example')
        self.incoming(self.overlay, {'profiles/personal.toml': enabling('tool.example')}, 'tool.example')
        self.edit('tracked', minutes_ago=0)  # someone is editing dotfiles, so sync leaves it
        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('repo changed in the last 30 minutes', p.stdout)
        self.assertNotEqual(self.head(self.repo), upstream)
        self.assertEqual(self.head(self.overlay), before)
        self.assert_engine_plans(1)

    def test_a_feature_renamed_in_dotfiles_and_in_the_overlay_merges_both_in_one_run(self):
        self.published(self.repo, feature('tool.old'), 'tool.old')
        self.published(self.overlay, {'profiles/personal.toml': enabling('tool.old')}, 'tool.old')
        upstream = self.incoming(self.repo, {**feature('tool.new'), 'features/tool.old/feature.toml': None},
                                 'tool.old is tool.new')
        renamed = self.incoming(self.overlay, {'profiles/personal.toml': enabling('tool.new')}, 'tool.new')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.head(self.repo), self.head(self.overlay)), (upstream, renamed))
        self.assertIn('only with the overlay commits held back for it', p.stdout)
        self.assertEqual(p.stdout.count('INFO: Syncing personal'), 2, 'tried again once dotfiles moved')
        self.assert_engine_plans(2)

    def test_an_overlay_commit_removing_a_feature_this_machine_enables_is_held_back(self):
        self.published(self.overlay, feature('personal.tool'), 'personal.tool')
        self.machine.write_text(self.machine.read_text() + '\n[features]\nenable = ["personal.tool"]\n')
        before = self.head(self.overlay)
        self.incoming(self.overlay, {'features/personal.tool/feature.toml': None}, 'no personal.tool')
        p = self.sync()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.head(self.overlay), before)
        self.assertIn('unknown feature "personal.tool"', p.stdout)
        self.assert_engine_plans(2)


# A feature as macos.host-metrics is one: a Homebrew package, and a LaunchAgent
# that waits for the package's program.
SERVICE_FEATURE = """id = "tool.service"
description = "A service from a package"
category = "tools"
platforms = ["darwin"]

[provides]
brew = ["example-service"]

[[provides.launch_agent]]
plist = "launchagents/com.example.service.plist"
when_exists = ["~/.local/opt/example/bin/example-service"]
"""

SERVICE_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.example.service</string>
    <key>ProgramArguments</key>
    <array>
        <string>$HOME/.local/opt/example/bin/example-service</string>
    </array>
</dict>
</plist>
"""


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('go'),
                     'LaunchAgents are macOS-only, and Go builds the engine')
class SyncFeaturePackages(SignedRepo):
    """`sync.sh sync` with the real engine, in a dotfiles checkout of its own whose base
    profile turns on a feature with a package and a LaunchAgent waiting for it: one sync
    leaves the feature complete."""

    def setUp(self):
        super().setUp()
        home = Path(self.env['HOME'])
        self.program = home / '.local/opt/example/bin/example-service'
        self.env.pop('XDG_CONFIG_HOME', None)
        self.env.update(DOTFILES_DIR=str(self.repo), DOTFILES_BIN=str(home / '.local/bin/dotfiles'),
                        DOTFILES_SYSTEM_ROOT=str(self.path / 'system'), **go_caches())
        machine = home / '.config/dotfiles/machine.toml'
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text('profiles = ["base"]\n')
        copy_engine_sources(self.repo)
        files = {'features/tool.service/feature.toml': SERVICE_FEATURE,
                 'features/tool.service/launchagents/com.example.service.plist': SERVICE_PLIST,
                 'profiles/base.toml': '[features]\nenable = ["tool.service"]\n',
                 # Not enrolled with a cluster: nothing for the collector to do.
                 'bin/otel-agent': '#!/bin/sh\nexit 0\n'}
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        (self.repo / 'bin/otel-agent').chmod(0o755)
        self.git('add', *ENGINE_SOURCES, *files)
        self.git('commit', '-q', '-m', 'engine and tool.service')
        self.cli('curl', 'exit 0')
        self.cli('mise', 'exit 0')
        # Homebrew, as far as the Brewfile's one package goes.
        self.cli('brew', f'''prog={self.program}
case "$*" in
  "bundle check"*) [ -x "$prog" ] ;;
  "bundle list --cask"*|"list --cask -1") ;;
  "bundle install"*) mkdir -p "${{prog%/*}}" && printf '#!/bin/sh\\n' > "$prog" && chmod +x "$prog" && echo "Installing example-service" ;;
  *) echo "unexpected brew $*" >&2; exit 2 ;;
esac''')

    def sync(self):
        return subprocess.run(['/bin/bash', str(ROOT / 'sync.sh'), 'sync'], cwd=self.path, env=self.env,
                              capture_output=True, text=True, timeout=300, start_new_session=True, check=False)

    def test_one_sync_installs_the_package_and_then_the_launch_agent_waiting_for_it(self):
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(self.program.exists(), 'the package is installed')
        agent = Path(self.env['HOME']) / 'Library/LaunchAgents/com.example.service.plist'
        self.assertTrue(agent.exists(), 'the agent waiting for it is installed in the same run')
        self.assertTrue((self.launchd / 'com.example.service').exists(), 'and loaded')
        self.assertEqual(p.stdout.count('Applying again for the packages this run installed'), 1)

        again = self.sync()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn('Applying again', again.stdout, 'a run that installs nothing applies once')

    def test_a_sync_whose_apply_leaves_work_for_the_owner_completes(self):
        """The owner reads the attention file; an alert on failed syncs is for syncs that failed."""
        self.env['XDG_CONFIG_HOME'] = str(self.path / 'elsewhere')
        p = self.sync()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('problem     XDG_CONFIG_HOME: it is', p.stdout)
        self.assertIn('WARN: dotfiles apply left problems only you can resolve', p.stdout)
        state = Path(self.env['HOME']) / '.local/state/dotfiles'
        attention = (state / 'attention').read_text().splitlines()
        self.assertEqual(len(attention), 1, attention)
        self.assertTrue(attention[0].startswith('XDG_CONFIG_HOME: it is'), attention)
        self.assertRegex((state / 'sync-completed').read_text(), r'^\d+\n$')
        self.assertFalse((state / 'sync-failed').exists())
        self.assertTrue((self.launchd / 'com.example.service').exists(), 'the rest of the run went on')


class EngineBinary(Fixture):
    """This checkout's engine, built once for the class, and a fresh home for each test."""

    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix='dotfiles-engine-')
        cls.engine = Path(cls.build.name) / 'dotfiles'
        subprocess.run(['go', 'build', '-trimpath', '-o', str(cls.engine), './cmd/dotfiles'],
                       cwd=ROOT, check=True, env=dict(os.environ, GOTOOLCHAIN='local'), timeout=300)

    @classmethod
    def tearDownClass(cls):
        cls.build.cleanup()

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                        XDG_STATE_HOME=str(self.home / '.local/state'))


@unittest.skipUnless(shutil.which('go'), 'Go required to build the engine')
class EngineCommands(EngineBinary):
    """The real engine's commands on a small checkout: the flags each one takes, what a run
    does while another holds the apply lock, and what a run that stops early leaves."""

    def setUp(self):
        super().setUp()
        self.repo = self.path / 'checkout'
        self.state = self.home / '.local/state/dotfiles'
        self.machine = self.home / '.config/dotfiles/machine.toml'
        self.link = self.home / '.config/one/config'
        self.copy = self.home / '.config/two/settings'
        self.source = self.repo / 'features/tool.two/home/.config/two/settings'
        files = {
            'features/tool.one/feature.toml': 'id = "tool.one"\ndescription = "one"\ncategory = "tools"\n\n'
                                              '[provides]\nlink = [".config/one/config"]\n',
            'features/tool.one/home/.config/one/config': 'one\n',
            'features/tool.two/feature.toml': 'id = "tool.two"\ndescription = "two"\ncategory = "tools"\n\n'
                                              '[provides]\ncopy = [".config/two/settings"]\n',
            'features/tool.two/home/.config/two/settings': 'shared\n',
            # tool.three needs a setting, and tool.four needs tool.three.
            'features/tool.three/feature.toml': 'id = "tool.three"\ndescription = "three"\ncategory = "tools"\n\n'
                                                '[provides]\ncopy = [".config/three/settings"]\n\n'
                                                '[settings."three.token"]\ntype = "string"\nrequired = true\n'
                                                'doc = "a token"\n\n'
                                                '[hooks]\nteardown = "teardown.sh"\n',
            'features/tool.three/home/.config/three/settings': 'three\n',
            'features/tool.three/teardown.sh': '#!/bin/sh\necho run >> "$HOME/.three-teardowns"\n',
            'features/tool.four/feature.toml': 'id = "tool.four"\ndescription = "four"\ncategory = "tools"\n'
                                               'requires = ["tool.three"]\n\n'
                                               '[provides]\nlink = [".config/four/config"]\n',
            'features/tool.four/home/.config/four/config': 'four\n',
            # tool.five installs two whole directories.
            'features/tool.five/feature.toml': 'id = "tool.five"\ndescription = "five"\ncategory = "tools"\n\n'
                                               '[provides]\nlink = [".config/five"]\ncopy = [".local/share/five"]\n',
            'features/tool.five/home/.config/five/config': 'five\n',
            'features/tool.five/home/.config/five/sub/more': 'more\n',
            'features/tool.five/home/.local/share/five/data': 'data\n',
            # tool.six has a hook that needs its owner at the terminal; each test writes it.
            'features/tool.six/feature.toml': 'id = "tool.six"\ndescription = "six"\ncategory = "tools"\n\n'
                                              '[hooks]\napply = "apply.sh"\nsudo = true\ntimeout = "2s"\n\n'
                                              '[check]\nscript = "check.sh"\n',
            'features/tool.six/apply.sh': '#!/bin/sh\n',
            'features/tool.six/check.sh': '#!/bin/sh\nif [ -f "$HOME/.six-ok" ]; then echo \'{"state": "ok", "detail": ""}\'\n'
                                          'else echo \'{"state": "drift", "detail": "not set up"}\'; fi\n',
            'profiles/asks.toml': enabling('tool.six'),
            '.gitignore': '*.log\n',
            'profiles/base.toml': enabling('tool.one'),
            'profiles/extra.toml': enabling('tool.two'),
            'profiles/needy.toml': enabling('tool.three', 'tool.four'),
            'profiles/dirs.toml': enabling('tool.five'),
        }
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        for script in ('features/tool.three/teardown.sh', 'features/tool.six/apply.sh', 'features/tool.six/check.sh'):
            (self.repo / script).chmod(0o755)
        # Tracked is enough for the engine; nothing here needs a commit.
        subprocess.run(['git', 'init', '-q', str(self.repo)], env=self.env, check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], env=self.env, check=True, capture_output=True)

    def command(self, command, *args):
        return [str(self.engine), command, '--home', str(self.home), '--repo', str(self.repo), *args]

    def dotfiles(self, command, *args):
        return subprocess.run(self.command(command, *args), env=self.env, capture_output=True, text=True, timeout=60,
                              check=False)

    def ok(self, command, *args):
        p = self.dotfiles(command, *args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def snapshot(self):
        """Every file under the home and the checkout, with its content: what a refused run leaves alone."""
        found = {}
        for root in (self.home, self.repo):
            for path in sorted(root.rglob('*')):
                if '.git' in path.parts or (path.is_dir() and not path.is_symlink()):
                    continue
                found[str(path)] = os.readlink(path) if path.is_symlink() else path.read_bytes()
        return found

    def hold_lock(self):
        """Hold the apply lock as a run does, until release_lock or the end of the test."""
        self.state.mkdir(parents=True, exist_ok=True)
        # Held past this method: release_lock or the cleanup closes it.
        lock = open(self.state / 'apply.lock', 'a+')  # noqa: SIM115
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock

    def release_lock(self, lock):
        lock.close()

    def waiter(self, command, *args):
        """Start COMMAND while the lock is held, and return it once it says it is waiting."""
        proc = subprocess.Popen(self.command(command, *args), env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        seen = b''
        while b'for another dotfiles run to finish' not in seen:
            ready, _, _ = select.select([proc.stderr], [], [], max(deadline - time.monotonic(), 0))
            self.assertTrue(ready, f'the run did not say it was waiting: {seen!r}')
            chunk = os.read(proc.stderr.fileno(), 4096)
            self.assertTrue(chunk, f'the run ended without waiting: {seen!r}')
            seen += chunk
        return proc

    def finish(self, proc):
        out, err = proc.communicate(timeout=60)
        return proc.returncode, out.decode(), err.decode()

    def test_a_command_refuses_a_flag_it_does_not_act_on_before_changing_anything(self):
        before = self.snapshot()
        p = self.dotfiles('init', '--dry-run', '--profiles', 'base')
        self.assertEqual(p.returncode, 64, p.stdout + p.stderr)
        self.assertIn('flag provided but not defined: -dry-run', p.stderr)
        self.assertEqual(self.snapshot(), before, 'no machine manifest was written')

        self.ok('init', '--profiles', 'base,extra')
        self.ok('apply')
        self.copy.write_text('edited here\n')
        before = self.snapshot()
        refused = [('init', '--dry-run', '--force', '--profiles', 'base'),
                   ('adopt', '--dry-run', str(self.copy)),
                   ('forget', '--dry-run', 'muxy:appearance.dark_theme'),
                   ('adopt', '--sudo', str(self.copy)),
                   ('doctor', '--sudo'),
                   ('doctor', '--dry-run'),
                   ('status', '--force'),
                   ('check', '--json'),
                   ('overlays', '--lock-wait', '1s')]
        for command, *args in refused:
            with self.subTest(command=command, flag=args[0]):
                p = self.dotfiles(command, *args)
                self.assertEqual(p.returncode, 64, p.stdout + p.stderr)
                self.assertIn(f'flag provided but not defined: -{args[0].lstrip("-")}', p.stderr)
                self.assertIn(f'Usage of dotfiles {command}:', p.stderr)
                self.assertEqual(self.snapshot(), before)

    def test_apply_dry_run_reports_and_changes_nothing(self):
        self.ok('init', '--profiles', 'base')
        before = self.snapshot()
        p = self.dotfiles('apply', '--dry-run')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'would link        {self.link}', p.stdout)
        self.assertEqual(self.snapshot(), before, 'not the link, the state nor the attention file')
        p = self.dotfiles('apply', '--dry-run', '--sudo')
        self.assertEqual((p.returncode, p.stderr),
                         (64, 'dotfiles apply: --sudo runs hooks, so it does not go with --dry-run\n'))

    def test_adopt_makes_a_local_edit_the_checkouts_version(self):
        self.ok('init', '--profiles', 'base,extra')
        self.ok('apply')
        self.copy.write_text('edited here\n')
        p = self.dotfiles('doctor')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'problem     {self.copy}:', p.stdout)

        p = self.ok('adopt', str(self.copy))
        self.assertIn(f'adopt       {self.copy} -> {self.source}', p.stdout)
        self.assertEqual(self.source.read_text(), 'edited here\n')
        self.assertEqual(self.ok('doctor').stdout, '')

        p = self.dotfiles('adopt', str(self.link))
        self.assertEqual(p.returncode, 64, p.stdout + p.stderr)

    def test_init_writes_the_whole_manifest_or_none(self):
        p = self.ok('init', '--profiles', 'base')
        self.assertEqual([f.name for f in self.machine.parent.iterdir()], ['machine.toml'])
        self.assertEqual(tomllib.loads(self.machine.read_text())['profiles'], ['base'])
        self.assertEqual(stat.S_IMODE(self.machine.stat().st_mode), 0o644)
        self.assertIn(f'wrote {self.machine}', p.stdout)

        p = self.dotfiles('init', '--profiles', 'base,nonesuch', '--force')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(tomllib.loads(self.machine.read_text())['profiles'], ['base'],
                         'a manifest that would not load is not written')

    def test_a_queued_apply_installs_what_the_manifest_says_once_it_has_the_lock(self):
        self.ok('init', '--profiles', 'base,extra')
        lock = self.hold_lock()
        proc = self.waiter('apply')
        self.assertFalse(self.link.is_symlink(), 'nothing is installed while another run holds the lock')
        # The owner turns tool.two off while the run waits.
        self.machine.write_text('profiles = ["base"]\n')
        self.release_lock(lock)

        status, out, err = self.finish(proc)
        self.assertEqual(status, 0, out + err)
        self.assertTrue(self.link.is_symlink(), 'tool.one, still enabled, is installed')
        self.assertFalse(self.copy.exists(), 'tool.two was turned off before the run had the lock')
        self.assertNotIn('two', out)

    def test_a_queued_adopt_refuses_what_the_manifest_no_longer_manages(self):
        self.ok('init', '--profiles', 'base,extra')
        self.ok('apply')
        self.copy.write_text('edited here\n')
        lock = self.hold_lock()
        proc = self.waiter('adopt', str(self.copy))
        self.machine.write_text('profiles = ["base"]\n')
        self.release_lock(lock)

        status, out, err = self.finish(proc)
        self.assertEqual(status, 64, out + err)
        self.assertEqual(self.source.read_text(), 'shared\n', 'the checkout keeps its version')

    def test_a_run_that_cannot_get_the_lock_changes_nothing(self):
        self.ok('init', '--profiles', 'base,extra')
        self.ok('apply')
        self.copy.write_text('edited here\n')
        self.machine.write_text('profiles = ["base"]\n')
        self.hold_lock()
        before = self.snapshot()
        for command, *args in (('apply',), ('adopt', str(self.copy)), ('forget', 'muxy:appearance.dark_theme')):
            with self.subTest(command=command):
                p = self.dotfiles(command, '--lock-wait', '300ms', *args)
                self.assertEqual(p.returncode, 70, p.stdout + p.stderr)
                self.assertIn(f'another dotfiles run holds {self.state}/apply.lock', p.stderr)
                self.assertEqual(self.snapshot(), before)
        # A preview takes no lock.
        p = self.dotfiles('doctor')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn('waiting up to', p.stderr)

    def installed(self, home):
        """What a home holds outside the engine's own state: each path with its content."""
        found = {}
        for path in sorted(home.rglob('*')):
            rel = path.relative_to(home)
            if path.is_dir() or rel.parts[:3] == ('.local', 'state', 'dotfiles') or rel.parts[:2] == ('.config', 'dotfiles'):
                continue
            found[str(rel)] = path.read_text()
        return found

    def at_a_terminal(self, command, replies, timeout=60):
        """Run COMMAND as the foreground job of a terminal of its own, then show that the terminal is the
        caller's again: its echo mode, and a line read from it. REPLIES pairs each text to wait for with the
        keys to type once it shows. Returns what the terminal showed."""
        script = (shlex.join(command) + '; echo "status:$?"; '
                  'echo "modes:$(stty -a < /dev/tty | tr " " "\\n" | grep -x -e echo -e -echo)"; '
                  'IFS= read -r after < /dev/tty; echo "after:$after"')
        pid, fd = pty.fork()
        if pid == 0:
            os.execve('/bin/sh', ['/bin/sh', '-c', script], self.env)
        output, mark, pending, ended = b'', 0, list(replies) + [('modes:', b'mine\n')], False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not ended:
            if pending:
                at = output.find(pending[0][0].encode(), mark)
                if at >= 0:
                    mark = at + len(pending[0][0])
                    os.write(fd, pending.pop(0)[1])
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    chunk = b''
                ended = not chunk
                output += chunk
        if not ended:
            os.kill(pid, signal.SIGKILL)
        os.close(fd)
        os.waitpid(pid, 0)
        text = output.decode().replace('\r', '')
        self.assertTrue(ended, f'the terminal never came back: {text!r}')
        self.assertIn('modes:echo\n', text, 'the terminal echoes again')
        self.assertIn('after:mine\n', text, 'and its next reader is the caller')
        return text

    def sudo_hook(self, body):
        (self.repo / 'features/tool.six/apply.sh').write_text('#!/bin/sh\n' + body)
        self.ok('init', '--profiles', 'base,asks')

    def test_a_hook_that_needs_its_owner_reads_the_terminal_and_gives_it_back(self):
        self.sudo_hook('stty -echo < /dev/tty\nprintf "Password: " > /dev/tty\nIFS= read -r line < /dev/tty\n'
                       'stty echo < /dev/tty\necho "$line" > "$HOME/.six-line"\ntouch "$HOME/.six-ok"\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('problem     tool.six: drift: not set up; run `dotfiles apply --sudo`', p.stdout)

        text = self.at_a_terminal(self.command('apply', '--sudo'), [('Password: ', b'secret\n')])
        self.assertIn('status:0\n', text)
        self.assertEqual((self.home / '.six-line').read_text(), 'secret\n')
        self.assertNotIn('secret', text, 'the hook, not the run, decided what the terminal echoes')

    def test_a_hook_at_the_terminal_that_runs_out_of_time_is_ended_with_what_it_started(self):
        # It leaves echo off, as a password prompt that was killed does.
        self.sudo_hook('trap \'echo trapped > "$HOME/.six-trapped"; exit 0\' TERM\nstty -echo < /dev/tty\n'
                       'sleep 300 &\necho $! > "$HOME/.six-child"\nprintf "Password: " > /dev/tty\nwait\n')
        text = self.at_a_terminal(self.command('apply', '--sudo', '--hook-grace', '500ms'), [])
        self.assertIn('problem     tool.six: hooks.apply did not finish within 2s\n', text)
        self.assertIn('status:1\n', text)
        self.assertEqual((self.home / '.six-trapped').read_text(), 'trapped\n', 'the hook got SIGTERM first')
        child = int((self.home / '.six-child').read_text())

        def running():
            probe = subprocess.run(['kill', '-0', str(child)], capture_output=True, check=False)
            return probe.returncode == 0

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and running():
            time.sleep(0.05)
        self.assertFalse(running(), 'what the hook started ended with it')

    def test_interrupting_a_hook_at_the_terminal_ends_the_run(self):
        self.sudo_hook('printf "Password: " > /dev/tty\nIFS= read -r line < /dev/tty\ntouch "$HOME/.six-ok"\n')
        text = self.at_a_terminal(self.command('apply', '--sudo'), [('Password: ', b'\x03')])
        self.assertIn('dotfiles: tool.six: hooks.apply: interrupted at the terminal\n', text)
        self.assertIn('status:70\n', text)
        self.assertFalse((self.home / '.six-ok').exists())
        self.assertEqual((self.state / 'attention').read_text().splitlines()[0],
                         'apply did not finish: tool.six: hooks.apply: interrupted at the terminal')
        self.assertFalse(self.dotfiles('apply', '--lock-wait', '1s').stderr.count('another dotfiles run holds'),
                         'the interrupted run released the lock')

    def test_a_declared_directory_installs_what_git_tracks_and_nothing_else(self):
        five = self.repo / 'features/tool.five/home'
        scratch, draft, log = five / '.config/five/scratch', five / '.local/share/five/draft', five / '.config/five/debug.log'
        for path in (scratch, draft, log):
            path.write_text('not part of the revision\n')
        tracked = {'.config/one/config': 'one\n', '.config/five/config': 'five\n', '.config/five/sub/more': 'more\n',
                   '.local/share/five/data': 'data\n'}
        self.ok('init', '--profiles', 'base,dirs')
        self.ok('apply')
        self.assertEqual(self.installed(self.home), tracked, 'neither the untracked files nor the ignored one')

        waiting = [f'waiting     {path}: not installed until git tracks it' for path in (scratch, draft)]
        doctor = self.ok('doctor').stdout
        for line in waiting:
            self.assertIn(line, doctor)
        self.assertNotIn(str(log), doctor, 'git ignores it, so nothing waits for it')
        check = self.ok('check').stdout
        self.assertIn(f'note: {scratch} is not installed until git tracks it', check)
        self.assertNotIn(str(log), check)

        # The same revision exported, as sync checks an incoming commit: no
        # checkout, so every file in it is the revision's.
        export, home = self.path / 'export', self.path / 'elsewhere'
        export.mkdir()
        home.mkdir()
        tree = subprocess.run(['git', '-C', str(self.repo), 'write-tree'], env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()
        archive = subprocess.run(['git', '-C', str(self.repo), 'archive', tree], env=self.env, check=True,
                                 capture_output=True).stdout
        subprocess.run(['tar', '-x', '-C', str(export)], input=archive, check=True)
        env = dict(self.env, HOME=str(home), XDG_CONFIG_HOME=str(home / '.config'),
                   XDG_STATE_HOME=str(home / '.local/state'))
        for command in (['init', '--profiles', 'base,dirs'], ['apply']):
            p = subprocess.run([str(self.engine), command[0], '--home', str(home), '--repo', str(export), *command[1:]],
                               env=env, capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.installed(home), tracked, 'what the checkout installed')

        # Staging a file is how it joins the checkout's installation.
        subprocess.run(['git', '-C', str(self.repo), 'add', str(scratch)], env=self.env, check=True, capture_output=True)
        self.ok('apply')
        self.assertEqual(self.installed(self.home), dict(tracked, **{'.config/five/scratch': 'not part of the revision\n'}))
        self.assertNotIn(str(scratch), self.ok('doctor').stdout)

        # An entry git tracks nothing of stops the plan, as it would on every other machine.
        (self.repo / 'features/tool.five/feature.toml').write_text(
            'id = "tool.five"\ndescription = "five"\ncategory = "tools"\n\n[provides]\ncopy = [".local/share/five/draft"]\n')
        before = self.snapshot()
        p = self.dotfiles('apply')
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('tool.five: .local/share/five/draft: git tracks no file there', p.stderr)
        after = self.snapshot()
        after.pop(str(self.state / 'attention'), None)
        before.pop(str(self.state / 'attention'), None)
        self.assertEqual(after, before, 'a plan that fails changes nothing but the attention file')

    def test_a_feature_missing_a_required_setting_keeps_what_it_installed(self):
        machine = 'profiles = ["base", "needy"]\n'
        with_token = machine + '\n[settings]\n"three.token" = "secret"\n'
        copy, link = self.home / '.config/three/settings', self.home / '.config/four/config'
        teardowns, attention = self.home / '.three-teardowns', self.state / 'attention'
        self.machine.parent.mkdir(parents=True)
        self.machine.write_text(with_token)
        self.ok('apply')
        self.assertEqual(copy.read_text(), 'three\n')
        self.assertTrue(link.is_symlink())

        # The setting loses its value while both features stay enabled.
        self.machine.write_text(machine)
        waits = ('tool.three', 'left as it is until these settings have values: three.token')
        needs = ('tool.four', 'left as it is until tool.three, which it requires, can run')
        check = self.ok('check')
        for feature, reason in (waits, needs):
            self.assertIn(f'note: {feature} is {reason}\n', check.stdout)
        self.assertIn('ok: 1 features plan', check.stdout)
        for _ in range(2):
            p = self.dotfiles('apply')
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertEqual(p.stdout, ''.join(f'problem     {feature}: {reason}\n' for feature, reason in (needs, waits)))
            self.assertEqual(copy.read_text(), 'three\n', 'the copy stays')
            self.assertTrue(link.is_symlink(), 'and so does what requires the feature')
            self.assertFalse(teardowns.exists(), 'its teardown hook does not run')
            self.assertEqual(attention.read_text().splitlines(), [f'{feature}: {reason}' for feature, reason in (needs, waits)])
        rows = {r['id']: r for r in json.loads(self.ok('status', '--json').stdout)['features']}
        self.assertEqual((rows['tool.three']['enabled'], rows['tool.three']['held']), (True, waits[1].removeprefix('left as it is ')))
        self.assertNotIn('held', rows['tool.one'])

        # With the value back the run is clean again.
        self.machine.write_text(with_token)
        self.assertEqual(self.ok('apply').stdout, '')
        self.assertFalse(attention.exists())

        # Turning the features off is what removes them.
        self.machine.write_text('profiles = ["base"]\n')
        p = self.ok('apply')
        self.assertFalse(copy.exists())
        self.assertFalse(link.is_symlink())
        self.assertEqual(teardowns.read_text(), 'run\n')
        self.assertIn('teardown    tool.three', p.stdout)

    def test_an_apply_that_stops_early_says_so_where_the_owner_looks(self):
        attention = self.state / 'attention'
        self.ok('init', '--profiles', 'base')
        self.ok('apply')
        self.assertFalse(attention.exists())

        # What an earlier run left, and a manifest the next one cannot use.
        attention.write_text('tool.one: an earlier problem\n')
        self.machine.write_text('profiles = ["base", "nonesuch"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        lines = attention.read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith('apply did not finish: '), lines)
        self.assertIn('nonesuch', lines[0])

        self.machine.write_text('profiles = ["base"]\n')
        self.ok('apply')
        self.assertFalse(attention.exists(), 'a run that finishes with nothing left removes the notice')

    def test_a_report_that_cannot_be_written_is_a_failure(self):
        self.ok('init', '--profiles', 'base')
        unwritable = self.path / 'read-only'
        unwritable.write_text('')
        for command in ('check', 'status', 'apply'):
            with self.subTest(command=command), open(unwritable) as not_writable:
                p = subprocess.run(self.command(command), env=self.env, stdout=not_writable,
                                   stderr=subprocess.PIPE, text=True, timeout=60, check=False)
                self.assertEqual(p.returncode, 70, p.stderr)
                self.assertIn('dotfiles: writing output:', p.stderr)


@unittest.skipUnless(shutil.which('go'), 'Go required to build the engine')
class RealFeatures(EngineBinary):
    """The repository's own features and profiles, applied by the real engine to a fresh home."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.drive_exec = build_drive_exec(Path(cls.build.name) / 'drive-exec') if sys.platform == 'darwin' else None

    def setUp(self):
        super().setUp()
        if sys.platform == 'darwin':
            # Every macOS account has one; macos.spotlight's check would
            # otherwise see the LaunchAgent step create it after the hooks ran.
            (self.home / 'Library/Logs').mkdir(parents=True)
        # Never the Muxy installed on this computer: install_muxy() points
        # here at a stand-in.
        self.env['DOTFILES_MUXY_APP'] = str(self.path / 'no-muxy.app')
        self.muxy_settings = self.path / 'muxy-settings.json'
        # Nor this computer's Spotlight exclusion list, which macos.spotlight's
        # hooks read and change.
        self.env['SPOTLIGHT_EXCLUSIONS_STORE'] = str(self.path / 'spotlight-exclusions.json')
        # Nor this computer's Night Shift, which macos.night-shift's hooks set.
        self.stub_night_shift()
        self.stub_claude()
        # Never this computer's root-owned agent configs either: a system
        # root of the test's own, set up as `apply --sudo` leaves a Mac.
        self.system = self.path / 'system'
        self.env['DOTFILES_SYSTEM_ROOT'] = str(self.system)
        p = subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-agents'), 'install'], env=self.env,
                           capture_output=True, text=True, timeout=60, check=False)
        if p.returncode == 69:
            self.skipTest('bash 4 or later required by dotfiles-agents')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # drive-exec as a Mac has it once built from this checkout, so each
        # apply's hook finds it current instead of building it again.
        if self.drive_exec:
            shutil.copytree(self.drive_exec, self.home / '.local/libexec/drive-exec')

    def stub_claude(self):
        """A `claude plugin` that downloads nothing: it keeps the settings the
        real one writes and, in a file of its own, the version it installed.
        With CLAUDE_STUB_FAIL set, every call fails with that message."""
        cli = self.bin / 'claude'
        cli.write_text(f'''#!{sys.executable}
import json, os, pathlib, sys
if os.environ.get('CLAUDE_STUB_FAIL'):
    sys.exit(os.environ['CLAUDE_STUB_FAIL'])
home = pathlib.Path.home() / '.claude'
settings, versions = home / 'settings.json', home / 'stub-plugins.json'
config = json.loads(settings.read_text()) if settings.exists() else {{}}
installed = json.loads(versions.read_text()) if versions.exists() else {{}}
enabled = config.setdefault('enabledPlugins', {{}})
marketplaces = config.setdefault('extraKnownMarketplaces', {{}})
options = config.setdefault('pluginConfigs', {{}})
command, args = sys.argv[2], sys.argv[3:]
if command == 'marketplace':
    command, args = 'marketplace ' + args[0], args[1:]
pin = json.loads(pathlib.Path({str(CLAUDE_PLUGINS)!r}).read_text())
def pinned(plugin):
    name, marketplace = plugin.split('@')
    if marketplaces[marketplace]['source'] != pin['source']:
        sys.exit('claude: not the pinned plugin list')
    return pin['plugins'][name]['version']
if command == 'list':
    print(json.dumps([dict(id=p, version=v, scope='user', enabled=enabled[p]) for p, v in installed.items()]))
    sys.exit()
elif command == 'marketplace list':
    print(json.dumps([dict(name=name) for name in marketplaces]))
    sys.exit()
elif command == 'marketplace add':
    repo, ref = args[0].split('#')
    source = dict(source='github', repo=repo, ref=ref)
    if marketplaces.setdefault(pin['marketplace'], dict(source=source))['source'] != source:
        sys.exit("claude: its source doesn't match its extraKnownMarketplaces entry")
elif command == 'marketplace remove':
    del marketplaces[args[0]]
    for kept in (installed, enabled, options):
        for plugin in [p for p in kept if p.endswith('@' + args[0])]:
            del kept[plugin]
elif command == 'install':
    installed.setdefault(args[0], pinned(args[0]))
    enabled.setdefault(args[0], True)
    for option in args[2::2]:
        key, value = option.split('=', 1)
        value = dict(true=True, false=False).get(value, value)
        options.setdefault(args[0], dict(options={{}}))['options'][key] = value
elif command == 'update':
    installed[args[0]] = pinned(args[0])
elif command == 'enable':
    enabled[args[0]] = True
else:
    sys.exit('claude: unknown command')
home.mkdir(exist_ok=True)
settings.write_text(json.dumps(config, indent=2) + chr(10))
versions.write_text(json.dumps(installed))
''')
        cli.chmod(0o755)

    def install_muxy(self):
        """A stand-in for Muxy under the fresh home's ~/Applications, where the
        engine looks first: its `muxy config` keeps settings in a JSON file."""
        settings = self.muxy_settings
        settings.write_text(json.dumps({'appearance.dark_theme': 'Muxy', 'appearance.layout': 'project_focused'}))
        cli = self.home / 'Applications/Muxy.app/Contents/MacOS/muxy'
        cli.parent.mkdir(parents=True)
        cli.write_text(f'''#!{sys.executable}
import json, pathlib, sys, tomllib
state = pathlib.Path({str(settings)!r})
values = json.loads(state.read_text())
args = [a for a in sys.argv[1:] if a not in ('--json', '--')]
if args[:2] == ['config', 'list']:
    print(json.dumps(values))
elif args[:2] == ['config', 'set'] and len(args) == 4:
    values[args[2]] = tomllib.loads('v = ' + args[3])['v']
    state.write_text(json.dumps(values))
    print(json.dumps({{'key': args[2], 'applied': False}}))
elif args[:2] == ['config', 'unset'] and len(args) == 3:
    values.pop(args[2], None)
    state.write_text(json.dumps(values))
else:
    sys.exit('muxy: unknown command')
''')
        cli.chmod(0o755)
        self.env['DOTFILES_MUXY_APP'] = str(self.home / 'Applications/Muxy.app')

    def dotfiles(self, *args):
        return subprocess.run([str(self.engine), *args, '--home', str(self.home), '--repo', str(ROOT)],
                              env=self.env, capture_output=True, text=True, timeout=60, check=False)

    def converge(self, profiles):
        self.install_muxy()
        p = self.dotfiles('init', '--profiles', profiles)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        again = self.dotfiles('apply')
        self.assertEqual((again.returncode, again.stdout), (0, ''), 'a second apply changes nothing')
        doctor = self.dotfiles('doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        return (self.home / '.config/dotfiles/generated/Brewfile').read_text()

    def test_root_configs_wait_for_apply_sudo_and_the_shell_says_so(self):
        shutil.rmtree(self.system)  # a Mac before its first `apply --sudo`
        self.install_muxy()
        self.assertEqual(self.dotfiles('init', '--profiles', 'base,dev').returncode, 0)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        claude_home = self.system / 'Library/Application Support/ClaudeCode'
        if sys.platform != 'darwin':
            claude_home = self.system / 'etc/claude-code'
        claude = claude_home / 'managed-settings.d/50-dotfiles.json'
        tool_shell = claude_home / 'dotfiles-tool-shell.sh'
        codex = self.system / 'etc/codex/config.toml'
        self.assertIn(f'problem     agents.claude.bash: missing: {tool_shell} is missing; {claude} is missing; '
                      'run `dotfiles apply --sudo`', p.stdout)
        self.assertIn(f'problem     agents.codex.bash: missing: {codex} is missing; run `dotfiles apply --sudo`', p.stdout)
        attention = self.home / '.local/state/dotfiles/attention'
        self.assertEqual(attention.read_text().count('run `dotfiles apply --sudo`'), 2)
        notice = subprocess.run(['/bin/zsh', '-fc', f'source {ROOT}/features/dotfiles.sync/zshrc.zsh'],
                                env=self.env, capture_output=True, text=True, timeout=20, check=False)
        self.assertIn('dotfiles: 2 problem(s) need you; the first: agents.claude.bash: missing', notice.stderr)

        # The test's system root is writable, so dotfiles-agents needs no sudo.
        p = self.dotfiles('apply', '--sudo')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('hook        agents.codex.bash -> missing', p.stdout)
        self.assertTrue(claude.is_file() and tool_shell.is_file() and codex.is_file())
        self.assertFalse(attention.exists(), 'apply removes the notice once nothing needs the owner')
        self.assertEqual(self.dotfiles('doctor').returncode, 0)

        machine = self.home / '.config/dotfiles/machine.toml'
        machine.write_text(machine.read_text() + '\n[features]\ndisable = ["agents.codex.bash"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('problem     agents.codex.bash: turned off, and its teardown needs administrator rights; run `dotfiles apply --sudo`', p.stdout)
        self.assertTrue(codex.exists())
        p = self.dotfiles('apply', '--sudo')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('teardown    agents.codex.bash -> hooks.teardown', p.stdout)
        self.assertFalse(codex.exists())
        self.assertTrue(claude.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'Local Network privacy is macOS only')
    def test_the_local_network_allow_lists_wait_for_apply_sudo_then_for_a_restart(self):
        self.install_muxy()
        self.assertEqual(self.dotfiles('init', '--profiles', 'base').returncode, 0)
        machine = self.home / '.config/dotfiles/machine.toml'
        machine.write_text(machine.read_text() + '\n[features]\nenable = ["macos.local-network"]\n\n[settings]\n'
                           '"local_network.ethernet" = "192.0.2.0/24"\n"local_network.wifi" = "198.51.100.0/24"\n')
        plist = self.system.resolve() / 'Library/Preferences/com.apple.network.local-network.plist'

        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('problem     macos.local-network: missing: AllowedEthernetLocalNetworkAddresses is empty, '
                      'want 192.0.2.0/24; AllowedWiFiLocalNetworkAddresses is empty, want 198.51.100.0/24; '
                      'run `dotfiles apply --sudo`', p.stdout)
        self.assertFalse(plist.exists())

        # The test's system root is writable, so dotfiles-local-network needs no sudo.
        p = self.dotfiles('apply', '--sudo')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('hook        macos.local-network -> missing', p.stdout)
        self.assertEqual(plistlib.loads(plist.read_bytes()), {'AllowedEthernetLocalNetworkAddresses': ['192.0.2.0/24'],
                                                              'AllowedWiFiLocalNetworkAddresses': ['198.51.100.0/24']})
        doctor = self.dotfiles('doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        self.assertIn('waiting     macos.local-network: restart this Mac', doctor.stdout)
        self.assertEqual(self.dotfiles('apply').returncode, 0, 'a pending restart is not a problem')

        self.env['DOTFILES_BOOT_TIME'] = str(int(plist.stat().st_mtime) + 1)  # the Mac has restarted
        doctor = self.dotfiles('doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        self.assertNotIn('macos.local-network', doctor.stdout)

        machine.write_text(machine.read_text().replace('enable = ["macos.local-network"]', 'enable = []'))
        p = self.dotfiles('apply', '--sudo')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('teardown    macos.local-network -> hooks.teardown', p.stdout)
        self.assertEqual(plistlib.loads(plist.read_bytes()), {})

    def test_every_shell_names_helms_registry_config_which_apply_creates_once(self):
        self.converge('base')
        config = self.home / '.config/helm/registry/config.json'
        self.assertFalse(config.is_symlink(), 'helm registry login writes credentials into it')
        self.assertEqual(json.loads(config.read_text()), {'auths': {'registry.invalid': {}}})
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        env_sh = self.home / '.config/dotfiles/generated/env.sh'
        p = subprocess.run(['/bin/sh', '-c', '. "$1"; printf %s "$HELM_REGISTRY_CONFIG"', 'sh', str(env_sh)],
                           env={'HOME': str(self.home), 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True,
                           timeout=20, check=False)
        self.assertEqual((p.returncode, p.stdout), (0, str(config)), p.stderr)

        config.write_text('{"auths": {}}\n')  # emptied by hand: helm would reach the keychain again
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'problem     tool.helm: hooks.apply ran, and the check still reports drift: {config} names no registry',
                      p.stdout)
        self.assertEqual(config.read_text(), '{"auths": {}}\n', 'apply never rewrites the file')

        machine = self.home / '.config/dotfiles/machine.toml'
        machine.write_text(machine.read_text() + '\n[features]\ndisable = ["tool.helm"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(config.exists(), 'turning the feature off keeps the file and any logins in it')
        self.assertNotIn('HELM_REGISTRY_CONFIG', env_sh.read_text())

    def test_doctor_reports_an_xdg_config_home_it_does_not_install_into(self):
        self.converge('base')
        self.env['XDG_CONFIG_HOME'] = str(self.path / 'elsewhere')
        p = self.dotfiles('doctor')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('problem     XDG_CONFIG_HOME', p.stdout)

    def test_apply_refuses_without_a_machine_manifest(self):
        state = self.home / '.local/state/dotfiles'

        def installed():
            """Everything under home but the engine's own state directory."""
            return sorted(path for path in self.home.rglob('*')
                          if not path.is_relative_to(state) and not state.is_relative_to(path))

        before = installed()
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 2)
        self.assertIn('dotfiles init --profiles', p.stderr)
        self.assertEqual(installed(), before, 'nothing is installed or removed')
        self.assertTrue((state / 'attention').read_text().startswith('apply did not finish: no machine manifest at '),
                        'the next terminal says why')

    def test_check_plans_this_machine_without_touching_home(self):
        p = self.dotfiles('init', '--profiles', 'base,dev,desktop,server')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        before = sorted(self.home.rglob('*'))
        p = self.dotfiles('check')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(self.home.rglob('*')), before, 'check reads and writes nothing under home')
        machine = self.home / '.config/dotfiles/machine.toml'
        machine.write_text(machine.read_text() + '[features]\nenable = ["no.such-feature"]\n')
        p = self.dotfiles('check')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('no.such-feature', p.stderr)

    def test_a_machine_overrides_a_shared_muxy_setting_and_says_where_it_comes_from(self):
        self.install_muxy()
        p = self.dotfiles('init', '--profiles', 'base,desktop')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        machine = self.home / '.config/dotfiles/machine.toml'
        manifest = machine.read_text()
        machine.write_text(manifest + '\n[prefs]\n"muxy:terminal.font_size" = 13.0 # the small screen\n')

        check = self.dotfiles('check')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn('app setting: muxy:terminal.font_size = 13.0, from machine (tool.muxy shares 16.0)\n', check.stdout)
        self.assertIn('app setting: muxy:appearance.dark_theme = "Dracula", from tool.muxy\n', check.stdout)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(self.muxy_settings.read_text())['terminal.font_size'], 13.0)
        doctor = self.dotfiles('doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        self.assertIn('app-setting muxy:terminal.font_size = 13.0, from machine (tool.muxy shares 16.0)\n', doctor.stdout)
        status = self.dotfiles('status')
        self.assertRegex(status.stdout, r'muxy:terminal\.font_size +13\.0 +machine \(tool\.muxy shares 16\.0\)')
        rows = {r['id']: r for r in json.loads(self.dotfiles('status', '--json').stdout)['prefs']}
        self.assertEqual(rows['muxy:terminal.font_size'], {'id': 'muxy:terminal.font_size', 'value': 13.0,
                                                           'set_by': 'machine', 'feature': 'tool.muxy', 'shared': 16.0})
        self.assertEqual(rows['muxy:appearance.dark_theme']['set_by'], 'tool.muxy')

        machine.write_text(manifest + '\n[prefs]\n"muxy:terminal.font_size" = 12.0\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('update-pref muxy:terminal.font_size', p.stdout)
        self.assertEqual(json.loads(self.muxy_settings.read_text())['terminal.font_size'], 12.0)

        machine.write_text(manifest)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(self.muxy_settings.read_text())['terminal.font_size'], 16.0, 'back to the shared value')

        machine.write_text(manifest + '\n[prefs]\n"muxy:terminal.font_siz" = 13.0\n')
        p = self.dotfiles('check')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('[prefs] "muxy:terminal.font_siz": no feature owns this setting', p.stderr)
        status = self.dotfiles('status')
        self.assertEqual(status.returncode, 2, 'status reports the plan error')
        self.assertIn('tool.muxy', status.stdout, 'after showing what it can')
        self.assertIn('no feature owns this setting', status.stderr)

        # An override for a feature turned off here changes nothing and fails nothing.
        machine.write_text(manifest + '\n[features]\ndisable = ["tool.muxy"]\n\n[prefs]\n"muxy:terminal.font_size" = 13.0\n')
        check = self.dotfiles('check')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn(f'note: muxy:terminal.font_size: {machine} [prefs] sets it, but tool.muxy, which owns it, is off here, so it is ignored\n',
                      check.stdout)

        machine.write_text(manifest + '\n[features]\ndisable = ["tool.muxy"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(self.muxy_settings.read_text()), {'appearance.dark_theme': 'Muxy', 'appearance.layout': 'project_focused'},
                         'teardown puts back what Muxy had before dotfiles')

    def forget(self, *ids):
        # Flags go before the settings named.
        return subprocess.run([str(self.engine), 'forget', '--home', str(self.home), '--repo', str(ROOT), *ids],
                              env=self.env, capture_output=True, text=True, timeout=60, check=False)

    def test_an_uninstalled_muxy_keeps_its_earlier_values_until_forgotten(self):
        self.install_muxy()
        p = self.dotfiles('init', '--profiles', 'base,desktop')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.dotfiles('apply').returncode, 0)
        p = self.forget('muxy:appearance.dark_theme')
        self.assertEqual(p.returncode, 64, 'tool.muxy still owns it')

        shutil.rmtree(self.home / 'Applications/Muxy.app')  # uninstalled
        machine = self.home / '.config/dotfiles/machine.toml'
        machine.write_text(machine.read_text() + '\n[features]\ndisable = ["tool.muxy"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, 'an app that is not there is no failure: ' + p.stdout + p.stderr)
        doctor = self.dotfiles('doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        self.assertIn('waiting     muxy:appearance.dark_theme: app not available', doctor.stdout)
        self.assertIn('its value from before dotfiles, "Muxy", waits to be put back', doctor.stdout)

        p = self.forget('muxy:appearance.dark_theme')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, 'forget-pref muxy:appearance.dark_theme -> before dotfiles set it, it was "Muxy"\n')
        doctor = self.dotfiles('doctor')
        self.assertNotIn('muxy:appearance.dark_theme', doctor.stdout)
        self.assertIn('waiting     muxy:terminal.font_size', doctor.stdout, 'the others still wait')

    def test_a_desktop_machine_gets_a_working_shell_git_and_ssh(self):
        brewfile = self.converge('base,dev,desktop,server')
        self.assertIn('cask "', brewfile)
        self.assertIn('vscode "', brewfile)
        self.assertIn('tap "muxy-app/tap" # tool.muxy', brewfile)
        self.assertIn('cask "muxy-app/tap/muxy", trusted: true # tool.muxy', brewfile)
        for desk in ('cask "orbstack" # brew.dev-apps.personal', 'brew "kubectl-cnpg" # brew.homelab',
                     'cask "slack" # brew.apps', 'mas "Okta Verify"'):
            self.assertIn(desk, brewfile)
        env = (self.home / '.config/dotfiles/generated/env.sh').read_text()
        for setting in ('DOTFILES_SYNC_PUBLISH', 'DOTFILES_SYNC_AUX_REPOS', 'DOTFILES_CLAUDE_REMOTE_CONTROL',
                        'DOTFILES_CODEX_REMOTE_CONTROL'):
            self.assertIn(f"{setting}='true'", env, 'a personal desk publishes')
        shared = tomllib.loads((FEATURES / 'tool.muxy/muxy.toml').read_text())
        self.assertEqual(json.loads(self.muxy_settings.read_text()), shared | {'appearance.layout': 'project_focused'},
                         'the shared Muxy settings are set, and the rest of Muxy is left alone')
        for stub in ('.zshenv', '.zprofile', '.zshrc', '.zlogin', '.bashrc', '.bash_profile', '.gitconfig', '.ssh/config'):
            self.assertFalse((self.home / stub).is_symlink(), stub + ' is a local stub')
        self.assertTrue((self.home / '.config/zsh/00-init.zsh').is_symlink())
        self.assertFalse((self.home / '.config/zsh').is_symlink(), 'no directory is linked')
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'XDG_CONFIG_HOME': str(self.home / '.config')}
        p = subprocess.run(['/bin/zsh', '-lc', 'print -rn -- $PATH'], env=env, capture_output=True, text=True,
                           timeout=20, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith(str(self.home / '.local/bin') + ':'), p.stdout)
        (self.home / '.gitconfig.local').write_text('[user]\n\temail = machine@example.invalid\n')
        p = subprocess.run(['git', 'config', '--get', 'user.email'], cwd=self.home, env=env,
                           capture_output=True, text=True, check=False)
        self.assertEqual(p.stdout.strip(), 'machine@example.invalid', 'the machine-local file wins')
        with open(self.home / '.ssh/config', 'a') as f:
            f.write('Host appended.invalid\n    ControlMaster no\n')
        def ssh_option(host, option):
            p = subprocess.run(['/usr/bin/ssh', '-G', '-F', str(self.home / '.ssh/config'), host],
                               env=env, capture_output=True, text=True, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            return dict(line.split(' ', 1) for line in p.stdout.splitlines())[option]
        self.assertEqual(ssh_option('example.invalid', 'controlmaster'), 'auto', 'the shared defaults apply')
        self.assertEqual(ssh_option('appended.invalid', 'controlmaster'), 'false',
                         'a host an installer appends to ~/.ssh/config wins over the defaults')

    def test_a_dev_machine_gets_the_agent_launchers_and_subagents(self):
        self.converge('base,dev')
        for rel in ('.claude/agents/scout.md', '.claude/agents/reader.md', '.config/agent-delegation/policy.md',
                    '.claude/statusline-p10k.sh', '.claude/mcp/github-headers.sh',
                    '.local/bin/claude-subagent-economics', '.local/bin/agent-spend',
                    '.claude/references/upstream-writing.md'):
            self.assertTrue((self.home / rel).is_symlink(), rel)
        for rel in ('.codex/agents/scout.toml', '.codex/agents/reader.toml'):
            role = self.home / rel
            self.assertFalse(role.is_symlink(), f'{rel}: Codex refuses a role file that is a symlink')
            self.assertEqual(role.read_text(), (FEATURES / 'agents.delegation/home' / rel).read_text())
        launchers = 'claudemore claudemax' + (' gptmore gptmax' if sys.platform == 'darwin' else '')
        p = subprocess.run(['/bin/zsh', '-fc', f'source {self.home}/.config/dotfiles/generated/zshrc.zsh; whence -w {launchers}'],
                           env={'HOME': str(self.home), 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True,
                           timeout=20, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.count(': function'), len(launchers.split()), p.stdout)

    def test_claude_code_and_codex_read_one_copy_of_each_shared_skill(self):
        self.converge('base,dev')
        claude = self.home / '.claude/skills/domain-research'
        codex = self.home / '.codex/skills/domain-research'
        self.assertTrue((claude / 'SKILL.md').is_symlink(), 'linked file by file')
        self.assertTrue(codex.is_symlink(), 'one link to the folder')
        self.assertTrue((codex / 'SKILL.md').samefile(claude / 'SKILL.md'))
        self.assertTrue((codex / 'agents/openai.yaml').samefile(claude / 'agents/openai.yaml'))

    def test_a_host_profile_sets_its_values(self):
        self.converge('base,dev,desktop,studio')
        env = (self.home / '.config/dotfiles/generated/env.sh').read_text()
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH='/Volumes/E2TB/cache/ms-playwright'", env)
        self.assertIn("GO_EXTRA_BUILD_CACHES='/Volumes/E2TB2/cache/go/build'", env)

    def agent(self, label):
        return self.home / 'Library/LaunchAgents' / f'{label}.plist'

    def test_every_mac_runs_the_sync_and_update_jobs(self):
        self.converge('base')
        for label in ('com.dotfiles.sync', 'com.dotfiles.update', 'com.ashtonian.disk-hygiene'):
            installed = self.agent(label).read_text()
            self.assertIn(f'<string>{self.home}/.dotfiles/', installed, '$HOME is this home')
            self.assertNotIn('$HOME', installed)
            self.assertEqual((self.launchd / label).read_text(), installed, label + ' is loaded from it')
        for logs in ('disk-hygiene', 'dotfiles'):
            self.assertTrue((self.home / 'Library/Logs' / logs).is_dir(), 'launchd does not create log directories')
        self.assertFalse(self.agent('com.ashtonian.codex-remote-control').exists(), 'agents.codex is a dev feature')

    def test_every_launch_agent_logs_under_the_home_directory(self):
        """/tmp is shared: another account could read a log there, or put a link in its place."""
        templates = sorted(FEATURES.glob('*/launchagents/*.plist'))
        self.assertGreater(len(templates), 10)
        for template in templates:
            job = plistlib.loads(template.read_bytes())
            for key in ('StandardOutPath', 'StandardErrorPath'):
                with self.subTest(template=template.name, key=key):
                    self.assertTrue(job.get(key, '').startswith('$HOME/'), job.get(key))

    @unittest.skipUnless(sys.platform == 'darwin', 'drive-exec is macOS only')
    def test_a_fresh_mac_builds_drive_exec_and_starts_the_drive_jobs_under_it(self):
        shutil.rmtree(self.home / '.local/libexec/drive-exec')
        # This computer's build cache, so the hook's build is not a cold one.
        self.env['GOCACHE'] = subprocess.run(['go', 'env', 'GOCACHE'], capture_output=True, text=True,
                                             check=True, timeout=30).stdout.strip()
        self.install_muxy()
        self.assertEqual(self.dotfiles('init', '--profiles', 'base').returncode, 0)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        exe = self.home / '.local/libexec/drive-exec/drive-exec'
        self.assertIn('hook        macos.drive-access -> missing', p.stdout)
        self.assertTrue(os.access(exe, os.X_OK))

        args = json.loads(subprocess.run(
            ['plutil', '-extract', 'ProgramArguments', 'json', '-o', '-', str(self.agent('com.ashtonian.disk-hygiene'))],
            capture_output=True, text=True, check=True, timeout=30).stdout)
        self.assertEqual(args, [str(exe), f'{self.home}/.dotfiles/bin/disk-hygiene'],
                         'the job starts under drive-exec, installed in the same run')
        again = self.dotfiles('apply')
        self.assertEqual((again.returncode, again.stdout), (0, ''), 'the build is current, so the hook does nothing')

    def test_an_agent_waits_for_its_setup_and_goes_with_it(self):
        self.converge('base,dev,desktop')
        enrolled = self.home / '.local/share/otel-agent'
        doctor = self.dotfiles('doctor')
        self.assertIn(f'waiting     com.ashtonian.otel-agent: installs once {enrolled}/endpoint exists', doctor.stdout)
        self.assertFalse(self.agent('com.ashtonian.otel-agent').exists())

        enrolled.mkdir(parents=True)
        for name in ('endpoint', 'token', 'host'):
            (enrolled / name).write_text('x\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('load        ' + str(self.agent('com.ashtonian.otel-agent')), p.stdout)
        self.assertTrue((self.launchd / 'com.ashtonian.otel-agent').exists())

        (enrolled / 'host').unlink()
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(self.agent('com.ashtonian.otel-agent').exists())
        self.assertFalse((self.launchd / 'com.ashtonian.otel-agent').exists(), 'unloaded too')

    @unittest.skipUnless(sys.platform == 'darwin', 'macos.host-metrics is a macOS feature')
    def test_hardware_metrics_are_an_overlays_choice_and_wait_for_enrollment(self):
        brewfile = self.converge('base,dev,desktop')
        self.assertNotIn('# macos.host-metrics', brewfile, 'no public profile turns it on')
        machine = self.home / '.config/dotfiles/machine.toml'
        manifest = machine.read_text()
        machine.write_text(manifest + '\n[features]\nenable = ["macos.host-metrics"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        brewfile = (self.home / '.config/dotfiles/generated/Brewfile').read_text()
        for formula in ('node_exporter', 'macmon', 'smartmontools'):
            self.assertIn(f'brew "{formula}" # macos.host-metrics', brewfile)
        fragment = self.home / '.config/otel-agent/conf.d/host-metrics.yaml'
        self.assertEqual(fragment.resolve(), FEATURES / 'macos.host-metrics/home' / fragment.relative_to(self.home))
        self.assertTrue((self.home / '.config/otel-agent/config.yaml').is_symlink(), 'beside the collector config')
        env = (self.home / '.config/dotfiles/generated/env.sh').read_text()
        for name, value in (('HOST_METRICS_NODE_EXPORTER_PORT', 9100), ('HOST_METRICS_MACMON_PORT', 9101),
                            ('HOST_METRICS_SMART_INTERVAL', 300), ('HOST_METRICS_SMARTCTL_TIMEOUT', 60),
                            ('HOST_METRICS_SMARTCTL_KILL_AFTER', 5)):
            self.assertIn(f"{name}='{value}'; export {name}", env)
        self.assertTrue((self.home / '.local/state/host-metrics/targets').is_dir(), 'the apply hook made it')
        labels = ('com.ashtonian.node-exporter', 'com.ashtonian.macmon', 'com.ashtonian.host-metrics')
        doctor = self.dotfiles('doctor').stdout
        for label in labels:
            self.assertIn(f'waiting     {label}: installs once', doctor, 'until otel-agent is enrolled')
            self.assertFalse(self.agent(label).exists())

        # Turned off: its link, jobs and state go; the collector config stays.
        state = self.home / '.local/state/host-metrics/targets'
        (state / 'node-exporter.json').write_text('[]\n')
        (self.home / 'Library/Logs/host-metrics').mkdir(parents=True)
        machine.write_text(manifest)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(fragment.exists() or fragment.is_symlink())
        self.assertFalse((self.home / '.local/state/host-metrics').exists())
        self.assertFalse((self.home / 'Library/Logs/host-metrics').exists())
        self.assertTrue((self.home / '.config/otel-agent/config.yaml').is_symlink())

    @unittest.skipUnless(sys.platform == 'darwin', 'tool.muxy is a macOS feature')
    def test_a_desktop_mac_gets_muxy_from_the_app_and_its_server_list_job(self):
        brewfile = self.converge('base,dev,desktop')  # with the stand-in Muxy
        self.assertIn('brew "python" # tool.muxy', brewfile, 'muxy-reconcile needs tomllib')
        for name in ('muxy', 'muxy-reconcile'):
            link = self.home / '.local/bin' / name
            self.assertEqual(link.resolve(), FEATURES / 'tool.muxy/home/.local/bin' / name)
        label = 'com.ashtonian.muxy-reconcile'
        ready = Path('/Applications/Muxy.app').exists() and Path('/opt/homebrew/bin/python3').exists()
        if ready:
            installed = self.agent(label).read_text()
            self.assertIn(f'<string>{self.home}/.local/bin/muxy-reconcile</string>', installed)
            self.assertIn(f'<string>{self.home}/.config/muxy/servers.d</string>', installed)
            self.assertTrue((self.launchd / label).exists(), 'loaded')
            self.assertTrue((self.home / 'Library/Logs/muxy-reconcile').is_dir())
        else:
            self.assertFalse(self.agent(label).exists(), 'it waits for the app and python3')
            self.assertIn(f'waiting     {label}: installs once', self.dotfiles('doctor').stdout)

        env_sh = self.home / '.config/dotfiles/generated/env.sh'
        self.assertIn("MUXY_RECONCILE_MODE='apply'; export MUXY_RECONCILE_MODE # muxy.reconcile", env_sh.read_text(),
                      'every Mac writes its server list unless its machine.toml says report')
        machine = self.home / '.config/dotfiles/machine.toml'
        manifest = machine.read_text()
        self.assertNotIn('[settings]', manifest)
        machine.write_text(manifest + '\n[settings]\n"muxy.reconcile" = "aply"\n')
        check = self.dotfiles('check')
        self.assertEqual(check.returncode, 2, check.stdout + check.stderr)
        self.assertIn('setting "muxy.reconcile": want one of report, apply, got "aply"', check.stderr)
        machine.write_text(manifest + '\n[settings]\n"muxy.reconcile" = "report"\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("MUXY_RECONCILE_MODE='report'", env_sh.read_text())

    @unittest.skipUnless(sys.platform == 'darwin', 'tool.muxy is a macOS feature')
    def test_a_muxy_installed_by_muxy_is_left_alone_while_its_server_copy_is_there(self):
        # What Muxy's "Install muxy-server" leaves: its own copy, which a
        # running muxy-server executes from, and a link into it.
        copy = self.home / '.local/bin/.muxy'
        own = copy / 'pair-2.1.0.abcdef/muxy'
        own.parent.mkdir(parents=True)
        own.write_text('#!/bin/sh\n')
        (copy / 'current').symlink_to('pair-2.1.0.abcdef')
        link = self.home / '.local/bin/muxy'
        link.symlink_to('.muxy/current/muxy')
        held = f'waiting     {link}: left alone while {copy} exists\n'
        self.install_muxy()

        p = self.dotfiles('init', '--profiles', 'base,dev,desktop')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(os.readlink(link), '.muxy/current/muxy', 'left as it was')
        self.assertEqual(own.read_text(), '#!/bin/sh\n')
        self.assertTrue((self.home / '.local/bin/muxy-reconcile').is_symlink(), 'the rest of the feature applies')
        doctor = self.dotfiles('doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        self.assertIn(held, doctor.stdout)

        # Even with the link gone, its place stays empty while the copy is there.
        link.unlink()
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(link.exists() or link.is_symlink())

        # After a planned server restart the copy is moved aside, and apply links the wrapper.
        copy.rename(self.path / 'muxy-server-copy')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(link.resolve(), FEATURES / 'tool.muxy/home/.local/bin/muxy')

    def test_apply_takes_over_the_retired_installers_agents(self):
        stale = '<?xml version="1.0"?>\n<plist version="1.0"><dict><key>Label</key><string>{}</string></dict></plist>\n'
        self.agent('x').parent.mkdir(parents=True)
        for label in ('com.dotfiles.sync', 'com.ashtonian.codex-remote-control'):
            self.agent(label).write_text(stale.format(label))
            self.loaded(label)
        p = self.dotfiles('init', '--profiles', 'base')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('<key>StartInterval</key>', self.agent('com.dotfiles.sync').read_text())
        self.assertIn('<key>StartInterval</key>', (self.launchd / 'com.dotfiles.sync').read_text(), 'reloaded')
        self.assertFalse(self.agent('com.ashtonian.codex-remote-control').exists(), 'its feature is off here')
        self.assertFalse((self.launchd / 'com.ashtonian.codex-remote-control').exists())

    def test_the_work_machine_gets_dev_apps_and_nothing_personal(self):
        brewfile = self.converge('base,dev,work')
        self.assertIn('cask "visual-studio-code"', brewfile)
        for personal in ('cask "orbstack"', 'talosctl', 'cask "slack"', 'cask "1password"', 'mas "Okta Verify"',
                         'mas "StopTheMadness Pro"', 'cask "spotify"', 'cask "steam"', 'mas "Day One"',
                         'wakatime', 'rescuetime'):
            self.assertNotIn(personal, brewfile, 'its applications come from the client overlay')
        env = (self.home / '.config/dotfiles/generated/env.sh').read_text()
        for setting in ('DOTFILES_SYNC_PUBLISH', 'DOTFILES_SYNC_AUX_REPOS', 'DOTFILES_CLAUDE_REMOTE_CONTROL',
                        'DOTFILES_CODEX_REMOTE_CONTROL'):
            self.assertIn(f"{setting}='false'", env)
        for home_cluster in ('.config/opencode/opencode.jsonc', '.config/otel-agent/config.yaml'):
            self.assertFalse((self.home / home_cluster).exists(), home_cluster)
        self.assertFalse((self.home / '.mackup.cfg').exists())
        self.assertTrue((self.home / '.claude/CLAUDE.md').is_symlink(), 'dev features are on')
        self.assertEqual(json.loads(self.muxy_settings.read_text())['appearance.dark_theme'], 'Muxy',
                         'Muxy is a desktop feature')

    def test_claude_code_keeps_its_own_settings_and_takes_the_theme(self):
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('{\n  "hooks": {\n    "Stop": []\n  },\n  "theme": "dark-ansi"\n}\n')
        self.converge('base,dev')
        shared = tomllib.loads((FEATURES / 'agents.claude/claude.toml').read_text())
        pin = json.loads(CLAUDE_PLUGINS.read_text())
        options = pin['plugins']['prismantis']['options']
        plugins = {'enabledPlugins': {'prismantis@dracula-stream': True, 'dracula-stream@dracula-stream': True},
                   'extraKnownMarketplaces': {'dracula-stream': {'source': pin['source']}},
                   'pluginConfigs': {'prismantis@dracula-stream': {'options': options}}}
        self.assertEqual(json.loads(settings.read_text()),
                         {'hooks': {'Stop': []}, 'theme': 'custom:dracula'} | shared | plugins,
                         "the shared keys and the theme's plugins are set and the machine's own hooks stay")
        self.assertTrue(settings.read_text().startswith('{\n  "hooks": {\n    "Stop": []\n  },\n  "theme": "custom:dracula",\n'),
                        'keys already there keep their order and formatting')
        theme = self.home / '.claude/themes/dracula.json'
        self.assertFalse(theme.is_symlink(), 'Claude Code rewrites its themes, so the theme is a managed copy')
        self.assertEqual(json.loads(theme.read_text())['name'], 'Dracula')
        style = self.home / f'.claude/output-styles/{shared["outputStyle"]}.md'
        self.assertIn(f'name: {shared["outputStyle"]}\n', style.read_text(), 'outputStyle names an installed style')

        machine = self.home / '.config/dotfiles/machine.toml'
        machine.write_text(machine.read_text() + '[features]\ndisable = ["agents.claude.theme"]\n')
        p = self.dotfiles('apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('restore-pref claude:theme -> "dark-ansi"', p.stdout)
        self.assertEqual(json.loads(settings.read_text())['theme'], 'dark-ansi', 'disabling it puts back what was there')
        self.assertFalse(theme.exists())
        for key in plugins:
            self.assertEqual(json.loads(settings.read_text())[key], {}, 'and takes the plugins with it')

    def test_the_theme_check_reports_why_claude_failed(self):
        self.converge('base,dev')
        self.env['CLAUDE_STUB_FAIL'] = 'claude: no plugin list today'
        p = self.dotfiles('doctor')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('agents.claude.theme -> error: claude plugin list: exit 1: claude: no plugin list today', p.stdout)

    def test_the_theme_puts_its_plugins_back_at_the_pinned_commit_versions_and_options(self):
        self.converge('base,dev')
        versions = self.home / '.claude/stub-plugins.json'
        settings = self.home / '.claude/settings.json'
        mod, painter = 'dracula-stream@dracula-stream', 'prismantis@dracula-stream'
        pinned = json.loads(versions.read_text())
        wanted = json.loads(settings.read_text())
        source = wanted['extraKnownMarketplaces']['dracula-stream']['source']

        def older():
            versions.write_text(json.dumps(pinned | {mod: '0.1.0'}))

        def disabled():
            settings.write_text(json.dumps(wanted | {'enabledPlugins': {mod: True, painter: False}}))

        def elsewhere():
            moved = {'dracula-stream': {'source': source | {'ref': '0' * 40}}}
            settings.write_text(json.dumps(wanted | {'extraKnownMarketplaces': moved}))

        def restyled():
            own = wanted['pluginConfigs'][painter]['options'] | {'theme': 'nord', 'latex': True}
            settings.write_text(json.dumps(wanted | {'pluginConfigs': {painter: {'options': own}}}))

        for change, detail in ((older, f'is 0.1.0, not {pinned[mod]}'), (disabled, 'is disabled'),
                               (elsewhere, f"does not come from {source['repo']}"),
                               (restyled, 'options differ: theme')):
            with self.subTest(change.__name__):
                change()
                p = self.dotfiles('apply')
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn(detail, p.stdout)
                self.assertEqual(json.loads(versions.read_text()), pinned)
                now = json.loads(settings.read_text())
                self.assertEqual(now['enabledPlugins'], {mod: True, painter: True})
                self.assertEqual(now['extraKnownMarketplaces'], wanted['extraKnownMarketplaces'])
                options = now['pluginConfigs'][painter]['options']
                self.assertEqual(options, options | wanted['pluginConfigs'][painter]['options'])
        self.assertTrue(options['latex'], "an option the feature doesn't set is the machine's own")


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


class CaskFlags:
    """Quarantine flags and code signatures as a cask release carries them."""

    # Flagged user-approved (0x40), so a copy left quarantined by a regression
    # runs without raising a Gatekeeper dialog on the Mac running the suite.
    QUARANTINE = '01c1;6b1ceea1;Fixture;00000000-0000-0000-0000-000000000000'

    # codesign as it checks a requirement: each file's signature is a line of
    # properties under signatures/. Like codesign, --check-notarization alone
    # fails nothing; only the clauses the requirement names do. Without -R it
    # exits DOTFILES_TEST_CODESIGN; with -R it first sleeps
    # DOTFILES_TEST_CODESIGN_SLEEP seconds and runs the shell command
    # DOTFILES_TEST_CODESIGN_HOOK, each when set.
    CODESIGN = r"""printf "%s\0" "$@" >> @AUDIT@; printf "\n" >> @AUDIT@
req=
for arg; do case $arg in -R=*) req=${arg#-R=} ;; esac; file=$arg; done
[ -n "$req" ] || exit "${DOTFILES_TEST_CODESIGN:-0}"
[ -z "${DOTFILES_TEST_CODESIGN_SLEEP:-}" ] || sleep "$DOTFILES_TEST_CODESIGN_SLEEP"
[ -z "${DOTFILES_TEST_CODESIGN_HOOK:-}" ] || sh -c "$DOTFILES_TEST_CODESIGN_HOOK"
sig=" $(cat "@SIGS@/$(basename "$file")" 2>/dev/null) "
has() { case $sig in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
case $req in *notarized*) has notarized || exit 3 ;; esac
case $req in *1.2.840.113635.100.6.2.6*1.2.840.113635.100.6.1.13*) has devid || exit 3 ;; esac
case $req in *'subject.OU] = "'*) team=${req##*subject.OU] = \"}; has "team=${team%%\"*}" || exit 3 ;; esac
exit 0"""

    def stub_codesign(self):
        """Install the codesign above; returns a function listing its calls' arguments."""
        audit = self.path / 'codesign-audit'
        signatures = self.path / 'signatures'
        signatures.mkdir(exist_ok=True)
        self.cli('codesign', self.CODESIGN.replace('@AUDIT@', str(audit)).replace('@SIGS@', str(signatures)))
        return lambda: [line.split('\0')[:-1] for line in audit.read_text().splitlines()] if audit.exists() else []

    def sign(self, name, properties):
        (self.path / 'signatures' / name).write_text(properties)

    def quarantine(self, path, link=False):
        subprocess.run(['xattr', *(['-s'] if link else []), '-w', 'com.apple.quarantine', self.QUARANTINE, path],
                       check=True)

    # bin/unquarantine's TEAMS: the team each tool's publisher signs with.
    TEAMS: Final = {'codex': '2DC432GLL2', 'opencode': '5NZ4Q7NXJ4'}

    def flagged_release(self, release, tool, team=None):
        """A release as Homebrew leaves a cask: the tool and a helper notarized
        Developer ID programs of TEAM (the tool's publisher's unless given), a
        data file, every file quarantined."""
        team = team or self.TEAMS[tool]
        (release / 'bin').mkdir(parents=True)
        (release / 'resources').mkdir()
        shutil.copy('/usr/bin/true', release / 'bin' / tool)
        shutil.copy('/usr/bin/true', release / 'resources/helper')
        (release / 'resources/data.json').write_text('{}')
        for file in (release / 'bin' / tool, release / 'resources/helper', release / 'resources/data.json'):
            self.quarantine(file)
        for name in (tool, 'helper'):
            self.sign(name, f'devid notarized team={team}')

    def quarantined_files(self, root):
        found = subprocess.run(['find', root, '-type', 'f', '-xattrname', 'com.apple.quarantine'],
                               capture_output=True, text=True, check=True)
        return found.stdout.split()

    def quarantined(self, root):
        """The flagged files and directories under root, as sorted paths relative to it."""
        found = subprocess.run(['find', root, '-xattrname', 'com.apple.quarantine'],
                               capture_output=True, text=True, check=True)
        return sorted(os.path.relpath(path, root) for path in found.stdout.splitlines())


@unittest.skipUnless(sys.platform == 'darwin', 'APFS clones and codesign are macOS-only')
class StableExec(CaskFlags, Fixture):
    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.prefix = self.path / 'homebrew'
        (self.prefix / 'bin').mkdir(parents=True)
        self.env.update(HOME=str(self.home), HOMEBREW_PREFIX=str(self.prefix))
        self.cli('codesign', 'exit "${DOTFILES_TEST_CODESIGN:-0}"')
        self.libexec = self.home / '.local/libexec'

    def executable(self, path):
        path.parent.mkdir(parents=True)
        path.write_text('#!/bin/sh\necho "ran $*"\n')
        path.chmod(0o755)

    def release(self):
        self.executable(self.prefix / 'Cellar/opencode/1.0/bin/opencode')
        (self.prefix / 'bin/opencode').symlink_to('../Cellar/opencode/1.0/bin/opencode')

    def run_stable(self, *args):
        return subprocess.run(['/bin/zsh', '-f', str(ROOT / 'bin/stable-exec'), *args], cwd=self.path,
                              env=self.env, capture_output=True, text=True, timeout=20, check=False)

    def test_missing_tool_is_unavailable_and_copies_nothing(self):
        p = self.run_stable('opencode')
        self.assertEqual(p.returncode, 69, p.stderr)
        self.assertFalse(self.libexec.exists())

    def test_link_outside_a_release_is_refused(self):
        self.executable(self.prefix / 'opt/opencode/bin/opencode')
        (self.prefix / 'bin/opencode').symlink_to(self.prefix / 'opt/opencode/bin/opencode')
        p = self.run_stable('opencode')
        self.assertEqual(p.returncode, 69, p.stderr)
        self.assertFalse(self.libexec.exists())

    def test_release_runs_from_the_stable_copy(self):
        self.release()
        p = self.run_stable('opencode', 'a', 'b')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), 'ran a b')
        self.assertTrue((self.libexec / 'opencode-stable/bin/opencode').exists())

    def test_failed_signature_check_leaves_no_partial_copy(self):
        self.release()
        self.env['DOTFILES_TEST_CODESIGN'] = '1'
        p = self.run_stable('opencode')
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse((self.libexec / 'opencode-stable').exists())
        self.assertEqual([c.name for c in self.libexec.iterdir() if '.new.' in c.name], [])

    def cask(self):
        """A notarized cask release as Homebrew leaves it, every file quarantined."""
        calls = self.stub_codesign()
        self.flagged_release(self.prefix / 'Caskroom/opencode/2.0', 'opencode')
        (self.prefix / 'bin/opencode').symlink_to('../Caskroom/opencode/2.0/bin/opencode')
        return calls

    def test_a_notarized_cask_runs_from_a_copy_without_the_quarantine_flag(self):
        calls = self.cask()
        p = self.run_stable('opencode')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.quarantined(self.libexec / 'opencode-stable'), ['resources/data.json'],
                         'the programs are clear; data was never checked and keeps its flag')
        self.assertEqual(len(self.quarantined_files(self.prefix / 'Caskroom')), 3, 'the release keeps its flags')
        self.assertTrue([c for c in calls() if '--check-notarization' in c])

    def test_a_cask_that_fails_the_check_is_not_copied_or_run(self):
        self.cask()
        self.sign('helper', 'devid')
        p = self.run_stable('opencode')
        self.assertEqual(p.returncode, 77, p.stderr)
        self.assertIn('resources/helper', p.stderr)
        self.assertIn('Caskroom/opencode/2.0 failed the check above; not running it', p.stderr)
        self.assertFalse((self.libexec / 'opencode-stable').exists())
        self.assertEqual([c.name for c in self.libexec.iterdir() if '.new.' in c.name], [])

    def test_a_refresh_ended_by_a_signal_leaves_no_partial_copy(self):
        self.cask()
        self.env['DOTFILES_TEST_CODESIGN_SLEEP'] = '2'
        refresh = subprocess.Popen(['/bin/zsh', '-f', str(ROOT / 'bin/stable-exec'), 'opencode'], cwd=self.path,
                                   env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        partial = self.libexec / 'opencode-stable.new'
        for _ in range(100):
            if partial.exists():
                break
            time.sleep(0.05)
        self.assertTrue(partial.exists())
        refresh.terminate()
        self.assertEqual(refresh.wait(timeout=20), 143)
        self.assertEqual(sorted(c.name for c in self.libexec.iterdir()), ['opencode-stable.lock'])

    def test_a_refresh_removes_what_killed_refreshes_left(self):
        self.cask()
        for leftover in ('opencode-stable.new', 'opencode-stable.new.4242'):
            (self.libexec / leftover / 'bin').mkdir(parents=True)
        p = self.run_stable('opencode')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(sorted(c.name for c in self.libexec.iterdir()), ['opencode-stable', 'opencode-stable.lock'])

    def test_a_copy_left_quarantined_is_replaced(self):
        self.cask()
        stable = self.libexec / 'opencode-stable'
        stable.parent.mkdir(parents=True)
        subprocess.run(['cp', '-Rc', self.prefix / 'Caskroom/opencode/2.0', stable], check=True)
        self.assertIn('bin/opencode', self.quarantined(stable))
        p = self.run_stable('opencode')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.quarantined(stable), ['resources/data.json'])
        replaced = (stable / 'bin/opencode').stat().st_ino
        self.assertEqual(self.run_stable('opencode').returncode, 0)
        self.assertEqual((stable / 'bin/opencode').stat().st_ino, replaced,
                         'flagged data does not make the copy stale: only the program\'s flag does')


@unittest.skipUnless(sys.platform == 'darwin', 'quarantine flags and codesign are macOS-only')
class Unquarantine(CaskFlags, Fixture):
    def setUp(self):
        super().setUp()
        self.calls = self.stub_codesign()
        self.release = self.path / 'Caskroom/opencode/2.0'

    def run_unquarantine(self, *args):
        return subprocess.run(['/bin/zsh', '-f', str(ROOT / 'bin/unquarantine'), *args], env=self.env,
                              capture_output=True, text=True, timeout=20, check=False)

    def test_the_programs_of_a_notarized_release_are_cleared(self):
        self.flagged_release(self.release, 'opencode')
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.quarantined(self.release), ['resources/data.json'],
                         'a flagged file that is no program was never checked, and keeps its flag')
        self.assertIn(f'cleared the quarantine flag from 2 entries of {self.release.resolve()} '
                      f'(team {self.TEAMS["opencode"]}); not programs, so still flagged: 1', p.stderr)
        notarized = sorted(Path(c[-1]).name for c in self.calls() if '--check-notarization' in c)
        self.assertEqual(notarized, ['helper', 'opencode'], 'every Mach-O file, and only those')

    def test_each_tool_must_be_signed_by_its_publishers_team(self):
        for tool, team in self.TEAMS.items():
            with self.subTest(tool=tool):
                release = self.path / f'Caskroom/{tool}/1.0'
                self.flagged_release(release, tool)
                self.sign('helper', 'devid notarized team=ZZZZZ99999')
                p = self.run_unquarantine(tool, str(release))
                self.assertEqual(p.returncode, 77, p.stderr)
                self.assertIn(f'resources/helper in {release.resolve()} is not a notarized Developer ID program '
                              f'of team {team}', p.stderr)
                self.assertEqual(len(self.quarantined_files(release)), 3, 'nothing is cleared')
                self.sign('helper', f'devid notarized team={team}')
                p = self.run_unquarantine(tool, str(release))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.quarantined(release), ['resources/data.json'])

    def test_a_tool_with_no_listed_team_is_refused(self):
        """Without a team any notarized Developer ID program would pass, so a
        new caller cannot skip the pin by leaving its tool out of TEAMS."""
        release = self.path / 'Caskroom/fixture/2.0'
        self.flagged_release(release, 'fixture', team='ABCDE12345')
        for flagged in (True, False):
            with self.subTest(flagged=flagged):
                if not flagged:
                    subprocess.run(['xattr', '-dr', 'com.apple.quarantine', release], check=True)
                p = self.run_unquarantine('fixture', str(release))
                self.assertEqual(p.returncode, 64, p.stderr)
                self.assertIn('unquarantine: no signing team is listed for fixture; add its publisher\'s Developer ID '
                              'team to TEAMS in ', p.stderr)
                self.assertEqual(len(self.quarantined_files(release)), 3 if flagged else 0, 'nothing is cleared')
                self.assertEqual(self.calls(), [], 'nothing was checked')

    def test_a_program_without_a_notarization_ticket_or_developer_id_is_refused(self):
        for signature in ('devid team=ABCDE12345', 'notarized team=ABCDE12345', ''):
            with self.subTest(signature=signature):
                shutil.rmtree(self.release, ignore_errors=True)
                self.flagged_release(self.release, 'opencode')
                self.sign('helper', signature)
                p = self.run_unquarantine('opencode', str(self.release))
                self.assertEqual(p.returncode, 77, p.stderr)
                self.assertIn('resources/helper', p.stderr)
                self.assertEqual(len(self.quarantined_files(self.release)), 3)

    def test_a_release_replaced_during_the_check_keeps_its_flags(self):
        self.flagged_release(self.release, 'opencode')
        data = self.release / 'resources/data.json'
        # A reinstall of the same version while codesign runs: a new file, flagged.
        swap = (f'[ -e "{self.path}/swapped" ] || {{ touch "{self.path}/swapped"; '
                f'printf "{{}}" > "{data}.new" && xattr -w com.apple.quarantine "{self.QUARANTINE}" "{data}.new" '
                f'&& mv "{data}.new" "{data}"; }}')
        self.env['DOTFILES_TEST_CODESIGN_HOOK'] = swap
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual(p.returncode, 75, p.stderr)
        self.assertIn(f'{self.release.resolve()} changed during the check; leaving the release quarantined', p.stderr)
        self.assertEqual(len(self.quarantined_files(self.release)), 3, 'nothing is cleared')
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.quarantined(self.release), ['resources/data.json'])

    def test_an_unsigned_fat64_program_is_checked(self):
        self.flagged_release(self.release, 'opencode')
        fat64 = self.release / 'resources/fat64'
        fat64.write_bytes(b'\xca\xfe\xba\xbf' + bytes(60))
        self.quarantine(fat64)
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual(p.returncode, 77, p.stderr)
        self.assertIn('resources/fat64', p.stderr)

    def test_a_tool_that_is_not_a_program_inside_the_release_is_refused(self):
        def script(tool):
            tool.write_text('#!/bin/sh\necho ran\n')
            self.quarantine(tool)

        def link(tool):
            tool.symlink_to('../resources/helper')

        def linked_dir(tool):
            elsewhere = self.path / 'elsewhere/bin'
            elsewhere.mkdir(parents=True)
            shutil.copy('/usr/bin/true', elsewhere / 'opencode')
            shutil.rmtree(tool.parent)
            tool.parent.symlink_to(elsewhere)

        for replace in (script, link, linked_dir):
            with self.subTest(replace=replace.__name__):
                shutil.rmtree(self.release, ignore_errors=True)
                shutil.rmtree(self.path / 'elsewhere', ignore_errors=True)
                self.flagged_release(self.release, 'opencode')
                tool = self.release / 'bin/opencode'
                tool.unlink()
                replace(tool)
                p = self.run_unquarantine('opencode', str(self.release))
                self.assertEqual(p.returncode, 77, p.stderr)
                self.assertIn('bin/opencode in', p.stderr)
                self.assertIn('is not a program', p.stderr)

    def test_the_flag_is_never_cleared_through_a_link(self):
        self.flagged_release(self.release, 'opencode')
        outside = self.path / 'outside'
        outside.write_text('not part of the release')
        self.quarantine(outside)
        link = self.release / 'resources/elsewhere'
        link.symlink_to(outside)
        self.quarantine(link, link=True)
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.quarantined_files(outside), [str(outside)])
        self.assertEqual(self.quarantined(self.release), ['resources/data.json', 'resources/elsewhere'])

    def test_the_directories_that_hold_programs_and_read_only_programs_are_cleared_and_keep_their_modes(self):
        self.flagged_release(self.release, 'opencode')
        nested = self.release / 'resources/lib/arm64'
        nested.mkdir(parents=True)
        shutil.copy('/usr/bin/true', nested / 'plugin')
        self.sign('plugin', f'devid notarized team={self.TEAMS["opencode"]}')
        docs = self.release / 'docs'
        docs.mkdir()
        (docs / 'install.sh').write_text('#!/bin/sh\n')
        for entry in (self.release, self.release / 'bin', self.release / 'resources', self.release / 'resources/lib',
                      nested, nested / 'plugin', docs, docs / 'install.sh'):
            self.quarantine(entry)
        helper = self.release / 'resources/helper'
        helper.chmod(0o555)
        data = self.release / 'resources/data.json'
        data.chmod(0o444)
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.quarantined(self.release), ['docs', 'docs/install.sh', 'resources/data.json'],
                         'a script, data and a directory that holds no program were never checked')
        self.assertEqual((helper.stat().st_mode & 0o777, data.stat().st_mode & 0o777), (0o555, 0o444))

    def test_a_release_with_no_flagged_program_is_left_alone(self):
        """What a cleared release looks like: its data and directories may
        still carry the flag, and no call checks it online again."""
        self.flagged_release(self.release, 'opencode')
        self.quarantine(self.release / 'bin')
        for program in ('bin/opencode', 'resources/helper'):
            subprocess.run(['xattr', '-d', 'com.apple.quarantine', self.release / program], check=True)
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual((p.returncode, p.stderr), (0, ''))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.quarantined(self.release), ['bin', 'resources/data.json'])

    def test_a_release_with_nothing_flagged_is_left_alone(self):
        self.flagged_release(self.release, 'opencode')
        subprocess.run(['xattr', '-dr', 'com.apple.quarantine', self.release], check=True)
        p = self.run_unquarantine('opencode', str(self.release))
        self.assertEqual((p.returncode, p.stderr), (0, ''))
        self.assertEqual(self.calls(), [])

    def test_usage(self):
        for args in ((), ('opencode',), ('opencode', str(self.path / 'missing')), ('', str(self.path))):
            with self.subTest(args=args):
                self.assertEqual(self.run_unquarantine(*args).returncode, 64)


class OpencodeHomelab(Fixture):
    @unittest.skipUnless(shutil.which('bun'), 'Bun required for OpenCode plugins')
    def test_credentials_stay_with_the_enrolled_gateway(self):
        settings = self.path / '.local/share/opencode/homelab'
        settings.mkdir(parents=True)
        (settings / 'base-url').write_text('http://opencode.local/v1\n')
        plugin = FEATURES / 'agents.opencode/home/.config/opencode/plugins/homelab.ts'
        script = """
import { Homelab } from 'PLUGIN'
import { strict as assert } from 'node:assert'
import { writeFile } from 'node:fs/promises'
const hook = await Homelab()
async function provider(options) {
  const config = {provider: {homelab: {options, models: {local: {}}}}}
  await hook.config(config)
  return config.provider.homelab
}
assert.equal(await provider({}), undefined)
await writeFile(process.env.HOME + '/.local/share/opencode/homelab/litellm.key', 'opencode-key\\n')
const enrolled = await provider({headerTimeout: 42})
assert.deepEqual(enrolled.options, {headerTimeout: 42, baseURL: 'http://opencode.local/v1', apiKey: 'opencode-key'})
assert.ok(enrolled.models.local)
assert.equal(await provider({baseURL: 'https://other.invalid'}), undefined)
const custom = {baseURL: 'https://other.invalid', apiKey: 'other-key'}
assert.deepEqual((await provider(custom)).options, custom)
""".replace('PLUGIN', plugin.as_posix())
        subprocess.run(['bun', '-e', script], cwd=self.path, env=dict(self.env, HOME=str(self.path)),
                       check=True, timeout=15)


class OpencodeServer(Fixture):
    """bin/opencode-server, run beside a stub stable-exec that prints its
    arguments and the password it was given."""

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.password = self.home / '.local/share/opencode/homelab/server-password'
        self.password.parent.mkdir(parents=True)
        self.password.write_text('fixture\n')
        self.password.chmod(0o600)
        bin_dir = self.path / 'server-bin'
        bin_dir.mkdir()
        shutil.copy(ROOT / 'bin/opencode-server', bin_dir)
        (bin_dir / 'stable-exec').write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@"\nprintf "password=[%s]\\n" "$OPENCODE_SERVER_PASSWORD"\n')
        (bin_dir / 'stable-exec').chmod(0o755)
        self.server = bin_dir / 'opencode-server'

    def start(self, **overrides):
        env = dict(self.env, HOME=str(self.home))
        env.pop('OPENCODE_HOSTNAME', None)
        env.update(overrides)
        return subprocess.run(['/bin/zsh', '-f', str(self.server)], cwd=self.path, env=env,
                              capture_output=True, text=True, timeout=20, check=False)

    def run_server(self, **overrides):
        p = self.start(**overrides)
        self.assertEqual(p.returncode, 0, p.stderr)
        args = p.stdout.split()
        return args[args.index('--hostname') + 1]

    def test_listens_on_loopback_unless_told_otherwise(self):
        self.assertEqual(self.run_server(), '127.0.0.1')
        self.assertEqual(self.run_server(OPENCODE_HOSTNAME='192.0.2.10'), '192.0.2.10')

    def test_starts_with_the_password_its_owner_alone_can_read(self):
        self.password.write_text('s3cret words\n\n')
        p = self.start(OPENCODE_SERVER_PASSWORD='inherited')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('password=[s3cret words]\n', p.stdout, 'the file\'s value, without its trailing newlines')
        self.password.chmod(0o400)
        self.assertEqual(self.start().returncode, 0)

    def test_does_not_start_without_a_password_only_its_owner_reads(self):
        """OpenCode given an empty password serves without authentication."""
        def missing():
            self.password.unlink()

        def unreadable():
            self.password.chmod(0o000)

        cases = (('a missing file', missing, 'is missing'),
                 ('an unreadable file', unreadable, 'cannot be read'),
                 ('an empty file', lambda: self.password.write_text(''), 'holds no password'),
                 ('a file of newlines', lambda: self.password.write_text('\n\n'), 'holds no password'),
                 ('a file of blanks', lambda: self.password.write_text(' \t\n'), 'holds no password'),
                 ('a file its group reads', lambda: self.password.chmod(0o640),
                  f'is open to group or others (mode 640); run: chmod 600 {self.password}'),
                 ('a file others read', lambda: self.password.chmod(0o644),
                  f'is open to group or others (mode 644); run: chmod 600 {self.password}'),
                 ('a directory', lambda: (self.password.unlink(), self.password.mkdir()), 'is missing'))
        for name, arrange, reason in cases:
            with self.subTest(name):
                # A new file each time: the one before may be unreadable or a directory.
                if self.password.is_dir():
                    self.password.rmdir()
                self.password.unlink(missing_ok=True)
                self.password.write_text('fixture\n')
                self.password.chmod(0o600)
                arrange()
                if name == 'an unreadable file' and os.access(self.password, os.R_OK):
                    self.skipTest('this user reads every file')
                p = self.start()
                self.assertEqual((p.returncode, p.stdout), (78, ''), p.stderr)
                self.assertEqual(p.stderr, f'opencode-server: not starting: {self.password} {reason}; '
                                 'see features/agents.opencode/README.md\n')


MOCK_GIT = r'''
git() {
    printf 'git %s\n' "$*" >> "$DOTFILES_TEST_AUDIT"
    case "$1" in
      rev-parse)
        case "${2:-}" in
          --git-dir) echo .git ;;
          --path-format=absolute) printf '%s/.git/%s\n' "$DOTFILES_DIR" "$4" ;;
          --git-path) printf '%s/.git/%s\n' "$DOTFILES_DIR" "$3" ;;
          --abbrev-ref) echo origin/master ;;
          HEAD|--verify) if [[ -f "$DOTFILES_DIR/committed" ]]; then echo fixture-new; else echo fixture-old; fi ;;
          *) echo fixture-old ;;
        esac ;;
      symbolic-ref) echo master ;;
      ls-files) return 0 ;;
      cat-file) return 1 ;;  # upstream has the fixture's own layout, without features/
      config)
        case "$3" in
          user.name) echo Fixture ;;
          user.email) echo fixture@example.com ;;
          user.signingkey) echo EXAMPLE_KEY ;;
          gpg.program) echo /usr/bin/true ;;
          commit.gpgsign) echo true ;;
        esac ;;
      remote) echo https://github.com/example/dotfiles.git ;;
      status) [[ -f "$DOTFILES_DIR/committed" ]] || echo ' M fixture' ;;
      diff) [[ "$*" == *--ita-visible-in-index* ]] ;;
      commit) [[ "$DOTFILES_TEST_FAILURE" != commit ]] || return 8; touch "$DOTFILES_DIR/committed" ;;
      verify-commit) [[ "$DOTFILES_TEST_FAILURE" != verify ]] ;;
      merge) [[ "${2:-}" == --abort || "$DOTFILES_TEST_FAILURE" != merge ]] ;;
      rev-list) echo fixture-new ;;
      *) return 0 ;;
    esac
}
gitleaks() {
    printf 'gitleaks %s\n' "$*" >> "$DOTFILES_TEST_AUDIT"
    [[ "$DOTFILES_TEST_FAILURE" != scan ]]
}
gh() {
    printf 'gh %s\n' "$*" >> "$DOTFILES_TEST_AUDIT"
    if [[ "$DOTFILES_TEST_FAILURE" == github ]]; then echo bad_email; else echo verified; fi
}
sleep() { :; }
'''


# Where OpenCode installed the plugin's dependencies: its config directory on a
# machine that runs it, or DOTFILES_TEST_OPENCODE_DEPS (a directory holding
# node_modules/@opencode-ai/plugin).
OPENCODE_DEPS = Path(os.environ.get('DOTFILES_TEST_OPENCODE_DEPS', Path.home() / '.config/opencode'))


class DelegatePlugin(Fixture):
    """The delegate plugin as apply installs it: linked into a config directory
    that holds OpenCode's node_modules, and loaded by Bun."""

    def setUp(self):
        super().setUp()
        if not shutil.which('bun'):
            self.skipTest('Bun required')
        if not (OPENCODE_DEPS / 'node_modules/@opencode-ai/plugin').is_dir():
            self.skipTest('OpenCode plugin dependencies required')
        config = self.path / 'opencode'
        (config / 'plugins').mkdir(parents=True)
        (config / 'node_modules').symlink_to(OPENCODE_DEPS / 'node_modules')
        (config / 'plugins/delegate.ts').symlink_to(FEATURES / 'agents.opencode/home/.config/opencode/plugins/delegate.ts')
        self.state = self.path / 'jobs-state'
        self.env.update(DELEGATE_STATE_DIR=str(self.state), DELEGATE_PLUGIN=str(config / 'plugins/delegate.ts'))
        for name in ('DELEGATE_MAX_RUNNING', 'DELEGATE_RETENTION_DAYS', 'DELEGATE_MAX_JOBS', 'DELEGATE_PRUNE_MS',
                     'DELEGATE_NOTICE_TIMEOUT_MS', 'DELEGATE_NOTICE_ATTEMPTS', 'DELEGATE_RESULT_CHARS'):
            self.env.pop(name, None)


class Delegate(DelegatePlugin):
    def worker_args(self, access):
        self.env['DELEGATE_POLL_MS'] = '60000'
        worker = self.bin / 'fake-claude'
        worker.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
pathlib.Path(os.environ['DELEGATE_JOB_DIR'], 'argv.json').write_text(json.dumps(sys.argv[1:]))
print(json.dumps({'type':'result','session_id':'fixture-session','result':'fixture complete','is_error':False}))
''')
        worker.chmod(0o755)
        self.env['DELEGATE_CLAUDE_BIN'] = str(worker)
        # Read jobs must never ask for write approval; write jobs are approved.
        ask = 'async()=>{throw Error("unexpected write approval")}' if access == 'read' else 'async()=>({})'
        harness = self.path / 'delegate.ts'
        harness.write_text('''
const {DelegatePlugin} = await import(process.env.DELEGATE_PLUGIN);
const {existsSync, readFileSync} = await import('node:fs');
const {join} = await import('node:path');
const hooks = await DelegatePlugin({client:{app:{log:async()=>({})},session:{promptAsync:async()=>({})}}});
const context = {sessionID:'fixture-owner',agent:'coordinator',directory:process.cwd(),ask:ASK};
const result = await hooks.tool.delegate_start.execute({worker:'claude',title:'fixture',task:'Fixture task',access:'ACCESS',cwd:process.cwd()},context);
const job = result.metadata.job;
const dir = join(process.env.DELEGATE_STATE_DIR,'jobs',job);
for (let i=0;i<100 && !existsSync(join(dir,'exit'));i++) await Bun.sleep(20);
if (!existsSync(join(dir,'exit'))) throw Error('worker did not exit');
process.stdout.write(readFileSync(join(dir,'argv.json'),'utf8'));
'''.replace('ASK', ask).replace('ACCESS', access))
        p = subprocess.run(['bun', str(harness)], cwd=self.path, env=self.env, capture_output=True, text=True,
                           timeout=15, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_read_worker_exposes_only_read_tools(self):
        args = self.worker_args('read')
        self.assertIn('--restricted', args)
        self.assertEqual(args[args.index('--tools') + 1], 'Read,Glob,Grep')
        self.assertIn('--strict-mcp-config', args)
        self.assertEqual(json.loads(args[args.index('--mcp-config') + 1]), {'mcpServers': {}})
        self.assertNotIn('--dangerously-skip-permissions', args)

    def test_write_worker_runs_like_claudemore_with_subagents(self):
        args = self.worker_args('write')
        self.assertIn('--dangerously-skip-permissions', args)
        self.assertEqual(args[args.index('--permission-mode') + 1], 'bypassPermissions')
        self.assertNotIn('--disallowedTools', args)
        self.assertNotIn('--restricted', args)

class DelegateJobs(DelegatePlugin):
    """The plugin's sweeper over jobs laid out on disk as it leaves them, with a
    stand-in OpenCode client that answers each notice as the test says."""

    # ANSWERS, one per delivery and the last for every later one: ok, throw, hang,
    # silent (an error without a response) or an HTTP status. __BODY__ runs once
    # the plugin has loaded, and the run ends when __DONE__ holds.
    HARNESS = r"""
const {DelegatePlugin} = await import(process.env.DELEGATE_PLUGIN);
const fs = await import('node:fs');
const path = await import('node:path');
const jobs = path.join(process.env.DELEGATE_STATE_DIR, 'jobs');
const active = path.join(process.env.DELEGATE_STATE_DIR, 'active');
const file = (job, name) => path.join(jobs, job, name);
const answers = JSON.parse(process.env.DELEGATE_TEST_ANSWERS);
const calls = [], logs = [];
const client = {
  app: {log: async ({body}) => { logs.push(`${body.level}: ${body.message}`); }},
  session: {promptAsync: async (request) => {
    const answer = answers[Math.min(calls.length, answers.length - 1)];
    calls.push({session: request.path.id, agent: request.body.agent, directory: request.query.directory,
                text: request.body.parts[0].text, at: Date.now()});
    if (answer === 'throw') throw new Error('socket hang up');
    if (answer === 'hang') return new Promise(() => {});
    if (answer === 'ok') return {data: undefined, error: undefined, response: {status: 204}};
    if (answer === 'silent') return {data: undefined, error: {}, response: undefined};
    return {data: undefined, error: {name: 'Error'}, response: {status: Number(answer)}};
  }},
};
const hooks = await DelegatePlugin({client});
const context = {sessionID: 'fixture-owner', agent: 'coordinator', directory: process.cwd(), ask: async () => ({})};
let out = null, quiet = 0;
// Holds once CONDITION has held for ten checks in a row: five sweeps in which nothing more happened.
const settled = (condition) => { quiet = condition ? quiet + 1 : 0; return quiet > 10; };
__BODY__
const deadline = Date.now() + 20000;
while (!(__DONE__)) {
  if (Date.now() > deadline) {
    console.error('the run did not end; calls: ' + JSON.stringify(calls) + ' logs: ' + JSON.stringify(logs));
    process.exit(3);
  }
  await Bun.sleep(10);
}
try { fs.chmodSync(jobs, 0o700); } catch {}
process.stdout.write(JSON.stringify({calls, logs, out}));
process.exit(0);
"""
    BASE = 1767225600  # 2026-01-01T00:00:00Z
    REPEAT = 'An earlier delivery of this notice may have reached you.'

    def job_id(self, number):
        return f'claude-{time.strftime("%Y%m%d-%H%M%S", time.gmtime(self.BASE + number))}-{number:04x}'

    def job(self, number, state='done', days_ago=0.0, active=False, pid=None, exited=True, markers=None, into=None):
        """Job NUMBER on disk. STATE None is one the plugin has not finalized: running under PID, or
        with its worker EXITED. Otherwise it was finalized DAYS_AGO. MARKERS are the files beside its
        record, by name. INTO is the directory that holds it instead of the job store."""
        job_id = self.job_id(number)
        directory = (into or self.state / 'jobs') / job_id
        directory.mkdir(parents=True)
        iso = lambda seconds: time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(seconds))
        record = {'id': job_id, 'worker': 'claude', 'modelAlias': 'opus', 'model': 'claude-opus-5-6', 'effort': 'xhigh',
                  'access': 'read', 'cwd': str(self.path), 'title': f'job {number}',
                  'owner': {'sessionID': 'fixture-owner', 'agent': 'coordinator', 'directory': str(self.path)},
                  'startedAt': iso(self.BASE + number), 'pid': pid or 1}
        if state:
            record.update(state=state, finishedAt=iso(time.time() - days_ago * 86400), exitCode=0)
        (directory / 'job.json').write_text(json.dumps(record))
        if state or exited:
            (directory / 'exit').write_text('0\n')
            (directory / 'events.jsonl').write_text(json.dumps(
                {'type': 'result', 'session_id': 'worker-session', 'result': f'job {number} complete', 'is_error': False}) + '\n')
        for name, text in (markers or {}).items():
            (directory / name).write_text(text)
        if active:
            (self.state / 'active').mkdir(parents=True, exist_ok=True)
            (self.state / 'active' / job_id).touch()
        return job_id

    def finished(self, number, **kwargs):
        """A job whose worker has exited, with its notice still owed."""
        return self.job(number, state=None, active=True, **kwargs)

    def run_plugin(self, answers=('ok',), done='true', body='', **env):
        harness = self.path / 'harness.ts'
        harness.write_text(self.HARNESS.replace('__DONE__', done).replace('__BODY__', body))
        env = dict(self.env, DELEGATE_TEST_ANSWERS=json.dumps(list(answers)), DELEGATE_POLL_MS='20', **env)
        p = subprocess.run(['bun', str(harness)], cwd=self.path, env=env, capture_output=True, text=True, timeout=60,
                           check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def files(self, job_id):
        return sorted(file.name for file in (self.state / 'jobs' / job_id).iterdir())

    def stored(self):
        return sorted(directory.name for directory in (self.state / 'jobs').iterdir())

    def active(self):
        return sorted(file.name for file in (self.state / 'active').iterdir())

    def notified(self, job_id):
        """How the notice ended, without its time."""
        return (self.state / 'jobs' / job_id / 'notified').read_text().split(' ', 1)[1].rstrip('\n')

    def is_settled(self, job_id):
        return f"settled(fs.existsSync(file('{job_id}', 'notified')) && !fs.existsSync(path.join(active, '{job_id}')))"

    def test_a_notice_the_server_accepts_is_delivered_once(self):
        job = self.finished(1)
        ran = self.run_plugin(done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 1, ran)
        call = ran['calls'][0]
        self.assertEqual((call['session'], call['agent'], call['directory']), ('fixture-owner', 'coordinator', str(self.path)))
        self.assertTrue(call['text'].startswith(f'[delegate] Job {job} finished: done. claude/opus, read access, "job 1".'))
        self.assertNotIn(self.REPEAT, call['text'])
        self.assertEqual(self.notified(job), 'delivered')
        self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified', 'result.md'])
        self.assertEqual(json.loads((self.state / 'jobs' / job / 'job.json').read_text())['state'], 'done')
        self.assertEqual(self.active(), [])

    def test_a_delivery_that_threw_is_made_again_and_says_it_may_repeat(self):
        """The request may have arrived before the connection failed."""
        for number, (answer, reason) in enumerate((('throw', 'Error: socket hang up'), ('silent', 'no response')), 1):
            with self.subTest(answer=answer):
                job = self.finished(number)
                ran = self.run_plugin([answer, 'ok'], done=self.is_settled(job))
                self.assertEqual(len(ran['calls']), 2, ran)
                self.assertNotIn(self.REPEAT, ran['calls'][0]['text'])
                self.assertIn(f'{self.REPEAT} If you have already handled job "{job}", do nothing more.', ran['calls'][1]['text'])
                self.assertEqual(self.notified(job), 'delivered')
                self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified', 'result.md'])
                self.assertIn(f'warn: could not notify session fixture-owner about job {job} ({reason}); '
                              'attempt 1 of 300, next in 0s', ran['logs'])

    def test_a_delivery_the_server_refused_is_made_again_as_the_first(self):
        job = self.finished(1)
        ran = self.run_plugin(['500', '503', 'ok'], done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 3, ran)
        self.assertNotIn(self.REPEAT, ''.join(call['text'] for call in ran['calls']), 'the server said it took nothing')
        self.assertEqual(self.notified(job), 'delivered')
        self.assertIn(f'warn: could not notify session fixture-owner about job {job} (HTTP 503); '
                      'attempt 2 of 300, next in 0s', ran['logs'])

    def test_a_delivery_a_restart_interrupted_is_made_again(self):
        """The server died between sending the notice and recording how that ended."""
        gone = subprocess.Popen(['true'])
        gone.wait()
        job = self.job(1, active=True, markers={'notifying': f'{gone.pid}\n'})
        ran = self.run_plugin(done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 1, ran)
        self.assertIn(self.REPEAT, ran['calls'][0]['text'])
        self.assertEqual(self.notified(job), 'delivered')
        self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified'])

    def test_a_delivery_in_flight_in_another_server_is_left_to_it_until_it_is_overdue(self):
        job = self.job(1, active=True, markers={'notifying': f'{os.getpid()}\n'})
        claimed = (self.state / 'jobs' / job / 'notifying').stat().st_mtime * 1000
        ran = self.run_plugin(done=self.is_settled(job), DELEGATE_NOTICE_TIMEOUT_MS='300')
        self.assertEqual(len(ran['calls']), 1, ran)
        self.assertGreaterEqual(ran['calls'][0]['at'] - claimed, 599, 'twice the timeout')
        self.assertIn(self.REPEAT, ran['calls'][0]['text'])
        self.assertEqual(self.notified(job), 'delivered')

    def test_a_deleted_owner_session_drops_the_notice(self):
        job = self.finished(1)
        ran = self.run_plugin(['404'], done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 1, ran)
        self.assertEqual(self.notified(job), 'dropped: owner session fixture-owner no longer exists')
        self.assertEqual(ran['logs'], [f'warn: owner session fixture-owner of job {job} no longer exists; notice dropped'])
        self.assertEqual(self.active(), [])

    def test_a_notice_no_attempt_delivers_is_dropped_after_its_attempts(self):
        job = self.finished(1)
        ran = self.run_plugin(['500'], done=self.is_settled(job), DELEGATE_NOTICE_ATTEMPTS='3')
        self.assertEqual(len(ran['calls']), 3, ran)
        self.assertEqual(self.notified(job), 'dropped: undelivered after 3 attempts (HTTP 500)')
        self.assertEqual(ran['logs'][-1], f'error: gave up notifying session fixture-owner about job {job} after 3 attempts '
                         '(HTTP 500); delegate_result still reads it')
        self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified', 'result.md'])
        self.assertEqual(self.active(), [])

    def test_a_delivery_that_never_answers_does_not_stop_the_sweeper(self):
        first, second = self.finished(1), self.finished(2)
        ran = self.run_plugin(['hang', 'ok'], done=f'{self.is_settled(first)[:-1]} && fs.existsSync(file("{second}", "notified")))',
                              DELEGATE_NOTICE_TIMEOUT_MS='100')
        jobs = [call['text'].split()[2] for call in ran['calls']]
        self.assertEqual(jobs, [first, second, first], ran)
        self.assertIn(self.REPEAT, ran['calls'][2]['text'])
        self.assertIn(f'warn: could not notify session fixture-owner about job {first} (no answer within 100 ms); '
                      'attempt 1 of 300, next in 0s', ran['logs'])
        self.assertEqual((self.notified(first), self.notified(second)), ('delivered', 'delivered'))

    def test_a_cancelled_job_gets_no_notice(self):
        job = self.job(1, state='cancelled', active=True, markers={'cancelled': 'now'})
        ran = self.run_plugin(done=f"settled(!fs.existsSync(path.join(active, '{job}')))")
        self.assertEqual(ran['calls'], [])
        self.assertNotIn('notified', self.files(job))

    def test_a_sweep_reads_only_the_jobs_still_in_flight(self):
        """With the job store unlistable, a job is found only through the active set."""
        for number in range(3000):
            self.job(number, days_ago=1, markers={'notified': 'then delivered\n'})
        job = self.finished(3000)
        self.addCleanup(lambda: (self.state / 'jobs').chmod(0o700))
        ran = self.run_plugin(done=self.is_settled(job), body='fs.chmodSync(jobs, 0o300);', DELEGATE_MAX_JOBS='5000')
        self.assertEqual([call['text'].split()[2] for call in ran['calls']], [job], ran)
        self.assertEqual(ran['logs'], [])
        self.assertEqual(self.active(), [])
        self.assertEqual(len(self.stored()), 3001)

    def test_the_running_limit_counts_the_jobs_in_flight(self):
        for number in range(40):
            self.job(number, markers={'notified': 'then delivered\n'})
        running = [self.job(number, state=None, exited=False, pid=os.getpid(), active=True) for number in (40, 41)]
        start = ("try { await hooks.tool.delegate_start.execute({worker: 'claude', title: 'one more', task: 'task', "
                 "cwd: process.cwd()}, context); out = 'started'; } catch (error) { out = String(error); }")
        ran = self.run_plugin(body=start, DELEGATE_MAX_RUNNING='2', DELEGATE_CLAUDE_BIN='/usr/bin/true')
        self.assertEqual(ran['out'], f'Error: 2 jobs are already running (limit 2): {", ".join(running)}. '
                         'Wait for a [delegate] notice or cancel one.')
        self.assertEqual(len(self.stored()), 42)

    def test_status_lists_the_newest_jobs_in_the_order_they_started(self):
        for number in range(20):
            self.job(number, markers={'notified': 'then delivered\n'})
        ran = self.run_plugin(body='out = await hooks.tool.delegate_status.execute({}, context);')
        self.assertEqual([line.split()[0] for line in ran['out'].splitlines()], [self.job_id(number) for number in range(5, 20)])

    def test_settled_jobs_are_removed_by_age_and_count_and_a_job_in_flight_never(self):
        staged = self.path / 'staged'
        for when, into, env in (('at start', None, {'DELEGATE_PRUNE_MS': '3600000'}),
                                ('while the server runs', staged, {'DELEGATE_PRUNE_MS': '50'})):
            with self.subTest(when):
                shutil.rmtree(self.state, ignore_errors=True)
                # The oldest job of all, still running.
                running = self.job(0, state=None, exited=False, pid=os.getpid(), active=True)
                # A notice from before it recorded its time: the job's end counts.
                aged = self.job(1, days_ago=20, markers={'notified': ''}, into=into)
                kept = [self.job(number, days_ago=8 - number, markers={'notified': 'then delivered\n'}, into=into)
                        for number in range(2, 7)]
                body = '' if into is None else (
                    f"for (const job of fs.readdirSync('{staged}')) fs.renameSync(path.join('{staged}', job), path.join(jobs, job));")
                self.run_plugin(done=f"settled(!fs.existsSync(file('{aged}', 'job.json')) && !fs.existsSync(file('{kept[0]}', 'job.json')))",
                                body=body, DELEGATE_MAX_JOBS='4', **env)
                self.assertEqual(self.stored(), sorted([running, *kept[1:]]), 'the four that settled last, and the running one')
                self.assertEqual(self.active(), [running])

    def test_a_result_whose_notice_arrived_late_is_kept_from_the_notice(self):
        """Removed by its end, a job whose server was down for weeks would be gone before its owner read it."""
        owed = self.job(1, days_ago=30, active=True)
        newer = [self.job(number, days_ago=1, markers={'notified': 'then delivered\n'}) for number in (2, 3)]
        ran = self.run_plugin(done=self.is_settled(owed), DELEGATE_PRUNE_MS='20', DELEGATE_MAX_JOBS='2')
        self.assertEqual([call['text'].split()[2] for call in ran['calls']], [owed])
        self.assertEqual(self.stored(), sorted([owed, newer[1]]), 'it settled last, so the cap takes an older one')

    def test_a_job_that_lost_its_marker_gets_it_back_and_a_settled_one_does_not(self):
        """A server that died between writing a record and its marker, or a job from before the active set."""
        owed = self.job(1)
        unfinalized = self.job(2, state=None)
        settled = self.job(3, markers={'notified': 'then delivered\n'})
        cancelled = self.job(4, state='cancelled', markers={'cancelled': 'then'})
        ran = self.run_plugin(done=f"settled(fs.existsSync(file('{owed}', 'notified')) && fs.existsSync(file('{unfinalized}', 'notified')))")
        self.assertEqual(sorted(call['text'].split()[2] for call in ran['calls']), [owed, unfinalized])
        self.assertEqual(self.active(), [])
        self.assertEqual((self.state / 'jobs' / settled / 'notified').read_text(), 'then delivered\n')
        self.assertNotIn('notified', self.files(cancelled))


class SharedEnvironment(Fixture):
    BREW_BIN = '/opt/homebrew/bin'

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        for d in ('bin', '.local/bin'):
            (self.home / d).mkdir(parents=True)
        install_shell(self.home, {'.zshenv', '.zprofile', '.bashrc', '.bash_profile'})

    def path_of(self, *argv):
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(self.path)}
        p = subprocess.run([*argv], cwd=self.path, env=env, capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip().split(':')

    def assert_order(self, path):
        self.assertEqual(path[:2], [str(self.home / 'bin'), str(self.home / '.local/bin')])
        self.assertIn('/usr/bin', path)
        self.assertEqual(len(path), len(set(path)), 'duplicate PATH entries')
        if Path(self.BREW_BIN).is_dir():
            self.assertLess(path.index(self.BREW_BIN), path.index('/usr/bin'))

    def test_builds_path_from_an_empty_environment(self):
        self.assert_order(self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; printf %s "$PATH"'))

    def test_is_idempotent(self):
        once = self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; printf %s "$PATH"')
        twice = self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; . "$HOME/.config/shell/env.sh"; printf %s "$PATH"')
        self.assertEqual(once, twice)

    def test_login_zsh_keeps_the_order_after_path_helper(self):
        self.assert_order(self.path_of('/bin/zsh', '-l', '-c', 'print -rn -- $PATH'))

    def test_native_zsh_with_nomatch_can_source_it(self):
        # zshenv and zprofile source it under `emulate sh`; anything that sources it
        # from native zsh gets the user's options, NOMATCH among them.
        self.assert_order(self.path_of('/bin/zsh', '-f', '-c',
                                       'setopt NOMATCH; source "$HOME/.config/shell/env.sh" && print -rn -- $PATH'))

    def test_bashrc_reads_the_shared_environment(self):
        self.assert_order(self.path_of('/bin/bash', '-c', '. "$HOME/.bashrc"; printf %s "$PATH"'))

    def test_nested_shell_keeps_a_directory_a_command_put_first(self):
        venv = self.path / 'venv/bin'
        venv.mkdir(parents=True)
        path = self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; PATH="$1:$PATH"; '
                            '/bin/zsh -c \'print -rn -- $PATH\'', 'sh', str(venv))
        self.assertEqual(path[0], str(venv))

    def venv_first(self, shell_command, *argv):
        """PATH as composed, then a virtualenv activated in front, then shell_command."""
        venv = self.path / 'venv/bin'
        venv.mkdir(parents=True, exist_ok=True)
        return venv, self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; PATH="$1:$PATH"; shift; '
                                  + shell_command, 'sh', str(venv), *argv)

    def test_login_shells_keep_a_virtualenv_first_after_path_helper(self):
        shells = [['/bin/zsh', '-lc', 'print -rn -- $PATH']]
        # Debian's /etc/profile replaces PATH in login bash before any file of
        # ours runs; macOS's path_helper keeps what the shell inherited.
        if sys.platform == 'darwin':
            shells.append(['/bin/bash', '-lc', 'printf %s "$PATH"'])
        for shell in shells:
            venv, path = self.venv_first('exec "$@"', *shell)
            self.assertEqual(path[0], str(venv), shell[0])
            self.assertEqual(path[1:3], [str(self.home / 'bin'), str(self.home / '.local/bin')], shell[0])

    def test_shells_nested_in_a_recomposed_one_keep_a_virtualenv_first(self):
        # A login zsh composes PATH again after path_helper; a shell it starts
        # sources env.sh once more.
        nested = self.path / 'nested.zsh'
        nested.write_text('/bin/sh -c \'. "$HOME/.config/shell/env.sh"; exec /bin/zsh -c "print -rn -- \\$PATH"\'\n')
        venv, path = self.venv_first('exec /bin/zsh -l "$1"', str(nested))
        self.assertEqual(path[0], str(venv))

    def test_a_virtualenv_stays_first_when_mise_drops_its_shims(self):
        shims = self.home / '.local/share/mise/shims'
        installs = self.home / '.local/share/mise/installs/node/24/bin'
        for d in (shims, installs):
            d.mkdir(parents=True)
        # mise's prompt hook takes its shims out of PATH and puts the tool
        # directories in front, then a nested shell starts.
        venv, path = self.venv_first('PATH=$(printf %s "$PATH" | tr : "\\n" | grep -vx "$1" | paste -sd: -); '
                                     'PATH="$2:$PATH"; exec /bin/zsh -c \'print -rn -- $PATH\'', str(shims), str(installs))
        self.assertEqual(path[0], str(venv))
        self.assertIn(str(shims), path, 'the nested shell gets the shims back')
        self.assertNotIn(str(installs), path[:3])

    def test_editor_is_chosen_on_the_composed_path(self):
        self.cli('nvim', 'exit 0')
        (self.home / '.local/bin/nvim').symlink_to(self.bin / 'nvim')
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(self.path)}
        p = subprocess.run(['/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; printf %s "$EDITOR"'],
                           env=env, capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.stdout, 'nvim')

    def test_sourcing_under_errexit_survives_a_missing_generated_file(self):
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(self.path)}
        for sh in ('/bin/sh', '/bin/dash', '/bin/bash'):
            if Path(sh).exists():
                p = subprocess.run([sh, '-ec', '. "$HOME/.config/shell/env.sh"; echo survived'],
                                   env=env, capture_output=True, text=True, timeout=20, check=False)
                self.assertEqual(p.stdout.strip(), 'survived', sh)

    def test_bash_drops_the_agent_shell_marker(self):
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(self.path), 'AGENT_SHELL': 'codex'}
        p = subprocess.run(['/bin/bash', '-c', '. "$HOME/.bashrc"; printf %s "${AGENT_SHELL-unset}"'],
                           env=env, capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.stdout, 'unset', 'a zsh this bash starts must not hand off to bash')

    def test_mise_shims_sit_below_the_users_own_bins(self):
        shims = self.home / '.local/share/mise/shims'
        shims.mkdir(parents=True)
        path = self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; printf %s "$PATH"')
        self.assertLess(path.index(str(self.home / '.local/bin')), path.index(str(shims)))
        self.assertLess(path.index(str(shims)), path.index('/usr/bin'))

    def test_a_reset_path_is_composed_again(self):
        self.assert_order(self.path_of('/bin/sh', '-c', '. "$HOME/.config/shell/env.sh"; PATH=/usr/bin:/bin; '
                                       '. "$HOME/.config/shell/env.sh"; printf %s "$PATH"'))


def current_bash():
    """A bash 4 or later the .zshenv hand-off would pick, or None."""
    for candidate in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', '/usr/bin/bash'):
        if Path(candidate).exists() and subprocess.run(
                [candidate, '-c', '(( BASH_VERSINFO[0] >= 4 ))'], check=False).returncode == 0:
            return candidate
    return None


class AgentShell(Fixture):
    """Codex runs `zsh -lc <command>` with AGENT_SHELL set by its system config."""

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        install_shell(self.home, {'.zshenv', '.zprofile', '.zlogin'})

    def run_codex_shell(self, command, *args, marker=True, login=True):
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(self.path)}
        if marker:
            env['AGENT_SHELL'] = 'codex'
        return subprocess.run(['/bin/zsh', '-lc' if login else '-c', command, *args], cwd=self.path, env=env,
                              capture_output=True, text=True, timeout=20, check=False)

    @unittest.skipUnless(current_bash(), 'bash 4 or later required')
    def test_lines_installers_append_to_the_stubs_run_before_the_hand_off(self):
        for stub, var in (('.zshenv', 'FROM_ZSHENV'), ('.zprofile', 'FROM_ZPROFILE')):
            with open(self.home / stub, 'a') as f:
                f.write(f'export {var}=yes\n')
        p = self.run_codex_shell('echo "${BASH_VERSINFO[0]} ${FROM_ZSHENV:-missing} ${FROM_ZPROFILE:-missing}"')
        self.assertEqual(p.returncode, 0, p.stderr)
        major, *seen = p.stdout.split()
        self.assertGreaterEqual(int(major), 4)
        self.assertEqual(seen, ['yes', 'yes'])

    @unittest.skipUnless(current_bash(), 'bash 4 or later required')
    def test_a_plain_marked_zsh_c_hands_off_too(self):
        p = self.run_codex_shell('echo ${BASH_VERSINFO[0]}', login=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertGreaterEqual(int(p.stdout.strip()), 4)

    @unittest.skipUnless(current_bash(), 'bash 4 or later required')
    def test_marked_shell_runs_the_command_in_bash(self):
        p = self.run_codex_shell('echo "$0 $*"; echo ${BASH_VERSINFO[0]}; echo ====; echo /nonexistent-*-glob;'
                                 ' s="a b"; set -- $s; echo $#;'
                                 ' echo "child:$(zsh -fc \'print -r -- ${AGENT_SHELL:-unset}\')"',
                                 'name', 'x', 'y')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        self.assertEqual(lines[0], 'name x y')
        self.assertGreaterEqual(int(lines[1]), 4)
        self.assertEqual(lines[2:], ['====', '/nonexistent-*-glob', '2', 'child:unset'])

    def test_unmarked_shell_keeps_zsh_semantics(self):
        p = self.run_codex_shell('print -r -- /nonexistent-*-glob', marker=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('no matches found', p.stderr)


class RealSessionGate(Fixture):
    """Launchers and command-replacing aliases exist only in real terminal sessions."""

    def aliases(self, real):
        code = (f'ZSH_REAL_SESSION={real}; source {ROOT}/lib_sh/claude.sh; '
                f'source {ZSH_DIR}/50-aliases.zsh; '
                'for a in c cc ccont cr co rm; do alias $a >/dev/null && print $a; done; true')
        p = subprocess.run(['/bin/zsh', '-f', '-c', code], cwd=self.path, env=self.env,
                           capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.split()

    def test_tool_shells_get_no_launchers_or_replacements(self):
        self.assertEqual(self.aliases(0), [])

    def test_real_sessions_get_launchers_but_never_cc(self):
        self.assertEqual(self.aliases(1), ['c', 'ccont', 'cr', 'co', 'rm'])

    def test_flag_incompatible_replacements_never_take_the_real_name(self):
        for name in ('eza', 'ncdu', 'gping', 'htop'):
            self.cli(name, 'exit 0')
        code = (f'ZSH_REAL_SESSION=1; source {ZSH_DIR}/50-aliases.zsh; '
                'for a in ls du ping top; do alias $a >/dev/null && print $a; done; print -r -- "ll=$aliases[ll]"')
        p = subprocess.run(['/bin/zsh', '-f', '-c', code], cwd=self.path, env=self.env,
                           capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.split('\n')[0], "ll=eza -l --icons --git")


class CachedEval(Fixture):
    """_dotfiles_cached_eval runs a tool's init once per release and arguments."""

    def setUp(self):
        super().setUp()
        self.cache = Path(self.env['XDG_CACHE_HOME'])
        self.runs = self.path / 'runs'
        self.env['DOTFILES_TEST_RUNS'] = str(self.runs)
        self.cli('fixture-tool', 'echo run >> "$DOTFILES_TEST_RUNS"\n'
                 '[ "$1" = fail ] && exit 3\necho "fixture_loaded=$1"')

    def load(self, *args):
        p = subprocess.run(['/bin/zsh', '-f', '-c', cached_eval_helper() + '_dotfiles_cached_eval fixture "$@"; '
                            'print -r -- "rc=$? loaded=${fixture_loaded:-none}"', 'zsh', 'fixture-tool', *args],
                           cwd=self.path, env=self.env, capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.stderr, '')
        return p.stdout.strip()

    def tool_runs(self):
        return len(self.runs.read_text().split()) if self.runs.exists() else 0

    def test_reuses_the_output_until_the_arguments_change(self):
        for _ in range(3):
            self.assertEqual(self.load('v1'), 'rc=0 loaded=v1')
        self.assertEqual(self.tool_runs(), 1)
        self.assertEqual(self.load('v2'), 'rc=0 loaded=v2')
        self.assertEqual(self.tool_runs(), 2)

    def test_a_named_variable_is_part_of_the_cache_key(self):
        def load(value):
            p = subprocess.run(['/bin/zsh', '-f', '-c', cached_eval_helper() + 'FIXTURE_OPT=$1; '
                                '_dotfiles_cached_eval fixture -e FIXTURE_OPT fixture-tool v1; print -r -- $?', 'zsh', value],
                               cwd=self.path, env=self.env, capture_output=True, text=True, timeout=20, check=False)
            self.assertEqual((p.stdout.strip(), p.stderr), ('0', ''))
        load('a')
        load('a')
        self.assertEqual(self.tool_runs(), 1)
        load('b')
        self.assertEqual(self.tool_runs(), 2)

    def test_each_real_session_activates_mise_with_its_own_path(self):
        # mise's activation script carries literal values from the shell that ran it.
        self.cli('mise', '[ "$1" = activate ] && printf "MISE_SAW_PATH=%s\\n" "\'$PATH\'"')
        def activated_with(path):
            env = dict(self.env, PATH=path, DOTFILES=str(self.path / 'no-dotfiles'))
            p = subprocess.run(['/bin/zsh', '-f', '-c', cached_eval_helper() + 'ZSH_REAL_SESSION=1; '
                                f'source {ZSH_DIR / "60-functions.zsh"}; print -r -- $MISE_SAW_PATH'],
                               cwd=self.path, env=env, capture_output=True, text=True, timeout=20, check=False)
            return p.stdout.strip().splitlines()[-1]
        first, second = f'{self.bin}:/usr/bin:/bin', f'{self.path}:{self.bin}:/usr/bin:/bin'
        self.assertEqual(activated_with(first), first)
        self.assertEqual(activated_with(second), second)

    def test_a_failing_init_leaves_no_cache(self):
        self.assertEqual(self.load('fail'), 'rc=1 loaded=none')
        self.assertEqual(list((self.cache / 'zsh').iterdir()), [])

    def test_a_missing_tool_is_skipped(self):
        (self.bin / 'fixture-tool').unlink()
        self.assertEqual(self.load('v1'), 'rc=0 loaded=none')


class DotfilesAgents(Fixture):
    def setUp(self):
        super().setUp()
        if not current_bash():
            self.skipTest('bash 4 or later required')
        self.root = self.path / 'root'
        self.env['DOTFILES_SYSTEM_ROOT'] = str(self.root)
        if sys.platform == 'darwin':
            self.claude_home = '/Library/Application Support/ClaudeCode'
        else:
            self.claude_home = '/etc/claude-code'
        self.claude = self.root / self.claude_home.lstrip('/') / 'managed-settings.d/50-dotfiles.json'
        self.tool_shell = self.root / self.claude_home.lstrip('/') / 'dotfiles-tool-shell.sh'
        self.codex = self.root / 'etc/codex/config.toml'

    def agents(self, command):
        return subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-agents'), command], cwd=self.path,
                              env=self.env, capture_output=True, text=True, timeout=20, check=False)

    def test_install_writes_both_configs_and_check_confirms_them(self):
        self.assertEqual(self.agents('check').returncode, 1)
        p = self.agents('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        claude = json.loads(self.claude.read_text())
        self.assertIs(claude['attribution'], False, 'no Co-Authored-By trailer, PR line or session link')
        shell = claude['env']['CLAUDE_CODE_SHELL']
        self.assertEqual(subprocess.run([shell, '-c', '(( BASH_VERSINFO[0] >= 4 ))'], check=False).returncode, 0)
        self.assertEqual(claude['env']['CLAUDE_ENV_FILE'], f'{self.claude_home}/dotfiles-tool-shell.sh',
                         'the path on the system, without DOTFILES_SYSTEM_ROOT')
        self.assertEqual(set(claude['env']), {'CLAUDE_CODE_SHELL', 'CLAUDE_ENV_FILE'}, 'PATH stays inherited')
        self.assertEqual(stat.S_IMODE(self.tool_shell.stat().st_mode), 0o644)
        codex = tomllib.loads(self.codex.read_text())
        self.assertIs(codex['features']['shell_snapshot'], False)
        self.assertEqual(codex['shell_environment_policy']['set'], {'AGENT_SHELL': 'codex'})
        self.assertEqual(codex['project_doc_fallback_filenames'], ['CLAUDE.md'],
                         'a repository without an AGENTS.md gives Codex its CLAUDE.md')
        self.assertEqual(codex['project_doc_max_bytes'], 65536)
        theme = f".codex/themes/{codex['tui']['theme']}.tmTheme"
        feature = tomllib.loads((FEATURES / 'agents.codex.bash/feature.toml').read_text())
        self.assertIn(theme, feature['provides']['link'], 'Codex warns at every start about a theme it cannot find')
        plistlib.loads((FEATURES / 'agents.codex.bash/home' / theme).read_bytes())
        self.assertEqual(set(codex['hooks']), {'SessionStart', 'PreToolUse'})
        self.assertEqual(stat.S_IMODE(self.codex.stat().st_mode), 0o644)
        [claude_start] = claude['hooks']['SessionStart']
        self.assertNotIn('matcher', claude_start, 'every source: startup, resume, clear, compact')
        [codex_start] = codex['hooks']['SessionStart']
        self.assertNotIn('matcher', codex_start)
        [claude_hook], [codex_hook] = claude_start['hooks'], codex_start['hooks']
        self.assertEqual((claude_hook['type'], claude_hook['timeout']), ('command', 10))
        self.assertEqual((codex_hook['type'], codex_hook['timeout']), ('command', 10))
        self.assertEqual(claude_hook['command'], codex_hook['command'], 'one policy hook for both')
        self.assertGreater(codex_hook['additionalContextLimit'], len(self.POLICY.read_bytes()))
        self.assertEqual(self.agents('check').returncode, 0)

    POLICY = FEATURES / 'agents.delegation/home/.config/agent-delegation/policy.md'

    def test_the_session_hook_prints_the_policy_and_passes_without_it(self):
        self.agents('install')
        [hook] = json.loads(self.claude.read_text())['hooks']['SessionStart'][0]['hooks']
        home = self.path / 'home'
        policy = home / '.config/agent-delegation/policy.md'
        policy.parent.mkdir(parents=True)
        policy.symlink_to(self.POLICY)
        for shell in ('/bin/sh', '/bin/bash', '/bin/zsh'):
            with self.subTest(shell=shell):
                p = subprocess.run([shell, '-c', hook['command']], input='{"hook_event_name":"SessionStart"}',
                                   env={'HOME': str(home), 'PATH': '/usr/bin:/bin'}, capture_output=True,
                                   text=True, timeout=10, check=False)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, self.POLICY.read_text(), ''))
        policy.unlink()
        p = subprocess.run(['/bin/sh', '-c', hook['command']], env={'HOME': str(home), 'PATH': '/usr/bin:/bin'},
                           capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual((p.returncode, p.stdout), (0, ''), 'a home without the feature adds nothing')

    def test_the_tool_shell_keeps_a_pipeline_in_the_shells_process_group(self):
        self.agents('install')
        # As Claude Code runs a command: its snapshot turns job control on,
        # then it sources CLAUDE_ENV_FILE. With job control on, a pipeline gets
        # a process group of its own, which `timeout N cmd | tail` kills whole.
        command = 'set -m; . "$1"; echo "$-"; ps -o pgid= -p $$; sh -c \'ps -o pgid= -p $$\' | cat'
        p = subprocess.run([current_bash(), '-c', command, 'bash', str(self.tool_shell)], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual((p.returncode, p.stderr), (0, ''))
        flags, shell_group, pipeline_group = p.stdout.split()
        self.assertNotIn('m', flags)
        self.assertEqual(pipeline_group, shell_group)

    def subagent_names(self):
        """The name each Claude Code subagent file in agents.delegation gives."""
        names = set()
        for path in (FEATURES / 'agents.delegation/home/.claude/agents').glob('*.md'):
            front = path.read_text().split('---\n', 2)[1]
            fields = dict(line.split(': ', 1) for line in front.strip().splitlines())
            names.add(fields['name'])
        return names

    def installed_gates(self):
        """The managed PreToolUse hook entries after install: Claude Code's, then Codex's."""
        if not shutil.which('jq'):
            self.skipTest('jq required by the subagent gate')
        self.agents('install')
        [claude] = json.loads(self.claude.read_text())['hooks']['PreToolUse']
        [codex] = tomllib.loads(self.codex.read_text())['hooks']['PreToolUse']
        return claude, codex

    def run_gate(self, command, stdin, shell='/bin/sh', path=None):
        env = {'HOME': str(self.path), 'PATH': path or os.environ['PATH']}
        return subprocess.run([shell, '-c', command], input=stdin, env=env, capture_output=True, text=True,
                              timeout=10, check=False)

    def assert_gate(self, entry, allowed, refused):
        """The hook lets each allowed call run and refuses each refused one, naming the subagents."""
        self.assertEqual(entry['matcher'], '*')
        [hook] = entry['hooks']
        self.assertEqual((hook['type'], hook['timeout']), ('command', 10))
        subagents = self.subagent_names()
        for shell in ('/bin/sh', '/bin/bash', '/bin/zsh'):
            for call in allowed:
                with self.subTest(shell=shell, allowed=call):
                    p = self.run_gate(hook['command'], json.dumps(call), shell)
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
            for call in refused:
                with self.subTest(shell=shell, refused=call):
                    p = self.run_gate(hook['command'], json.dumps(call), shell)
                    self.assertEqual((p.returncode, p.stderr), (0, ''))
                    decision = json.loads(p.stdout)['hookSpecificOutput']
                    self.assertEqual((decision['hookEventName'], decision['permissionDecision']),
                                     ('PreToolUse', 'deny'))
                    for name in subagents:
                        self.assertIn(name, decision['permissionDecisionReason'])

    def test_claude_sessions_offer_and_run_only_the_delegation_subagents(self):
        entry, _ = self.installed_gates()
        claude = json.loads(self.claude.read_text())
        self.assertIs(claude['disableWorkflows'], True, 'a workflow starts agents of its own')
        subagents = self.subagent_names()
        self.assertEqual(subagents, {'scout', 'reader'})
        for rule in claude['permissions']['deny']:
            match = re.fullmatch(r'Agent\((.+)\)', rule)
            self.assertIsNotNone(match, rule)
            self.assertNotIn(match.group(1), subagents)
        # Every tool, since a forked skill's agent works without the Agent tool. The main session's own calls
        # carry no agent_type.
        allowed = [{'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}]
        for name in sorted(subagents):
            allowed.append({'tool_name': 'Agent', 'tool_input': {'subagent_type': name, 'prompt': 'x'}})
            allowed.append({'agent_type': name, 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}})
        refused = [
            {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'Explore', 'prompt': 'x'}},
            {'tool_name': 'Agent', 'tool_input': {'prompt': 'x'}},
            {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'fork', 'prompt': 'x'}},
            {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'reader', 'prompt': 'x', 'isolation': 'worktree'}},
            {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'scout', 'prompt': 'x', 'isolation': 'remote'}},
            # A skill with `context: fork` works as general-purpose; a plugin's agent under its own name.
            {'agent_type': 'general-purpose', 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}},
            {'agent_type': 'plugin:writer', 'tool_name': 'Edit', 'tool_input': {}},
        ]
        self.assert_gate(entry, allowed, refused)

    def test_codex_sessions_spawn_only_the_delegation_roles_without_history(self):
        _, entry = self.installed_gates()
        roles = set()
        for path in (FEATURES / 'agents.delegation/home/.codex/agents').glob('*.toml'):
            roles.add(tomllib.loads(path.read_text())['name'])
        self.assertEqual(roles, self.subagent_names())
        # Codex 0.179 names the tool collaborationspawn_agent; its docs say spawn_agent.
        spawns = ('collaborationspawn_agent', 'spawn_agent')
        allowed = [{'tool_name': 'Bash', 'tool_input': {'command': 'ls'}},
                   {'tool_name': 'collaborationwait_agent', 'tool_input': {'timeout_ms': 1000}}]
        refused = []
        for tool in spawns:
            for name in sorted(roles):
                allowed.append({'tool_name': tool, 'tool_input': {'agent_type': name, 'fork_turns': 'none',
                                                                  'task_name': 't', 'message': 'x'}})
                # fork_turns defaults to "all": the parent's whole history.
                refused.append({'tool_name': tool, 'tool_input': {'agent_type': name, 'task_name': 't',
                                                                  'message': 'x'}})
                refused.append({'tool_name': tool, 'tool_input': {'agent_type': name, 'fork_turns': 'all',
                                                                  'task_name': 't', 'message': 'x'}})
            for role in ('explorer', 'worker', 'default'):
                refused.append({'tool_name': tool, 'tool_input': {'agent_type': role, 'fork_turns': 'none',
                                                                  'task_name': 't', 'message': 'x'}})
            refused.append({'tool_name': tool, 'tool_input': {'fork_turns': 'none', 'task_name': 't',
                                                              'message': 'x'}})
        self.assert_gate(entry, allowed, refused)

    def test_the_subagent_gates_fail_closed(self):
        call = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'ls'}})
        empty = self.path / 'empty'
        empty.mkdir()
        for harness, entry in zip(('claude', 'codex'), self.installed_gates()):
            [hook] = entry['hooks']
            with self.subTest(harness=harness):
                p = self.run_gate(hook['command'], call, path=str(empty))
                self.assertEqual(p.returncode, 2, 'without jq, exit 2 refuses the call')
                self.assertIn('jq', p.stderr)
                p = self.run_gate(hook['command'], 'not json')
                self.assertEqual(p.returncode, 2, 'input it cannot read is refused')

    def test_check_reports_an_edited_config(self):
        self.agents('install')
        for edited in (self.codex, self.tool_shell):
            with self.subTest(file=edited.name):
                original = edited.read_text()
                edited.write_text(original + 'export EDITED=1\n')
                p = self.agents('check')
                self.assertEqual(p.returncode, 1)
                self.assertIn(f'changed    {edited}', p.stdout)
                edited.write_text(original)

    def test_check_reports_a_missing_tool_shell(self):
        self.agents('install')
        self.tool_shell.unlink()
        p = subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-agents'), 'check', 'claude', '--json'],
                           env=self.env, capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(json.loads(p.stdout), {'state': 'missing', 'detail': f'{self.tool_shell} is missing'})

    def test_a_config_it_did_not_write_is_left_alone(self):
        for mine in (self.tool_shell, self.codex):
            mine.parent.mkdir(parents=True, exist_ok=True)
            mine.write_text('# mine\n')
            for command in ('install', 'uninstall'):
                with self.subTest(file=mine.name, command=command):
                    p = self.agents(command)
                    self.assertEqual(p.returncode, 73)
                    self.assertEqual(mine.read_text(), '# mine\n')
                    if mine == self.tool_shell and command == 'install':
                        self.assertFalse(self.claude.exists(), 'no drop-in naming a tool shell it could not write')
            mine.unlink()

    def test_uninstall_removes_what_install_wrote(self):
        self.agents('install')
        p = self.agents('uninstall')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(self.claude.exists())
        self.assertFalse(self.tool_shell.exists())
        self.assertFalse(self.codex.exists())


@unittest.skipUnless(sys.platform == 'darwin', 'Local Network privacy is macOS only')
class LocalNetwork(Fixture):
    """bin/dotfiles-local-network against a system root of the test's own."""

    def setUp(self):
        super().setUp()
        root = self.path / 'root'
        (root / 'Library/Preferences').mkdir(parents=True)
        self.plist = root.resolve() / 'Library/Preferences/com.apple.network.local-network.plist'
        self.env.update(DOTFILES_SYSTEM_ROOT=str(root), DOTFILES_MACOS_VERSION='27.2.1',
                        DOTFILES_LOCAL_NETWORK_ETHERNET='192.0.2.0/24 2001:db8::/32',
                        DOTFILES_LOCAL_NETWORK_WIFI='198.51.100.0/24')
        self.env.pop('DOTFILES_BOOT_TIME', None)

    def tool(self, *args):
        return subprocess.run(['/bin/bash', str(ROOT / 'bin/dotfiles-local-network'), *args], cwd=self.path,
                              env=self.env, capture_output=True, text=True, timeout=20, check=False)

    def check(self):
        p = self.tool('check', '--json')
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def domain(self):
        return plistlib.loads(self.plist.read_bytes())

    def write(self, *args):
        subprocess.run(['defaults', 'write', str(self.plist.with_suffix('')), *args], check=True, timeout=20)

    def booted(self, after_the_write):
        written = int(self.plist.stat().st_mtime)
        self.env['DOTFILES_BOOT_TIME'] = str(written + 1 if after_the_write else written - 1)

    def test_install_writes_both_lists_which_wait_for_a_restart(self):
        self.assertEqual(self.check(), {'state': 'missing', 'detail':
            'AllowedEthernetLocalNetworkAddresses is empty, want 192.0.2.0/24 2001:db8::/32; '
            'AllowedWiFiLocalNetworkAddresses is empty, want 198.51.100.0/24'})
        p = self.tool('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('restart this Mac', p.stderr)
        self.assertEqual(self.domain(), {'AllowedEthernetLocalNetworkAddresses': ['192.0.2.0/24', '2001:db8::/32'],
                                         'AllowedWiFiLocalNetworkAddresses': ['198.51.100.0/24']})
        self.booted(after_the_write=False)
        self.assertEqual(self.check()['state'], 'pending', 'written after the last boot, so not in effect yet')
        self.booted(after_the_write=True)
        self.assertEqual(self.check(), {'state': 'ok', 'detail': ''})
        again = self.tool('install')
        self.assertEqual((again.returncode, again.stdout, again.stderr), (0, '', ''), 'nothing to write')

    def test_install_replaces_what_the_lists_hold_and_keeps_other_keys(self):
        self.write('AllowedEthernetLocalNetworkAddresses', '-array', '10.0.0.0/8')
        self.write('AllowedWiFiLocalNetworkAddresses', '-string', '198.51.100.0/24')
        self.write('Unrelated', '-string', 'kept')
        self.assertEqual(self.check(), {'state': 'drift', 'detail':
            'AllowedEthernetLocalNetworkAddresses holds 10.0.0.0/8, want 192.0.2.0/24 2001:db8::/32; '
            'AllowedWiFiLocalNetworkAddresses holds <a string, not a list>, want 198.51.100.0/24'})
        self.assertEqual(self.tool('install').returncode, 0)
        self.assertEqual(self.domain(), {'AllowedEthernetLocalNetworkAddresses': ['192.0.2.0/24', '2001:db8::/32'],
                                         'AllowedWiFiLocalNetworkAddresses': ['198.51.100.0/24'],
                                         'Unrelated': 'kept'})

    def test_an_empty_setting_is_an_empty_list(self):
        self.write('AllowedWiFiLocalNetworkAddresses', '-array', '198.51.100.0/24')
        self.env['DOTFILES_LOCAL_NETWORK_WIFI'] = ''
        self.assertEqual(self.tool('install').returncode, 0)
        self.assertEqual(self.domain()['AllowedWiFiLocalNetworkAddresses'], [])
        self.booted(after_the_write=True)
        self.assertEqual(self.check()['state'], 'ok')

    def test_refuses_a_setting_that_is_not_a_network(self):
        for value in ('198.51.100.1/24', '198.51.100.0/33', '0.0.0.0/0', '256.0.0.0/8', '198.51.100.0', 'lan'):
            with self.subTest(value):
                self.env['DOTFILES_LOCAL_NETWORK_WIFI'] = value
                self.assertEqual(self.check(), {'state': 'error', 'detail':
                    f'setting local_network.wifi: {value} is not a network in CIDR form '
                    '(an address with no host bits, prefix 1 or longer)'})
                p = self.tool('install')
                self.assertEqual(p.returncode, 65, p.stderr)
                self.assertFalse(self.plist.exists(), 'nothing is written')

    def test_needs_macos_15_5(self):
        self.env['DOTFILES_MACOS_VERSION'] = '15.4.1'
        self.assertEqual(self.check(), {'state': 'error', 'detail': 'macOS 15.4.1 ignores the allow-lists; they need 15.5 or later'})
        self.assertEqual(self.tool('install').returncode, 69)
        self.env['DOTFILES_MACOS_VERSION'] = '15.5'
        self.assertEqual(self.check()['state'], 'missing')

    def test_uninstall_deletes_both_lists_and_keeps_other_keys(self):
        self.assertEqual(self.tool('install').returncode, 0)
        self.write('Unrelated', '-string', 'kept')
        p = self.tool('uninstall')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('restart this Mac', p.stderr)
        self.assertEqual(self.domain(), {'Unrelated': 'kept'})
        again = self.tool('uninstall')
        self.assertEqual((again.returncode, again.stdout, again.stderr), (0, '', ''))


class ClaudeStatusLine(Fixture):
    """~/.claude/statusline-p10k.sh, given the JSON Claude Code writes to it."""

    def line(self, **fields):
        status = json.dumps({'workspace': {'current_dir': str(self.path)}, 'model': {'display_name': 'Opus'}} | fields)
        p = subprocess.run(['bash', str(FEATURES / 'agents.claude/home/.claude/statusline-p10k.sh')], input=status,
                           env=dict(self.env, TZ='UTC'), capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual((p.returncode, p.stderr), (0, ''))
        return re.sub(r'\x1b\[[0-9;]*m', '', p.stdout), p.stdout

    def test_it_shows_how_full_the_context_and_the_limits_are(self):
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.path)], env=self.env, check=True, timeout=20)
        text, drawn = self.line(context_window={'used_percentage': 42.4},
                                rate_limits={'five_hour': {'used_percentage': 63.2, 'resets_at': 52200},
                                             'seven_day': {'used_percentage': 91}})
        self.assertIn('\ue0a0 main', text, "the branch has p10k's branch symbol")
        self.assertTrue(text.endswith('Opus  context ━━╌╌╌ 42%  5h ━━━╌╌ 63% until 14:30  week ━━━━━ 91%'), text)
        for color, percent in ((76, 42), (178, 63), (203, 91)):
            self.assertRegex(drawn, rf'\x1b\[38;5;{color}m[━╌]+ {percent}%')

    def test_it_leaves_out_what_claude_code_does_not_report(self):
        text, _ = self.line(context_window={'used_percentage': None})
        self.assertTrue(text.endswith(' Opus'), text)


class ClaudeLaunchers(Fixture):
    """claudemore and claudemax from the agents.claude fragment, with a stub claude."""

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.work = self.path / 'work/repo'
        self.work.mkdir(parents=True)
        self.out = self.path / 'out'
        self.out.mkdir()
        self.cli('claude', f'printf "%s\\n" "$@" > {self.out}/argv\nenv > {self.out}/env')
        # The setting as env.sh gives it to a shell on a machine with the default.
        self.env.update(HOME=str(self.home), DOTFILES_CLAUDE_REMOTE_CONTROL='true')
        for name in ('CLAUDE_CONNECTORS', 'ENABLE_CLAUDEAI_MCP_SERVERS', 'CLAUDE_ARTIFACTS',
                     'CLAUDE_CODE_DISABLE_ARTIFACT', 'CLAUDE_WAKEUPS'):
            self.env.pop(name, None)

    def launch(self, launcher, *args, **env):
        p = subprocess.run(['/bin/zsh', '-fc', f'source {FEATURES / "agents.claude/zshrc.zsh"}; "$@"', 'test',
                            launcher, *args], cwd=self.work, env=dict(self.env, **env),
                           capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        argv = (self.out / 'argv').read_text().splitlines()
        environment = dict(line.split('=', 1) for line in (self.out / 'env').read_text().splitlines() if '=' in line)
        return p, argv, environment

    def test_sessions_get_no_connectors(self):
        _, argv, env = self.launch('claudemore', '--resume', 'x')
        self.assertEqual(argv[argv.index('--model') + 1], 'opus[1m]')
        self.assertNotIn('--append-system-prompt-file', argv, 'the managed SessionStart hook carries the policy')
        self.assertEqual(argv[-2:], ['--resume', 'x'], 'arguments pass through last')
        self.assertRegex(argv[argv.index('--name') + 1], r'^repo@.+-1$')
        self.assertEqual(env.get('ENABLE_CLAUDEAI_MCP_SERVERS'), 'false')
        _, argv, _ = self.launch('claudemax')
        self.assertEqual(argv[argv.index('--model') + 1], 'fable[1m]')

    def test_the_opus_and_sonnet_aliases_are_pinned(self):
        pins = {'ANTHROPIC_DEFAULT_OPUS_MODEL': 'claude-opus-5-6', 'ANTHROPIC_DEFAULT_SONNET_MODEL': 'claude-sonnet-5-6'}
        for launcher in ('claudemore', 'claudemax'):
            _, _, env = self.launch(launcher, **dict.fromkeys(pins, 'claude-from-an-older-shell'))
            self.assertEqual({name: env.get(name) for name in pins}, pins, launcher)

    def test_connectors_are_opt_in_per_launch(self):
        _, _, env = self.launch('claudemore', CLAUDE_CONNECTORS='1')
        self.assertNotIn('ENABLE_CLAUDEAI_MCP_SERVERS', env)
        _, _, env = self.launch('claudemore', CLAUDE_CONNECTORS='1', ENABLE_CLAUDEAI_MCP_SERVERS='false')
        self.assertNotIn('ENABLE_CLAUDEAI_MCP_SERVERS', env, 'also from a shell under a session without them')

    def test_artifacts_are_opt_in_per_launch(self):
        for launcher in ('claudemore', 'claudemax'):
            _, _, env = self.launch(launcher)
            self.assertEqual(env.get('CLAUDE_CODE_DISABLE_ARTIFACT'), '1', launcher)
        _, _, env = self.launch('claudemore', CLAUDE_ARTIFACTS='1')
        self.assertNotIn('CLAUDE_CODE_DISABLE_ARTIFACT', env)
        _, _, env = self.launch('claudemore', CLAUDE_ARTIFACTS='1', CLAUDE_CODE_DISABLE_ARTIFACT='1')
        self.assertNotIn('CLAUDE_CODE_DISABLE_ARTIFACT', env, 'also from a shell under a session without them')
        shared = tomllib.loads((FEATURES / 'agents.claude/claude.toml').read_text())
        self.assertNotIn('enableArtifact', shared, 'false in settings.json could not be opted out of per launch')

    def test_self_paced_loops_are_opt_in_per_launch(self):
        for launcher in ('claudemore', 'claudemax'):
            _, argv, _ = self.launch(launcher, 'a prompt')
            at = argv.index('--disallowedTools')
            self.assertEqual(argv[at + 1], 'ScheduleWakeup', launcher)
            self.assertTrue(argv[at + 2].startswith('--'), 'the flag takes a list, so another flag ends it')
            self.assertEqual(argv[-1], 'a prompt', 'arguments still pass through last')
        _, argv, _ = self.launch('claudemore', CLAUDE_WAKEUPS='1')
        self.assertNotIn('--disallowedTools', argv)

    def test_sessions_compact_at_the_shared_window(self):
        shared = tomllib.loads((FEATURES / 'agents.claude/claude.toml').read_text())
        for launcher in ('claudemore', 'claudemax'):
            _, argv, _ = self.launch(launcher)
            self.assertEqual(argv[argv.index('--autocompact') + 1], str(shared['autoCompactWindow']),
                             'the flag and settings.json give the same window')

    def test_sessions_take_their_per_user_scratch_as_a_working_directory(self):
        base = self.path / 'scratch'
        base.mkdir()
        (self.path / 'linked-scratch').symlink_to(base)
        _, argv, env = self.launch('claudemore', '--resume', 'x', CLAUDE_CODE_TMPDIR=str(self.path / 'linked-scratch'))
        at = argv.index('--add-dir')
        scratch = base.resolve() / f'claude-{os.getuid()}'
        self.assertEqual(argv[at + 1], str(scratch), 'resolved, as Claude Code compares the physical cwd')
        self.assertTrue(argv[at + 2].startswith('--'), 'the flag takes a list, so another flag ends it')
        self.assertEqual(argv.count('--add-dir'), 1, 'no workgroup, repository or other scratch folder')
        self.assertEqual(argv[-2:], ['--resume', 'x'], 'arguments still pass through last')
        self.assertEqual(env['CLAUDE_CODE_TMPDIR'], str(self.path / 'linked-scratch'), 'the scratch base is unchanged')
        self.assertEqual(stat.S_IMODE(scratch.lstat().st_mode), 0o700, 'as Claude Code makes it')
        _, again, _ = self.launch('claudemore', CLAUDE_CODE_TMPDIR=str(base))
        self.assertEqual(again[again.index('--add-dir') + 1], str(scratch), 'one Claude Code made already')

    def test_a_scratch_folder_that_is_not_the_users_own_is_left_out(self):
        elsewhere = self.path / 'elsewhere'
        elsewhere.mkdir()
        for name, make in (('writable', lambda scratch: (scratch.mkdir(), scratch.chmod(0o777))),
                           ('link', lambda scratch: scratch.symlink_to(elsewhere)),
                           ('file', lambda scratch: scratch.write_text(''))):
            with self.subTest(scratch=name):
                base = self.path / f'base-{name}'
                base.mkdir()
                make(base / f'claude-{os.getuid()}')
                _, argv, _ = self.launch('claudemore', 'x', CLAUDE_CODE_TMPDIR=str(base))
                self.assertNotIn('--add-dir', argv)
                self.assertEqual(argv[-1], 'x')

    def test_remote_control_is_on_only_when_the_setting_reads_true(self):
        for launcher in ('claudemore', 'claudemax'):
            with self.subTest(launcher=launcher, setting='true'):
                p, argv, _ = self.launch(launcher, 'x', DOTFILES_CLAUDE_REMOTE_CONTROL='true')
                self.assertEqual(argv[argv.index('--remote-control') + 1], argv[argv.index('--name') + 1],
                                 'under the session name')
                self.assertEqual(p.stderr, '')
            with self.subTest(launcher=launcher, setting='false'):
                p, argv, _ = self.launch(launcher, 'x', DOTFILES_CLAUDE_REMOTE_CONTROL='false')
                self.assertNotIn('--remote-control', argv)
                self.assertEqual(p.stderr, '', 'turned off on purpose: nothing to say')
                self.assertEqual(argv[-1], 'x', 'arguments still pass through last')
            # A shell that never loaded env.sh: the file is missing or unreadable.
            for setting, reason in ((None, 'this shell has no setting claude.remote_control'),
                                    ('', 'this shell has no setting claude.remote_control'),
                                    ('yes', "reads 'yes', which is neither true nor false")):
                with self.subTest(launcher=launcher, setting=setting):
                    if setting is None:
                        del self.env['DOTFILES_CLAUDE_REMOTE_CONTROL']
                    else:
                        self.env['DOTFILES_CLAUDE_REMOTE_CONTROL'] = setting
                    p, argv, _ = self.launch(launcher, 'x')
                    self.assertNotIn('--remote-control', argv, 'a setting that was not read turns nothing on')
                    self.assertIn(f'{launcher}: starting without remote control: ', p.stderr)
                    self.assertIn(reason, p.stderr)
                    self.assertEqual(argv[-1], 'x', 'the session still starts')


class CodexLaunchers(Fixture):
    """gptmore and gptmax from the agents.codex fragment, with a stub codex."""

    def setUp(self):
        super().setUp()
        self.work = self.path / 'work'
        self.work.mkdir()
        self.cli('codex', f'printf "%s\\n" "$@" > {self.path}/argv')
        self.env.pop('CODEX_CONNECTORS', None)
        self.env.pop('CODEX_HOME', None)
        self.env['HOME'] = str(self.path)

    def launch(self, launcher, *args, **env):
        p = subprocess.run(['/bin/zsh', '-fc', f'source {FEATURES / "agents.codex/zshrc.zsh"}; "$@"', 'test',
                            launcher, *args], cwd=self.work, env=dict(self.env, **env),
                           capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return (self.path / 'argv').read_text().splitlines()

    def test_sessions_attach_to_the_local_server_without_connectors(self):
        argv = self.launch('gptmore', 'resume', '--last')
        self.assertEqual(argv[:4], ['--remote', f'unix://{self.path}/.codex/dotfiles-app-server.sock',
                                    '-C', str(self.work.resolve())])
        self.assertEqual(argv[argv.index('--model') + 1], 'gpt-6.2-sol')
        self.assertIn('model_reasoning_effort=xhigh', argv)
        self.assertEqual(argv[argv.index('--disable') + 1], 'apps', 'no ChatGPT connectors')
        self.assertEqual(argv[-3:], ['--yolo', 'resume', '--last'])
        argv = self.launch('gptmax')
        self.assertEqual(argv[argv.index('--model') + 1], 'gpt-6.3-astra')
        self.assertIn('model_reasoning_effort=max', argv)

    def test_connectors_are_opt_in_per_launch(self):
        self.assertNotIn('--disable', self.launch('gptmore', CODEX_CONNECTORS='1'))

    def test_the_launcher_uses_the_server_endpoint_for_a_custom_codex_home(self):
        home = self.path / 'custom codex'
        argv = self.launch('gptmore', CODEX_HOME=str(home))
        self.assertEqual(argv[:2], ['--remote', f'unix://{home}/dotfiles-app-server.sock'])


class GitsteadRouting(Fixture):
    """The agent launchers started in a gitstead workspace go through gitstead ws run (tool.gitstead)."""

    def setUp(self):
        super().setUp()
        self.work = self.path / 'work/app'
        self.work.mkdir(parents=True)
        self.out = self.path / 'out'
        self.out.mkdir()
        self.cli('claude', f'printf "%s\\n" "$@" > {self.out}/claude')
        self.cli('codex', f'printf "%s\\n" "$@" > {self.out}/codex')
        # Each call's arguments, one a line, then a line of its own to end it.
        self.cli('gitstead', f'printf "%s\\n" "$@" @@ >> {self.out}/gitstead\n'
                             '[ "$1 $2" = "ws where" ] && { echo "${WHERE_OUT-}"; exit "${WHERE_EXIT:-0}"; }\nexit 0')
        self.env.update(HOME=str(self.path))
        for name in ('GITSTEAD_RUN', 'GITSTEAD_WORKSPACE', 'GITSTEAD_AGENT', 'DOTFILES_GITSTEAD_ROUTE_AGENTS',
                     'CODEX_HOME'):
            self.env.pop(name, None)

    def launch(self, launcher, *args, **env):
        fragments = ''.join(f'source {FEATURES / feature / "zshrc.zsh"}; '
                            for feature in ('tool.gitstead', 'agents.claude', 'agents.codex'))
        p = subprocess.run(['/bin/zsh', '-fc', fragments + '"$@"', 'test', launcher, *args], cwd=self.work,
                           env=dict(self.env, **env), capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.out / 'gitstead'
        lines = calls.read_text().splitlines() if calls.exists() else []
        gitstead, call = [], []
        for line in lines:
            if line == '@@':
                gitstead.append(call)
                call = []
                continue
            call.append(line)
        return gitstead

    def started(self, agent):
        file = self.out / agent
        return file.read_text().splitlines() if file.exists() else None

    def test_a_launch_in_a_workspace_runs_through_ws_run(self):
        calls = self.launch('claudemore', 'two words', '--resume', 'x')
        self.assertEqual(calls, [['ws', 'where'], ['ws', 'run', '--no-shell', '--command',
                                                   "claudemore 'two words' --resume x"]])
        self.assertIsNone(self.started('claude'), 'ws run starts the launcher in the replica, not here')
        calls = self.launch('claudemax')
        self.assertEqual(calls[-1], ['ws', 'run', '--no-shell', '--command', 'claudemax'])

    SESSION = '00000000-1111-2222-3333-444444444444'

    def transcript(self, started, *cwds):
        project = self.path / '.claude/projects' / re.sub('[^A-Za-z0-9]', '-', started)
        project.mkdir(parents=True)
        lines = [json.dumps({'type': 'user', 'cwd': cwd}, separators=(',', ':')) for cwd in cwds]
        (project / f'{self.SESSION}.jsonl').write_text('\n'.join(lines) + '\n')
        self.env.pop('CLAUDE_CONFIG_DIR', None)

    def test_a_resumed_session_goes_back_to_its_replica(self):
        # Resumed once in the workspace's folder already, and working below its replica.
        self.transcript('/w/app/agent-6', '/w/app', '/w/app/agent-6/pkg', '/w/app/agent-60', '/w/app')
        for launcher in ('claude', 'claudemore'):
            for flags in (['--resume', self.SESSION], ['-r', self.SESSION], [f'--resume={self.SESSION}']):
                with self.subTest(launcher=launcher, flags=flags):
                    (self.out / 'gitstead').unlink(missing_ok=True)
                    calls = self.launch(launcher, *flags, WHERE_OUT='app agent-6')
                    self.assertEqual(calls[-2], ['ws', 'where', '/w/app/agent-6'])
                    self.assertEqual(calls[-1], ['ws', 'run', 'app', 'agent-6', '--no-shell', '--command',
                                                 ' '.join([launcher, *flags])])
                    self.assertIsNone(self.started('claude'))

    def test_a_resumed_session_without_a_replica_claims_one(self):
        self.transcript('/w/app', '/w/app')
        calls = self.launch('claude', '--resume', self.SESSION, WHERE_OUT='app')
        self.assertEqual(calls[-1][:3], ['ws', 'run', '--no-shell'], "the workspace's own folder is no replica")

    def test_plain_claude_otherwise_starts_here(self):
        for args in ([], ['--resume'], ['--version'], ['-p', '--resume', self.SESSION], ['--', '--resume', self.SESSION]):
            with self.subTest(args=args):
                self.assertEqual(self.launch('claude', *args), [])
                self.assertEqual([a for a in self.started('claude') if a], args)
        self.assertEqual(self.launch('claude', '--resume', self.SESSION, GITSTEAD_RUN='4242'), [],
                         "a run's agent command starts where it is")

    def test_codex_launches_route_the_same_way(self):
        calls = self.launch('gptmore', 'resume', '--last')
        self.assertEqual(calls[-1], ['ws', 'run', '--no-shell', '--command', 'gptmore resume --last'])
        self.assertIsNone(self.started('codex'))

    def test_outside_a_workspace_the_launcher_starts_here(self):
        calls = self.launch('claudemore', 'x', WHERE_EXIT='1')
        self.assertEqual(calls, [['ws', 'where']])
        argv = self.started('claude')
        self.assertEqual(argv[-1], 'x')
        self.assertNotIn('--settings', argv, 'worktree hooks only inside a run')

    def test_the_setting_turns_routing_off(self):
        calls = self.launch('claudemore', DOTFILES_GITSTEAD_ROUTE_AGENTS='false')
        self.assertEqual(calls, [])
        self.assertIsNotNone(self.started('claude'))

    def test_inside_a_run_claude_claims_its_worktrees_from_gitstead(self):
        calls = self.launch('claudemore', 'x', GITSTEAD_RUN='4242', GITSTEAD_WORKSPACE='app', GITSTEAD_AGENT='agent-2')
        self.assertEqual(calls, [], "a run's agent command starts where it is")
        argv = self.started('claude')
        self.assertRegex(argv[argv.index('--name') + 1], r'^app-agent-2@.+-1$')
        hooks = json.loads(argv[argv.index('--settings') + 1])['hooks']
        self.assertEqual(hooks['WorktreeCreate'][0]['hooks'][0]['command'],
                         'gitstead ws claim --hook claude-worktree-create')
        self.assertEqual(hooks['WorktreeRemove'][0]['hooks'][0]['command'],
                         'gitstead ws release --hook claude-worktree-remove')
        self.assertEqual(argv[-1], 'x', 'arguments still pass through last')

    def test_the_shell_a_run_leaves_routes_again(self):
        # GITSTEAD_AGENT without GITSTEAD_RUN: the shell left after a run,
        # whose lease is released; a new agent there takes it again.
        calls = self.launch('claudemore', GITSTEAD_WORKSPACE='app', GITSTEAD_AGENT='agent-2')
        self.assertEqual(calls[-1], ['ws', 'run', '--no-shell', '--command', 'claudemore'])


class CodexAppServer(Fixture):
    """bin/codex-app-server, run beside a stub stable-exec that records its arguments."""

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.env.pop('CODEX_HOME', None)
        shutil.copy(ROOT / 'bin/codex-app-server', self.bin)
        (self.path / 'lib_sh').mkdir()
        shutil.copy(ROOT / 'lib_sh/machine-setting.sh', self.path / 'lib_sh')
        self.cli('stable-exec', f'for a in "$@"; do printf "%s\\0" "$a"; done > {self.path}/argv')
        self.generated = self.home / '.config/dotfiles/generated/env.sh'
        self.generated.parent.mkdir(parents=True)
        self.setting('true')

    def setting(self, value):
        """Write env.sh as apply generates it, with the setting at value."""
        self.generated.write_text(
            '# Generated by `dotfiles apply`; POSIX sh, sourced by every shell and agent.\n'
            f'[ -n "${{DOTFILES_CODEX_REMOTE_CONTROL:-}}" ] || DOTFILES_CODEX_REMOTE_CONTROL={shlex.quote(value)}; '
            'export DOTFILES_CODEX_REMOTE_CONTROL # codex.remote_control\n')

    def start(self):
        return subprocess.run([str(self.bin / 'codex-app-server')], env=dict(self.env, HOME=str(self.home)),
                              capture_output=True, text=True, timeout=30, check=False)

    def serve(self):
        p = self.start()
        self.assertEqual(p.returncode, 0, p.stderr)
        return p, (self.path / 'argv').read_text().split('\0')[:-1]

    def test_the_server_runs_on_its_own_socket(self):
        policy = self.home / '.config/agent-delegation/policy.md'
        policy.parent.mkdir(parents=True)
        policy.write_text('# policy\n')
        _, argv = self.serve()
        self.assertEqual(argv, ['codex', 'app-server', '--remote-control', '--listen',
                                f'unix://{self.home}/.codex/dotfiles-app-server.sock'],
                         'the managed SessionStart hook carries the policy, not -c')

    def test_printing_the_endpoint_does_not_start_the_server(self):
        for home in (self.home / '.codex', self.path / 'custom codex'):
            with self.subTest(home=home):
                env = dict(self.env, HOME=str(self.home), CODEX_HOME=str(home))
                p = subprocess.run([str(self.bin / 'codex-app-server'), '--print-endpoint'], env=env,
                                   capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual((p.returncode, p.stdout, p.stderr),
                                 (0, f'unix://{home}/dotfiles-app-server.sock\n', ''))
                self.assertFalse((self.path / 'argv').exists())
                self.env['CODEX_HOME'] = str(home)
                _, argv = self.serve()
                self.assertEqual(argv[argv.index('--listen') + 1], p.stdout.strip())
                (self.path / 'argv').unlink()

    def test_remote_control_follows_the_setting_apply_generated(self):
        """launchd loads no env.sh, so the script reads the setting from it."""
        _, argv = self.serve()
        self.assertIn('--remote-control', argv)
        self.setting('false')
        _, argv = self.serve()
        self.assertEqual(argv, ['codex', 'app-server', '--listen',
                                f'unix://{self.home}/.codex/dotfiles-app-server.sock'])

    def test_the_shells_value_goes_first_as_it_does_in_env_sh(self):
        self.env['DOTFILES_CODEX_REMOTE_CONTROL'] = 'false'
        _, argv = self.serve()
        self.assertNotIn('--remote-control', argv)
        self.setting('false')
        self.env['DOTFILES_CODEX_REMOTE_CONTROL'] = 'true'
        _, argv = self.serve()
        self.assertIn('--remote-control', argv)
        self.env['DOTFILES_CODEX_REMOTE_CONTROL'] = ''
        _, argv = self.serve()
        self.assertNotIn('--remote-control', argv, 'an empty value is no value: env.sh sets its own over it')

    def test_a_setting_that_cannot_be_read_starts_nothing(self):
        """Only `true` serves with remote control, so a machine whose profile
        turns it off never gets it from a missing or broken file."""
        def missing():
            self.generated.unlink()

        def unreadable():
            self.generated.chmod(0o000)

        def absent():
            self.generated.write_text("OTHER_SETTING='1'; export OTHER_SETTING # other.setting\n")

        def broken():
            self.generated.write_text('if then\n')

        def no_helper():
            (self.path / 'lib_sh/machine-setting.sh').unlink()

        cases = (('the file is missing', missing, f'{self.generated} cannot be read'),
                 ('the file is unreadable', unreadable, f'{self.generated} cannot be read'),
                 ('the file lacks the setting', absent,
                  f'{self.generated} does not set DOTFILES_CODEX_REMOTE_CONTROL'),
                 ('the file does not load', broken, f'{self.generated} could not be loaded'),
                 ('the helper is missing', no_helper, 'machine-setting.sh'),
                 ('the value is no boolean', lambda: self.setting('yes'), "reads 'yes', which is neither true nor false"))
        for name, arrange, reason in cases:
            with self.subTest(name):
                self.generated.parent.mkdir(parents=True, exist_ok=True)
                if self.generated.exists():
                    self.generated.chmod(0o644)
                self.setting('true')
                shutil.copy(ROOT / 'lib_sh/machine-setting.sh', self.path / 'lib_sh')
                arrange()
                if name == 'the file is unreadable' and os.access(self.generated, os.R_OK):
                    self.skipTest('this user reads every file')
                p = self.start()
                self.assertEqual(p.returncode, 78, p.stdout + p.stderr)
                self.assertIn('codex-app-server: not starting: setting codex.remote_control ', p.stderr)
                self.assertIn(reason, p.stderr)
                self.assertFalse((self.path / 'argv').exists(), 'codex was not started')


class FakeAppServer:
    """A Codex app-server stand-in on a Unix socket: WebSocket JSON-RPC answering
    initialize, thread/loaded/list (two threads a page) and thread/read. It serves
    VERSION until launchctl's audit records a kickstart, then AFTER_RESTART. A
    real server needs a model call to have an active turn, hence the stand-in.

    Misbehaviour on request: thread/read answers an error for the threads in
    VANISHING, which then leave the loaded list, and for those in UNREADABLE,
    which stay; ENDLESS_LIST pages empty lists forever; MUTE answers initialize
    with nothing but notifications.

    Like Codex, the user agent names ORIGINATOR, the first client's name, when
    one is given, rather than each client's own."""

    GUID = b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

    class Failure(Exception):
        pass

    def __init__(self, path, audit, version, statuses=(), after_restart=None, vanishing=(), unreadable=(),
                 endless_list=False, mute=False, originator=None):
        import socket
        import threading
        self.audit, self.version, self.after_restart = audit, version, after_restart
        self.originator = originator
        self.statuses = list(statuses)
        self.vanishing, self.unreadable, self.gone = set(vanishing), set(unreadable), set()
        self.endless_list, self.mute = endless_list, mute
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(8)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        self.server.close()

    def serving(self):
        restarted = self.audit.exists() and 'kickstart' in self.audit.read_text()
        version = self.after_restart if restarted and self.after_restart else self.version
        return version

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                try:
                    self.session(conn)
                except (OSError, ValueError):
                    pass

    @staticmethod
    def read_exact(conn, size):
        data = b''
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk:
                raise OSError('closed')
            data += chunk
        return data

    def session(self, conn):
        import base64
        import hashlib
        request = b''
        while b'\r\n\r\n' not in request:
            request += conn.recv(4096)
        key = re.search(rb'Sec-WebSocket-Key: (\S+)', request).group(1)
        accept = base64.b64encode(hashlib.sha1(key + self.GUID).digest())
        conn.sendall(b'HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n'
                     b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
        while True:
            first, second = self.read_exact(conn, 2)
            size = second & 0x7F
            if size == 126:
                size = int.from_bytes(self.read_exact(conn, 2), 'big')
            elif size == 127:
                size = int.from_bytes(self.read_exact(conn, 8), 'big')
            mask = self.read_exact(conn, 4)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self.read_exact(conn, size)))
            if first & 0x0F == 0x8:
                return
            message = json.loads(payload)
            if 'id' not in message:
                continue
            # A notification first: clients must skip what is not their answer.
            notification = {'jsonrpc': '2.0', 'method': 'thread/status/changed', 'params': {}}
            self.send(conn, notification)
            if self.mute and message['method'] == 'initialize':
                while True:  # until the client gives up and the send fails
                    time.sleep(0.05)
                    self.send(conn, notification)
            try:
                reply = {'jsonrpc': '2.0', 'id': message['id'], 'result': self.answer(message)}
            except self.Failure as err:
                reply = {'jsonrpc': '2.0', 'id': message['id'], 'error': {'code': -32600, 'message': str(err)}}
            self.send(conn, reply)

    def answer(self, message):
        method, params = message['method'], message.get('params') or {}
        if method == 'initialize':
            name = params['clientInfo']['name']
            originator = self.originator or name
            return {'userAgent': f'{originator}/{self.serving()} (Mac OS 26.0; arm64) unknown ({name}; 1)'}
        if method == 'thread/loaded/list':
            if self.endless_list:
                return {'data': [], 'nextCursor': 'more'}
            start = int(params.get('cursor') or 0)
            ids = [f'thread-{i}' for i in range(len(self.statuses)) if i not in self.gone]
            more = start + 2 < len(ids)
            return {'data': ids[start:start + 2], 'nextCursor': str(start + 2) if more else None}
        if method == 'thread/read':
            index = int(params['threadId'].split('-')[1])
            if index in self.vanishing:
                self.gone.add(index)
            if index in self.vanishing or index in self.unreadable:
                raise self.Failure(f'thread not loaded: {params["threadId"]}')
            return {'thread': {'id': params['threadId'], 'status': self.statuses[index]}}
        raise ValueError(method)

    @staticmethod
    def send(conn, message):
        data = json.dumps(message).encode()
        header = bytes([0x81, len(data)]) if len(data) < 126 else bytes([0x81, 126]) + len(data).to_bytes(2, 'big')
        conn.sendall(header + data)


@unittest.skipUnless(sys.platform == 'darwin', 'the Codex service is macOS-only')
class CodexUpdate(CaskFlags, Fixture):
    """bin/codex-update: the codex cask from a stub brew, the app-server faked on a
    Unix socket, launchctl the suite's stub launchd."""

    IDLE: Final = {'type': 'idle'}
    RUNNING: Final = {'type': 'active', 'activeFlags': []}
    ASKING: Final = {'type': 'active', 'activeFlags': ['waitingOnUserInput']}

    def setUp(self):
        super().setUp()
        self.prefix = self.path / 'homebrew'
        (self.prefix / 'bin').mkdir(parents=True)
        self.install('0.2.0')
        # Codex links the socket path it is given to a short one in /private/tmp; so does this.
        short = Path(tempfile.mkdtemp(prefix='cu-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, short, ignore_errors=True)
        self.socket = short / 's'
        codex_home = self.path / 'codex home'
        codex_home.mkdir()
        (codex_home / 'dotfiles-app-server.sock').symlink_to(self.socket)
        self.api = self.path / 'codex.json'
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.2.0'}))
        self.brew_audit = self.path / 'brew-audit'
        self.cli('brew', f'printf "%s\\n" "$*" >> {self.brew_audit}\n'
                         # Whether this run holds the sync lock: lockf is refused (75) while it does.
                         f'(exec 9>>"{self.path}/logs/sync.flock"; /usr/bin/lockf -s -t 0 9) '
                         f'|| echo "lock held" >> {self.brew_audit}\n'
                         'if [ "$1" = upgrade ]; then\n'
                         f'  v=$(sed -n \'s/.*"version": "\\([^"]*\\)".*/\\1/p\' {self.api})\n'
                         f'  mkdir -p "{self.prefix}/Caskroom/codex/$v/bin" && touch "{self.prefix}/Caskroom/codex/$v/bin/codex"\n'
                         f'  ln -sfn "../Caskroom/codex/$v/bin/codex" "{self.prefix}/bin/codex"\n'
                         'fi')
        self.loaded('com.ashtonian.codex-remote-control', running=True)
        self.env.update(HOMEBREW_PREFIX=str(self.prefix), CODEX_HOME=str(codex_home),
                        CODEX_UPDATE_API_URL=self.api.as_uri(), CODEX_UPDATE_RESTART_WAIT='5',
                        CODEX_UPDATE_TIMEOUT='5', XDG_STATE_HOME=str(self.path / 'state'))
        for name in ('CODEX_UPDATE_CHECK_SECONDS', 'CODEX_UPDATE_FORCE_HOURS', 'CODEX_UPDATE_STAMP',
                     'CODEX_UPDATE_VERIFY_TIMEOUT', 'CODEX_UPDATE_RUN_TIMEOUT', 'CODEX_UPDATE_BREW_TIMEOUT'):
            self.env.pop(name, None)

    def install(self, version):
        release = self.prefix / 'Caskroom/codex' / version
        (release / 'bin').mkdir(parents=True)
        (release / 'bin/codex').touch()
        link = self.prefix / 'bin/codex'
        link.unlink(missing_ok=True)
        link.symlink_to(f'../Caskroom/codex/{version}/bin/codex')

    def serve(self, version, *statuses, after_restart=None, **misbehaviour):
        server = FakeAppServer(self.socket, self.launchd / '.audit', version, statuses, after_restart,
                               **misbehaviour)
        self.addCleanup(server.close)

    def run_update(self, *args, **env):
        p = subprocess.run([str(ROOT / 'bin/codex-update'), *args], env=dict(self.env, **env),
                           capture_output=True, text=True, timeout=60, check=False)
        return p

    def kickstarts(self):
        return [c for c in self.launchctl_calls() if c.startswith('kickstart')]

    def brew_calls(self):
        return self.brew_audit.read_text().splitlines() if self.brew_audit.exists() else []

    def test_an_idle_server_on_an_old_release_is_restarted_onto_the_installed_one(self):
        self.serve('0.1.0', self.IDLE, self.IDLE, self.IDLE, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.kickstarts(), [f'kickstart -k gui/{os.getuid()}/com.ashtonian.codex-remote-control'])
        self.assertIn('the app-server serves the installed codex version=0.2.0', p.stdout)

    def test_active_threads_defer_the_restart(self):
        for status in (self.RUNNING, self.ASKING):
            with self.subTest(status=status):
                self.serve('0.1.0', self.IDLE, self.IDLE, status, after_restart='0.2.0')
                p = self.run_update()
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(self.kickstarts(), [])
                self.assertIn('deferring the app-server restart: threads are active', p.stdout)
                self.assertIn('active=1', p.stdout)
                self.socket.unlink()

    def test_active_threads_are_cut_once_the_release_is_older_than_the_force_window(self):
        self.serve('0.1.0', self.RUNNING, after_restart='0.2.0')
        release = self.prefix / 'Caskroom/codex/0.2.0'
        day_ago = time.time() - 25 * 3600
        os.utime(release, (day_ago, day_ago))  # APFS moves the birth time back with it
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.kickstarts()), 1)
        self.assertIn('WARN restarting the app-server onto the installed codex', p.stdout)
        self.socket.unlink()
        (self.launchd / '.audit').unlink()
        self.serve('0.2.0', self.RUNNING, after_restart='0.3.0')
        self.install('0.3.0')
        p = self.run_update(CODEX_UPDATE_FORCE_HOURS='0')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.kickstarts()), 1, 'a window of 0 restarts at once')

    def test_a_current_server_is_left_alone_and_nothing_is_logged(self):
        self.serve('0.2.0', self.RUNNING)
        p = self.run_update()
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        self.assertEqual(self.kickstarts(), [])

    def test_the_version_is_read_whatever_the_first_client_was_called(self):
        for originator in ('Codex Desktop', 'a/b'):
            with self.subTest(originator=originator):
                self.socket.unlink(missing_ok=True)
                self.serve('0.2.0', self.IDLE, originator=originator)
                p = self.run_update()
                self.assertEqual((p.returncode, p.stdout), (0, ''), p.stderr)
                self.assertEqual(self.kickstarts(), [])
                self.assertEqual(json.loads(self.run_update('--status').stdout)['serving'], '0.2.0')

    def test_a_server_that_is_not_answering_is_reported_not_restarted(self):
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('WARN the app-server is not answering', p.stdout)
        self.assertEqual(self.kickstarts(), [])

    def test_a_thread_that_unloads_while_it_is_read_counts_as_idle(self):
        self.serve('0.1.0', self.IDLE, self.RUNNING, self.IDLE, vanishing={1}, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.kickstarts()), 1)

    def test_a_loaded_thread_that_cannot_be_read_leaves_the_restart_for_later(self):
        self.serve('0.1.0', self.IDLE, self.RUNNING, unreadable={1}, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('WARN reading the app-server state', p.stdout)
        self.assertIn('thread-1 is loaded but unreadable', p.stdout)
        self.assertEqual(self.kickstarts(), [])

    def test_a_thread_list_that_never_ends_is_cut_off(self):
        self.serve('0.1.0', endless_list=True, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('did not end within 1000 pages', p.stdout)
        self.assertEqual(self.kickstarts(), [])

    def test_a_server_that_only_sends_notifications_times_out(self):
        self.serve('0.1.0', mute=True, after_restart='0.2.0')
        started = time.monotonic()
        p = self.run_update(CODEX_UPDATE_TIMEOUT='1')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('WARN the app-server is not answering', p.stdout)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(self.kickstarts(), [])

    def test_a_failed_kickstart_fails_the_run(self):
        (self.launchd / 'com.ashtonian.codex-remote-control').unlink()
        self.serve('0.1.0', self.IDLE, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('ERROR restarting the app-server', p.stdout)
        self.assertIn('status=113', p.stdout)

    def flag_installed_release(self, team):
        """Make the installed 0.2.0 a quarantined program signed by TEAM."""
        release = self.prefix / 'Caskroom/codex/0.2.0'
        self.stub_codesign()
        shutil.rmtree(release)
        self.flagged_release(release, 'codex', team=team)
        return release

    def test_a_flagged_release_is_cleared_before_the_restart(self):
        release = self.flag_installed_release('2DC432GLL2')
        self.serve('0.1.0', self.IDLE, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.quarantined(release), ['resources/data.json'], 'the programs are clear')
        cleared = p.stdout.index('INFO cleared the quarantine flag from the installed codex version=0.2.0')
        self.assertLess(cleared, p.stdout.index('restarting the app-server'))
        self.assertEqual(len(self.kickstarts()), 1)
        p = self.run_update()
        self.assertEqual((p.returncode, p.stdout), (0, ''), 'a cleared release logs nothing more')

    def test_a_release_that_fails_the_check_is_never_rolled_out(self):
        release = self.flag_installed_release('ZZZZZ99999')
        self.serve('0.1.0', self.IDLE, after_restart='0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('ERROR the installed codex failed the release check', p.stdout)
        self.assertIn('of team 2DC432GLL2', p.stdout)
        self.assertEqual(self.kickstarts(), [])
        self.assertEqual(len(self.quarantined_files(release)), 3)

    def test_a_server_still_on_the_old_release_after_the_restart_fails_the_run(self):
        self.serve('0.1.0')
        p = self.run_update(CODEX_UPDATE_RESTART_WAIT='1')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('ERROR the restarted app-server is not serving the installed codex', p.stdout)

    def test_a_newer_cask_is_upgraded_under_the_sync_lock_and_rolled_out(self):
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        self.serve('0.2.0', self.IDLE, after_restart='0.3.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.brew_calls(), ['update --quiet', 'lock held', 'upgrade --cask codex', 'lock held'])
        self.assertEqual(len(self.kickstarts()), 1)
        self.assertIn('version=0.3.0', p.stdout)

    def test_a_new_release_is_cleared_before_the_sync_lock_is_given_back(self):
        self.stub_codesign()
        self.sign('codex', 'devid notarized team=2DC432GLL2')
        release = self.prefix / 'Caskroom/codex/0.3.0'
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        self.cli('brew', 'if [ "$1" = upgrade ]; then\n'
                         f'  mkdir -p "{release}/bin" && cp /usr/bin/true "{release}/bin/codex"\n'
                         f'  xattr -w com.apple.quarantine "{self.QUARANTINE}" "{release}/bin/codex"\n'
                         f'  ln -sfn ../Caskroom/codex/0.3.0/bin/codex "{self.prefix}/bin/codex"\n'
                         'fi')
        checks = self.path / 'checks'
        # Each codesign check records whether this run still holds the sync lock.
        hook = (f'if (exec 9>>"{self.path}/logs/sync.flock"; /usr/bin/lockf -s -t 0 9); '
                f'then echo free >> "{checks}"; else echo held >> "{checks}"; fi')
        self.serve('0.2.0', self.IDLE, after_restart='0.3.0')
        p = self.run_update(DOTFILES_TEST_CODESIGN_HOOK=hook)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(checks.read_text().split(), ['held'])
        self.assertEqual(self.quarantined_files(release), [])
        self.assertIn('the app-server serves the installed codex version=0.3.0', p.stdout)

    def test_versions_compare_as_numbers(self):
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.10.0'}))
        self.serve('0.2.0', self.IDLE, after_restart='0.10.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('upgrade --cask codex', self.brew_calls())
        self.assertIn('the app-server serves the installed codex version=0.10.0', p.stdout)

    def test_an_older_or_unreadable_cask_version_is_not_installed(self):
        self.serve('0.2.0')
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.1.9'}))
        p = self.run_update()
        self.assertEqual((p.returncode, p.stdout), (0, ''), p.stderr)
        self.api.write_text(json.dumps({'token': 'codex', 'version': 'nightly'}))
        p = self.run_update(CODEX_UPDATE_CHECK_SECONDS='0')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("WARN comparing codex versions installed=0.2.0 available=nightly", p.stdout)
        self.assertEqual(self.brew_calls(), [])

    def test_a_held_sync_lock_leaves_the_upgrade_to_the_next_run(self):
        import fcntl
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        self.serve('0.2.0')
        (self.path / 'logs').mkdir()
        with open(self.path / 'logs/sync.flock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            p = self.run_update()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.brew_calls(), [])
        self.assertIn('deferring the codex upgrade: a sync or update holds the sync lock', p.stdout)
        p = self.run_update()
        self.assertIn('upgrade --cask codex', self.brew_calls(), 'the next run retries at once')

    def test_the_api_is_read_once_per_check_interval(self):
        self.serve('0.2.0')
        p = self.run_update()
        self.assertEqual((p.returncode, p.stdout), (0, ''), p.stderr)
        self.api.unlink()
        p = self.run_update()
        self.assertEqual((p.returncode, p.stdout), (0, ''), 'the stamp is fresh, so the API is not read')
        p = self.run_update(CODEX_UPDATE_CHECK_SECONDS='0')
        self.assertIn('WARN reading the codex cask version', p.stdout)
        self.assertEqual(self.brew_calls(), [])

    def hanging_brew(self):
        """A brew whose update starts a child and waits on it; returns the file
        that names the child."""
        child = self.path / 'brew-child.pid'
        self.cli('brew', f'if [ "$1" = update ]; then sleep 300 & echo $! > "{child}"; wait; fi')
        return child

    def assert_gone(self, child):
        pid = int(child.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)
        self.fail(f"brew's child {pid} outlived the run")

    def test_a_brew_that_times_out_is_stopped_with_what_it_started(self):
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        child = self.hanging_brew()
        self.serve('0.2.0')
        p = self.run_update(CODEX_UPDATE_BREW_TIMEOUT='1')
        self.assert_gone(child)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('ERROR brew timed out; stopped it with what it started command=update --quiet', p.stdout)

    def test_a_stopped_run_stops_brew_before_it_gives_the_sync_lock_back(self):
        import fcntl
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        child = self.hanging_brew()
        self.serve('0.2.0')
        run = subprocess.Popen([str(ROOT / 'bin/codex-update')], env=self.env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
        for _ in range(200):
            if child.exists() and child.read_text().strip():
                break
            time.sleep(0.05)
        run.terminate()
        out, err = run.communicate(timeout=30)
        self.assert_gone(child)
        self.assertEqual(run.returncode, 143, out + err)
        self.assertIn("ERROR stopped; ended what it had started reason='SIGTERM'", out)
        with open(self.path / 'logs/sync.flock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_brew_update_and_the_upgrade_share_one_budget(self):
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        self.cli('brew', 'if [ "$1" = update ]; then sleep 2; else sleep 3; fi')
        self.serve('0.2.0')
        p = self.run_update(CODEX_UPDATE_BREW_TIMEOUT='4')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('ERROR brew timed out; stopped it with what it started command=upgrade --cask codex seconds=4',
                      p.stdout)

    def test_a_run_that_reaches_its_deadline_is_stopped_with_what_it_started(self):
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        child = self.hanging_brew()
        self.serve('0.2.0')
        started = time.monotonic()
        p = self.run_update(CODEX_UPDATE_RUN_TIMEOUT='2')
        self.assertLess(time.monotonic() - started, 15)
        self.assert_gone(child)
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        self.assertIn("ERROR stopped; ended what it had started reason='CODEX_UPDATE_RUN_TIMEOUT passed'", p.stdout)

    def test_a_failed_upgrade_fails_the_run_and_waits_for_the_next_check(self):
        self.api.write_text(json.dumps({'token': 'codex', 'version': '0.3.0'}))
        self.cli('brew', 'echo "Error: Download failed" >&2; exit 1')
        self.serve('0.2.0')
        p = self.run_update()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("ERROR brew failed command=update --quiet status=1 output='Error: Download failed'", p.stdout)
        p = self.run_update()
        self.assertEqual((p.returncode, p.stdout), (0, ''), 'retried at the next check, not every run')

    def test_codex_from_elsewhere_is_unavailable(self):
        (self.prefix / 'bin/codex').unlink()
        p = self.run_update()
        self.assertEqual(p.returncode, 69, p.stdout + p.stderr)

    def test_bad_settings_are_usage_errors(self):
        for name, value in (('CODEX_UPDATE_FORCE_HOURS', '-1'), ('CODEX_UPDATE_CHECK_SECONDS', '1h'),
                            ('CODEX_UPDATE_TIMEOUT', '0'), ('CODEX_UPDATE_VERIFY_TIMEOUT', '0'),
                            ('CODEX_UPDATE_RUN_TIMEOUT', '0')):
            with self.subTest(name=name):
                p = self.run_update(**{name: value})
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn(name, p.stdout)
        self.assertEqual(self.run_update('--restart').returncode, 2)

    def test_status_reports_what_is_installed_and_served(self):
        self.serve('0.1.0', self.IDLE, self.RUNNING, self.IDLE)
        p = self.run_update('--status')
        self.assertEqual(p.returncode, 0, p.stderr)
        report = json.loads(p.stdout)
        self.assertEqual({k: report[k] for k in ('installed', 'serving', 'loaded_threads', 'active_threads')},
                         {'installed': '0.2.0', 'serving': '0.1.0', 'loaded_threads': 3, 'active_threads': 1})
        self.assertEqual(self.kickstarts(), [])

    def runnable_codex(self):
        """A codex this suite may start. Never a quarantined one: launched from a
        process with no terminal, it opens a Gatekeeper dialog on the Mac, and
        every launch of that release, the user's included, waits until someone
        answers it. A cask release is cloned and cleared by bin/unquarantine."""
        found = shutil.which('codex')
        if found is None:
            self.skipTest('codex required')
        codex = Path(os.path.realpath(found))
        release = codex.parent.parent
        if codex.parent.name == 'bin' and release.parent.name == 'codex' and release.parent.parent.name == 'Caskroom':
            clone = self.path / 'codex-release'
            copied = subprocess.run(['cp', '-Rc', release, clone], capture_output=True, timeout=120, check=False)
            if copied.returncode != 0:
                self.skipTest(f'{release} cannot be cloned into {self.path}')
            cleared = subprocess.run(['/bin/zsh', '-f', str(ROOT / 'bin/unquarantine'), 'codex', str(clone)],
                                     env=self.env, capture_output=True, text=True, timeout=300, check=False)
            if cleared.returncode != 0:
                self.skipTest(f'{release} fails bin/unquarantine (offline?): {cleared.stderr.strip()}')
            codex = clone / 'bin/codex'
        flagged = subprocess.run(['xattr', '-p', 'com.apple.quarantine', codex], capture_output=True, check=False)
        if flagged.returncode == 0:
            self.skipTest(f'{codex} is quarantined')
        return codex

    def test_a_real_app_server_reports_its_version_and_threads(self):
        codex = self.runnable_codex()
        codex_home = Path(self.env['CODEX_HOME'])
        endpoint = codex_home / 'dotfiles-app-server.sock'
        endpoint.unlink()
        server = subprocess.Popen([codex, 'app-server', '--listen', f'unix://{endpoint}'],
                                  env=dict(self.env, CODEX_HOME=str(codex_home), HOME=str(self.path)),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            # Codex links the endpoint to a short socket in /private/tmp and
            # leaves both behind when it is stopped.
            short = os.path.realpath(endpoint)
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)
            if short != str(endpoint) and '/codex-daemon-' in short:
                for leftover in (short, short + '.lock'):
                    Path(leftover).unlink(missing_ok=True)

        self.addCleanup(stop)
        version = subprocess.run([codex, '--version'], capture_output=True, text=True, check=True,
                                 timeout=60).stdout.split()[-1]
        for _ in range(100):
            report = json.loads(self.run_update('--status').stdout)
            if report.get('serving'):
                break
            time.sleep(0.2)
        self.assertEqual((report['serving'], report['loaded_threads'], report['active_threads']), (version, 0, 0))


class Delegation(unittest.TestCase):
    """The scout and reader subagents are one definition in two encodings."""

    HOME = FEATURES / 'agents.delegation/home'
    # What a Claude subagent's file adds after the shared instructions.
    STANDING = '\n## Standing rules\n'

    def test_codex_roles_match_the_claude_subagents(self):
        for name in ('scout', 'reader'):
            with self.subTest(name):
                _, front, body = (self.HOME / f'.claude/agents/{name}.md').read_text().split('---\n', 2)
                claude = dict(line.split(': ', 1) for line in front.strip().splitlines())
                role = tomllib.loads((self.HOME / f'.codex/agents/{name}.toml').read_text())
                self.assertEqual((claude['name'], role['name']), (name, name))
                # Codex states a role's model in its description itself.
                self.assertEqual(role['description'], re.sub(r' Runs on \w+\.$', '', json.loads(claude['description'])))
                shared, _, own = body.partition(self.STANDING)
                self.assertEqual(role['developer_instructions'].strip(), shared.strip())
                # A Codex role reads AGENTS.md. The Claude subagent starts without the
                # rules files and memory, so its file states the rules its role needs.
                self.assertEqual(claude['omitClaudeMd'], 'true')
                self.assertTrue(own.strip(), 'the rules it no longer inherits')
                self.assertEqual(role['features'], {'apps': False, 'plugins': False})
                self.assertTrue(role['model'] and role['model_reasoning_effort'])




class AgentRules(unittest.TestCase):
    """What every agent carries on every request has a bound."""

    HOME = FEATURES / 'agents.rules/home/.claude'
    # Bytes of CLAUDE.md, which every request sends (about 375 tokens per 1,000).
    # A guide needed for only some work goes in references/ instead.
    BUDGET = 50_000

    def test_the_shared_rules_fit_their_budget(self):
        size = len((self.HOME / 'CLAUDE.md').read_bytes())
        self.assertLessEqual(size, self.BUDGET, f'CLAUDE.md is {size} bytes; move a guide to references/ or trim')

    def test_the_rules_and_the_references_name_each_other(self):
        rules = (self.HOME / 'CLAUDE.md').read_text()
        linked = tomllib.loads((FEATURES / 'agents.rules/feature.toml').read_text())['provides']['link']
        shipped = sorted(p.name for p in (self.HOME / 'references').glob('*.md'))
        named = sorted(set(re.findall(r'`~/\.claude/references/([^`]+)`', rules)))
        self.assertEqual(named, shipped, 'a rule names every reference, and only ones that exist')
        for name in shipped:
            self.assertIn(f'.claude/references/{name}', linked, 'apply links it into the home')


class SubagentEconomics(Fixture):
    SCRIPT = FEATURES / 'agents.claude/bin/claude-subagent-economics'

    def run_script(self, projects):
        return subprocess.run([sys.executable, '-I', str(self.SCRIPT), '--projects', str(projects), '--days', '7'],
                              env=self.env, capture_output=True, text=True, timeout=30, check=False)

    def test_prices_a_subagent_run_against_its_parent(self):
        session = self.path / 'projects/project/session'
        (session / 'subagents').mkdir(parents=True)
        usage = {'input_tokens': 1000, 'cache_creation_input_tokens': 2000, 'cache_read_input_tokens': 3000,
                 'output_tokens': 400}
        (session / 'subagents/agent-1.meta.json').write_text(json.dumps({'agentType': 'scout', 'toolUseId': 'toolu_1'}))
        (session / 'subagents/agent-1.jsonl').write_text(
            json.dumps({'type': 'assistant', 'message': {'id': 'm1', 'usage': usage,
                                                         'content': [{'type': 'text', 'text': 'x' * 40}]}}) + '\n')
        parent = [{'type': 'user', 'toolUseId': 'toolu_1'}] + [
            {'type': 'assistant', 'message': {'id': f'p{i}'}} for i in range(3)]
        (self.path / 'projects/project/session.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in parent))
        p = self.run_script(self.path / 'projects')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('runs: 1  by type: scout=1', p.stdout)
        self.assertRegex(p.stdout, r'parent requests until the next compaction +p25= +3\.00')

    def test_no_runs_is_exit_1(self):
        (self.path / 'projects').mkdir()
        p = self.run_script(self.path / 'projects')
        self.assertEqual(p.returncode, 1)
        self.assertIn('no subagent runs', p.stderr)


class GpgAgentSupervisor(Fixture):
    """bin/gpg-agent-supervisor against a fake agent: the PID that answers on
    gpg's socket is the content of a file, and gpgconf's --launch starts the
    next PID from 501 unless DOTFILES_TEST_AGENT_FAILS is set."""

    SCRIPT = 'bin/gpg-agent-supervisor'

    def setUp(self):
        super().setUp()
        self.agent = self.path / 'agent.pid'
        self.calls = self.path / 'calls'
        self.env.update(FAKE_AGENT=str(self.agent), FAKE_NEXT=str(self.path / 'next.pid'),
                        CALLS=str(self.calls))
        self.cli('gpg-connect-agent', '''
case " $* " in *" --no-autostart "*) ;; *) echo "autostart $*" >>"$CALLS" ;; esac
if [ -s "$FAKE_AGENT" ]; then echo "D $(cat "$FAKE_AGENT")"; echo OK
else echo 'gpg-connect-agent: no gpg-agent running in this session' >&2; fi''')
        self.cli('gpgconf', '''
echo "gpgconf $*" >>"$CALLS"
case "$*" in
  '--kill gpg-agent') rm -f "$FAKE_AGENT" ;;
  '--launch gpg-agent')
    [ -s "$FAKE_AGENT" ] && exit 0
    [ -n "${DOTFILES_TEST_AGENT_FAILS:-}" ] && exit 0
    next=$(( $(cat "$FAKE_NEXT" 2>/dev/null || echo 500) + 1 ))
    echo "$next" >"$FAKE_NEXT"; echo "$next" >"$FAKE_AGENT" ;;
esac''')

    def running(self, pid):
        self.agent.write_text(f'{pid}\n')

    def answering(self):
        return self.agent.read_text().strip() if self.agent.exists() else None

    def recorded(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_start_replaces_the_running_agent(self):
        self.running(100)
        p = self.bash('start_agent', source=self.SCRIPT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), '501')
        self.assertEqual(self.answering(), '501')

    def test_check_keeps_the_agent_it_started(self):
        self.running(501)
        p = self.bash('check_agent 501', source=self.SCRIPT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), '501')
        self.assertEqual(self.recorded(), [])

    def test_check_replaces_an_agent_started_elsewhere(self):
        self.running(777)
        p = self.bash('check_agent 501', source=self.SCRIPT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), '501')
        self.assertEqual(self.answering(), '501')
        self.assertIn('gpg-agent 777 was started outside this login', p.stderr)

    def test_check_restarts_a_stopped_agent(self):
        p = self.bash('check_agent 400', source=self.SCRIPT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), '501')
        self.assertEqual(self.answering(), '501')
        self.assertIn('gpg-agent 400 is gone', p.stderr)

    def test_an_agent_that_never_answers_fails_the_start(self):
        self.env['DOTFILES_TEST_AGENT_FAILS'] = '1'
        p = self.bash('start_agent', source=self.SCRIPT)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), '')
        self.assertIn('gpg-agent did not start', p.stderr)

    def test_never_autostarts_an_agent_from_its_own_queries(self):
        self.running(777)
        self.bash('check_agent "$(start_agent)"', source=self.SCRIPT)
        self.assertEqual([c for c in self.recorded() if c.startswith('autostart')], [])

    def test_refuses_an_invalid_interval_before_touching_the_agent(self):
        self.running(777)
        for value in ('0', '1.5', 'ten'):
            with self.subTest(value=value):
                self.env['GPG_AGENT_SUPERVISOR_SECONDS'] = value
                p = subprocess.run(['/bin/bash', str(ROOT / self.SCRIPT)], cwd=self.path, env=self.env,
                                   capture_output=True, text=True, timeout=20, check=False)
                self.assertEqual(p.returncode, 64)
                self.assertIn('GPG_AGENT_SUPERVISOR_SECONDS', p.stderr)
                self.assertEqual(self.answering(), '777')


class OtelAgent(Fixture):
    SCRIPT = ROOT / 'bin/otel-agent'
    CONFIG = FEATURES / 'agents.otel-agent/home/.config/otel-agent/config.yaml'
    VERSION = re.search(r'OTELCOL_VERSION=(\S+)', (ROOT / 'bin/otel-agent').read_text())[1]
    PLATFORM = 'darwin_arm64' if os.uname().machine == 'arm64' else 'darwin_amd64'
    TOKEN = 'a' * 48

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.enrolled = self.home / '.local/share/otel-agent'
        self.state = self.home / '.local/state/otel-agent'
        self.libexec = self.home / '.local/libexec/otelcol'
        self.config = self.home / '.config/otel-agent/config.yaml'
        self.curl_audit = self.path / 'curl-audit'
        self.env.update(HOME=str(self.home), OTEL_TEST_CURL=str(self.curl_audit))
        for name in ('OTEL_AGENT_HOME', 'OTEL_AGENT_STATE', 'OTEL_AGENT_LIBEXEC', 'OTEL_AGENT_CONFIG',
                     'OTEL_AGENT_HOST', 'OTEL_AGENT_KUBE_CONTEXT', 'XDG_STATE_HOME'):
            self.env.pop(name, None)
        # dotfiles apply loads the collector's LaunchAgent once this Mac is enrolled.
        self.engine_calls = self.stub_engine(loads=['com.ashtonian.otel-agent'])
        self.target = f'gui/{os.getuid()}/com.ashtonian.otel-agent'
        # Downloads fail unless a test serves an archive; every call is recorded.
        # The collector's health check answers while self.healthy exists.
        self.healthy = self.path / 'collector-healthy'
        self.env['OTEL_TEST_HEALTHY'] = str(self.healthy)
        self.cli('curl', 'printf "%s\\n" "$*" >> "$OTEL_TEST_CURL"\n'
                 'out=; url=; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; url=$1; shift; done\n'
                 'case $url in http://127.0.0.1:13134/) [ -e "$OTEL_TEST_HEALTHY" ]; exit ;; esac\n'
                 '[ -n "${OTEL_TEST_ARCHIVE:-}" ] && [ -n "$out" ] && cp "$OTEL_TEST_ARCHIVE" "$out" && exit 0\n'
                 'exit 7')
        # launchd starts the job again on kickstart: $OTEL_TEST_RESTART stands in for it.
        self.cli('launchctl', LAUNCHCTL_STUB +
                 '\nif [ "$1" = kickstart ] && [ -n "${OTEL_TEST_RESTART:-}" ]; then eval "$OTEL_TEST_RESTART"; fi')

    def run_agent(self, *args, input=None):
        return subprocess.run(['/bin/zsh', '-f', str(self.SCRIPT), *args],
                              cwd=self.path, env=self.env, input=input,
                              capture_output=True, text=True, timeout=30, check=False)

    def calls(self, suffix=''):
        if suffix == '.curl':
            return self.curl_audit.read_text().splitlines() if self.curl_audit.exists() else []
        return self.launchctl_calls()

    def restart_starts(self, serving):
        """What a kickstart leads to: launchd runs serve again, and the
        collector it starts answers its health check, or exits and does not."""
        serve = f'/bin/zsh -f {shlex.quote(str(self.SCRIPT))} serve >/dev/null'
        health = f'touch {shlex.quote(str(self.healthy))}' if serving else f'rm -f {shlex.quote(str(self.healthy))}'
        self.env['OTEL_TEST_RESTART'] = f'{serve}; {health}'

    def install_collector(self, directory=None):
        """A stand-in collector that prints what serve handed it."""
        collector = self.libexec / (directory or f'{self.VERSION}_{self.PLATFORM}') / 'otelcol-contrib'
        collector.parent.mkdir(parents=True)
        collector.write_text('#!/bin/sh\nprintf "%s\\n" "args=$*" "gateway=$OTEL_AGENT_GATEWAY" '
                             '"token=$OTEL_AGENT_TOKEN" "host=$OTEL_AGENT_HOST" "queue=$OTEL_AGENT_QUEUE"\n')
        collector.chmod(0o755)
        return collector

    def enroll(self, host='workstation'):
        self.enrolled.mkdir(parents=True)
        (self.enrolled / 'endpoint').write_text('https://gateway.example\n')
        (self.enrolled / 'token').write_text(self.TOKEN + '\n')
        if host:
            (self.enrolled / 'host').write_text(host + '\n')
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text('receivers: {}\n')

    def test_serve_runs_pinned_collector_with_enrolled_gateway_host_and_queue(self):
        self.install_collector()
        self.enroll('notebook')
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = dict(line.split('=', 1) for line in p.stdout.splitlines())
        self.assertEqual(lines['args'], f'--config={self.config}')
        self.assertEqual(lines['gateway'], 'https://gateway.example')
        self.assertEqual(lines['token'], self.TOKEN)
        self.assertEqual(lines['host'], 'notebook')
        self.assertEqual(lines['queue'], str(self.state / 'queue'))
        self.assertEqual(stat.S_IMODE((self.state / 'queue').stat().st_mode), 0o700)
        self.assertTrue((self.state / 'serving').read_text().strip())

    def test_serve_adds_each_conf_d_fragment_after_the_config_by_name(self):
        self.install_collector()
        self.enroll()
        fragments = self.config.parent / 'conf.d'
        fragments.mkdir()
        for name in ('b.yaml', 'a.yaml', 'notes.txt'):
            (fragments / name).write_text('receivers: {}\n')
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = dict(line.split('=', 1) for line in p.stdout.splitlines())
        self.assertEqual(lines['args'], f'--config={self.config} --config={fragments}/a.yaml --config={fragments}/b.yaml')

    def test_host_environment_overrides_the_enrolled_name(self):
        self.install_collector()
        self.enroll('notebook')
        self.env['OTEL_AGENT_HOST'] = 'desktop'
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('host=desktop', p.stdout)

    def test_serve_refuses_until_the_mac_is_enrolled_with_a_host(self):
        self.install_collector()
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 78)
        self.assertIn('otel-agent enroll', p.stderr)
        # Enrolled before host names existed: the token is the old shared one.
        self.enroll(host=None)
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 78)
        self.assertIn('no host name configured', p.stderr)
        self.env['OTEL_AGENT_HOST'] = 'Example-Mac-desktop'
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 78)
        self.assertIn('not a short lowercase name', p.stderr)

    def test_serve_installs_a_release_the_pin_moved_to_and_verifies_it(self):
        # A pull moved the pin; the old release is still installed.
        old = self.install_collector('0.163.1')
        self.enroll()
        archive = self.path / 'otelcol.tar.gz'
        archive.write_bytes(b'not the pinned archive')
        self.env['OTEL_TEST_ARCHIVE'] = str(archive)
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 65)
        self.assertIn('checksum mismatch', p.stderr)
        [download] = self.calls('.curl')
        self.assertTrue(download.endswith(
            f'/releases/download/v{self.VERSION}/otelcol-contrib_{self.VERSION}_{self.PLATFORM}.tar.gz'), download)
        self.assertTrue(old.exists(), 'nothing is removed until the new release is in place')
        self.assertFalse((self.libexec / f'{self.VERSION}_{self.PLATFORM}').exists())

    def test_a_failed_download_is_reported(self):
        self.enroll()
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 69)
        self.assertIn('downloading https://github.com/', p.stderr)

    def test_a_download_that_never_answers_ends_within_its_limit(self):
        """The real curl, with the limits the script gives it, against a
        server that accepts the connection and never answers."""
        import socket
        silent = socket.socket()
        self.addCleanup(silent.close)
        silent.bind(('127.0.0.1', 0))
        silent.listen()
        self.cli('curl', 'args=()\nfor arg in "$@"; do\n'
                 f'  case $arg in https://*) arg=http://127.0.0.1:{silent.getsockname()[1]}/release ;; esac\n'
                 '  args+=("$arg")\ndone\nexec /usr/bin/curl "${args[@]}"')
        self.env.update(OTEL_AGENT_CONNECT_TIMEOUT='1', OTEL_AGENT_DOWNLOAD_TIMEOUT='1')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 69, p.stderr)
        self.assertIn('downloading https://github.com/', p.stderr)
        self.assertFalse(self.libexec.exists(), 'nothing was installed')

    def test_limits_that_are_not_whole_seconds_are_refused(self):
        for name, value in (('OTEL_AGENT_CONNECT_TIMEOUT', '0'), ('OTEL_AGENT_DOWNLOAD_TIMEOUT', 'soon'),
                            ('OTEL_AGENT_HEALTH_TIMEOUT', '-1'), ('OTEL_AGENT_HEALTH_TIMEOUT', '1.5')):
            with self.subTest(name=name, value=value):
                p = subprocess.run(['/bin/zsh', '-f', str(self.SCRIPT), 'check'], cwd=self.path,
                                   env=dict(self.env, **{name: value}), capture_output=True, text=True, timeout=30,
                                   check=False)
                self.assertEqual(p.returncode, 78)
                self.assertIn(f"otel-agent: {name} is '{value}', not a whole number of seconds", p.stderr)

    def test_an_architecture_without_a_pinned_release_is_refused(self):
        self.cli('uname', 'echo ppc')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 69)
        self.assertIn('no otelcol-contrib release is pinned for ppc', p.stderr)
        self.assertEqual(self.calls('.curl'), [])

    def test_install_keeps_only_the_pinned_release(self):
        self.install_collector()
        self.install_collector(f'0.163.1_{self.PLATFORM}')
        other = 'darwin_amd64' if self.PLATFORM == 'darwin_arm64' else 'darwin_arm64'
        self.install_collector(f'{self.VERSION}_{other}')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(sorted(d.name for d in self.libexec.iterdir()), [f'{self.VERSION}_{self.PLATFORM}'])
        self.assertIn('otel-agent enroll HOST', p.stdout)
        self.assertEqual(self.engine_calls(), [], 'the LaunchAgent waits for enrollment')
        self.assertNotIn('kickstart', ' '.join(self.calls()))

    def test_install_removes_only_the_releases_it_made(self):
        """OTEL_AGENT_LIBEXEC can name a directory that holds other things."""
        shared = self.path / 'shared libexec'
        self.env['OTEL_AGENT_LIBEXEC'] = str(shared)
        self.libexec = shared
        self.install_collector()
        self.install_collector(f'0.163.1_{self.PLATFORM}')
        strays = ('another-tool', '0.163.1', f'0.163.1_{self.PLATFORM}.bak', 'v0.163.1_darwin_arm64', '1.2.3_linux_amd64')
        for name in strays:
            (shared / name).mkdir()
            (shared / name / 'data').write_text('not a collector release\n')
        (shared / 'notes.txt').write_text('a file\n')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(sorted(entry.name for entry in shared.iterdir()),
                         sorted([f'{self.VERSION}_{self.PLATFORM}', 'notes.txt', *strays]))
        for name in strays:
            self.assertEqual((shared / name / 'data').read_text(), 'not a collector release\n')

    def test_configure_stores_gateway_host_and_token_privately_and_starts_the_agent(self):
        self.install_collector()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('')
        p = self.run_agent('configure', 'https://gateway.example/', 'desktop', input=self.TOKEN + '\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.enrolled / 'endpoint').read_text(), 'https://gateway.example\n')
        self.assertEqual((self.enrolled / 'token').read_text(), self.TOKEN + '\n')
        self.assertEqual((self.enrolled / 'host').read_text(), 'desktop\n')
        self.assertEqual(stat.S_IMODE(self.enrolled.stat().st_mode), 0o700)
        for name in ('endpoint', 'token', 'host'):
            self.assertEqual(stat.S_IMODE((self.enrolled / name).stat().st_mode), 0o600)
        self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        self.assertEqual(self.engine_calls(), [f'apply --repo {ROOT}'], 'apply installs and loads the agent')
        self.assertTrue((self.launchd / 'com.ashtonian.otel-agent').exists())

    def test_configure_restarts_a_loaded_collector_on_the_new_token(self):
        self.install_collector()
        self.enroll()
        self.loaded('com.ashtonian.otel-agent')
        p = self.run_agent('configure', 'https://gateway.example', 'desktop', input=self.TOKEN + '\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'kickstart -k {self.target}', self.calls())
        self.assertEqual(self.engine_calls(), [])

    def test_configure_reports_a_collector_its_feature_does_not_install(self):
        self.install_collector()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('')
        self.engine_calls = self.stub_engine()
        p = self.run_agent('configure', 'https://gateway.example', 'desktop', input=self.TOKEN + '\n')
        self.assertEqual(p.returncode, 78, p.stderr)
        self.assertIn('enable the agents.otel-agent feature', p.stderr)

    def test_the_launchagent_waits_for_enrollment_and_restarts_while_enrolled(self):
        feature = tomllib.loads((FEATURES / 'agents.otel-agent/feature.toml').read_text())
        [agent] = feature['provides']['launch_agent']
        self.assertEqual(agent['when_exists'][-1], '~/.local/share/otel-agent/host',
                         'configure writes the host file last')
        template = (FEATURES / 'agents.otel-agent' / agent['plist']).read_text()
        self.assertIn('<key>$HOME/.local/share/otel-agent/host</key>', template)

    def test_configure_rejects_plain_http_short_tokens_and_hostnames(self):
        self.install_collector()
        for args, token, status in ((('http://gateway.example', 'desktop'), self.TOKEN, 64),
                                    (('https://gateway.example', 'desktop'), 'short', 65),
                                    (('https://gateway.example', 'Example-Mac-desktop'), self.TOKEN, 64),
                                    (('https://gateway.example',), self.TOKEN, 64)):
            with self.subTest(args=args):
                p = self.run_agent('configure', *args, input=token + '\n')
                self.assertEqual(p.returncode, status, p.stderr)
        self.assertFalse(self.enrolled.exists())

    def test_enroll_reads_this_hosts_token_and_gateway_from_the_cluster(self):
        self.install_collector()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('')
        audit = self.path / 'kubectl-audit'
        self.env['OTEL_TEST_KUBECTL'] = str(audit)
        self.cli('kubectl', 'printf "%s\\n" "$*" >> "$OTEL_TEST_KUBECTL"\ncase "$*" in\n'
                 '  *render-domains*) printf home.example | base64 ;;\n'
                 f'  *otel-gateway-token-notebook*) printf {self.TOKEN} | base64 ;;\n'
                 '  *) exit 1 ;;\nesac')
        p = self.run_agent('enroll', 'notebook', '--context', 'admin@cluster')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.enrolled / 'endpoint').read_text(), 'https://otel.home.example\n')
        self.assertEqual((self.enrolled / 'token').read_text(), self.TOKEN + '\n')
        self.assertEqual((self.enrolled / 'host').read_text(), 'notebook\n')
        self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        calls = audit.read_text().splitlines()
        self.assertTrue(all(call.startswith('--context=admin@cluster ') for call in calls), calls)
        self.assertTrue(any('-n monitoring get secret otel-gateway-token-notebook' in call for call in calls), calls)

    def test_enroll_without_a_secret_for_the_host_stores_nothing(self):
        self.cli('kubectl', 'case "$*" in *render-domains*) printf home.example | base64 ;; '
                 '*) echo "secrets not found" >&2; exit 1 ;; esac')
        p = self.run_agent('enroll', 'laptop')
        self.assertEqual(p.returncode, 69)
        self.assertIn('otel-gateway-token-laptop', p.stderr)
        self.assertFalse(self.enrolled.exists())

    def test_enroll_without_kubectl_explains_piping_the_token_in(self):
        self.env['PATH'] = f'{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin'
        p = self.run_agent('enroll', 'desktop')
        self.assertEqual(p.returncode, 69)
        self.assertIn('otel-agent configure URL desktop on the destination Mac', p.stderr)
        self.assertFalse((self.enrolled / 'token').exists())

    def test_converge_skips_a_mac_that_never_enrolled(self):
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout + p.stderr, '')
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.calls('.curl'), [])

    def test_converge_restarts_the_collector_only_when_what_it_runs_from_changed(self):
        self.install_collector()
        self.enroll()
        self.assertEqual(self.run_agent('serve').returncode, 0)
        self.loaded('com.ashtonian.otel-agent', running=True)
        self.healthy.touch()
        self.restart_starts(serving=True)
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([call for call in self.calls() if not call.startswith('print ')], [])
        # A pull changes the config the running collector started from.
        self.config.write_text('receivers: {otlp: {}}\n')
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'kickstart -k {self.target}', self.calls())
        self.assertIn('restarted the collector', p.stdout)
        # A feature adds a pipeline, then goes.
        self.assertEqual(self.run_agent('serve').returncode, 0)
        fragment = self.config.parent / 'conf.d/host-metrics.yaml'
        fragment.parent.mkdir()
        fragment.write_text('receivers: {}\n')
        restarts = lambda: self.calls().count(f'kickstart -k {self.target}')
        self.assertEqual(self.run_agent('converge').returncode, 0)
        self.assertEqual(restarts(), 2)
        self.assertEqual(self.run_agent('serve').returncode, 0)
        fragment.unlink()
        self.assertEqual(self.run_agent('converge').returncode, 0)
        self.assertEqual(restarts(), 3)

    def test_converge_restarts_a_collector_that_is_not_serving(self):
        """serve stamps what it starts from before the collector runs, so the
        stamp also matches a collector that exits on its configuration."""
        self.install_collector()
        self.enroll()
        self.assertEqual(self.run_agent('serve').returncode, 0)
        self.loaded('com.ashtonian.otel-agent', running=True)
        self.restart_starts(serving=True)
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls().count(f'kickstart -k {self.target}'), 1, 'the stamp matched, and nothing answered')
        self.assertIn('restarted the collector', p.stdout)
        p = self.run_agent('converge')
        self.assertEqual((p.returncode, p.stdout), (0, ''), p.stderr)
        self.assertEqual(self.calls().count(f'kickstart -k {self.target}'), 1, 'serving now: left alone')

    def test_converge_fails_when_the_restarted_collector_does_not_serve(self):
        self.install_collector()
        self.enroll()
        self.assertEqual(self.run_agent('serve').returncode, 0)
        self.loaded('com.ashtonian.otel-agent', running=True)
        self.env['OTEL_AGENT_HEALTH_TIMEOUT'] = '0'
        for name, serving in (('the collector exits on its configuration', False), ('serve never starts it', None)):
            with self.subTest(name):
                if serving is None:
                    self.env.pop('OTEL_TEST_RESTART', None)
                else:
                    self.restart_starts(serving=serving)
                p = self.run_agent('converge')
                self.assertEqual(p.returncode, 70, p.stdout + p.stderr)
                self.assertIn(f'restarted the collector on otelcol-contrib {self.VERSION}, and after 0s it does not '
                              'answer at http://127.0.0.1:13134/', p.stderr)
                self.assertNotIn('restarted the collector', p.stdout)

    def test_converge_reports_a_collector_apply_did_not_load(self):
        self.install_collector()
        self.enroll()
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 78)
        self.assertIn('dotfiles apply loads it while the agents.otel-agent feature is on', p.stderr)

    def test_converge_reports_a_mac_enrolled_without_a_host(self):
        self.install_collector()
        self.enroll(host=None)
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 78)
        self.assertIn('otel-agent enroll HOST', p.stderr)
        self.assertEqual(self.calls(), [])

    def test_status_shows_host_queue_and_counters(self):
        self.install_collector()
        self.enroll('notebook')
        (self.state / 'queue').mkdir(parents=True)
        (self.state / 'queue/exporter_otlp_http_logs_logs').write_bytes(b'\0' * (3 << 20))
        self.loaded('com.ashtonian.otel-agent', running=True)
        metrics = self.path / 'metrics.txt'
        metrics.write_text(
            'otelcol_exporter_queue_size{data_type="logs",exporter="otlp_http/logs"} 1.572864e+06\n'
            'otelcol_exporter_queue_capacity{data_type="logs",exporter="otlp_http/logs"} 8.05306368e+08\n'
            'otelcol_exporter_queue_capacity{data_type="metrics",exporter="otlp_http/metrics"} 2.147483648e+09\n'
            'otelcol_exporter_queue_size{data_type="metrics",exporter="otlp_http/metrics"} 0\n'
            'otelcol_exporter_queue_capacity{data_type="metrics",exporter="otlp_http/host"} 3.3554432e+08\n'
            'otelcol_exporter_queue_size{data_type="metrics",exporter="otlp_http/host"} 1.048576e+06\n'
            'otelcol_exporter_sent_log_records{exporter="otlp_http/logs"} 12\n')
        (self.config.parent / 'conf.d').mkdir()
        (self.config.parent / 'conf.d/host-metrics.yaml').write_text('receivers: {}\n')
        self.cli('curl', f'case "$*" in *8889*) cat {metrics} ;; esac')
        p = self.run_agent('status')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('service:   running', p.stdout)
        self.assertIn('host:      notebook', p.stdout)
        self.assertIn(f'queue:     3 MiB on disk in {self.state}/queue', p.stdout)
        self.assertIn('health:    ok', p.stdout)
        self.assertIn('fragments: host-metrics.yaml', p.stdout)
        self.assertRegex(p.stdout, r'queue otlp_http/logs +1\.5 of 768 MiB')
        self.assertRegex(p.stdout, r'queue otlp_http/metrics +0\.0 of 2048 MiB')
        self.assertRegex(p.stdout, r'queue otlp_http/host +1\.0 of 320 MiB')
        self.assertRegex(p.stdout, r'otelcol_exporter_sent_log_records +12')

    def test_unknown_command_is_a_usage_error(self):
        self.assertEqual(self.run_agent('bogus').returncode, 64)

    def test_collector_config_deletes_identity_and_content_keys(self):
        text = self.CONFIG.read_text()
        # Every delete pattern, with `*alias` resolved to its `&anchor` value.
        anchors = dict(re.findall(r"&(\w+) '([^']+)'", text))
        patterns = [re.compile(literal or anchors[ref])
                    for ref, literal in re.findall(r"pattern: (?:[&*](\w+) ?)?(?:'([^']+)')?", text)]
        deleted = lambda key: any(p.search(key) for p in patterns)
        for key in ('user.email', 'user.id', 'user.account_id', 'user.account_uuid',
                    'organization.id', 'prompt', 'prompt_text', 'response', 'tool_input',
                    'tool_parameters', 'arguments', 'output', 'error', 'error.message',
                    'auth.error', 'body', 'diff'):
            self.assertTrue(deleted(key), key)
        for key in ('tool_name', 'tool_result_size_bytes', 'duration_ms', 'event.name',
                    'session.id', 'mcp_server', 'model', 'service.name', 'error_type'):
            self.assertFalse(deleted(key), key)

    def test_collector_config_queue_files_have_room_above_every_queue(self):
        # A queue file holds about 1.3 times its queue's bytes. The queue limit
        # must bind before the file's, or a full file also refuses the writes
        # that acknowledge delivered batches.
        text = self.CONFIG.read_text()
        queues = [int(size) for size in re.findall(r'^\s+queue_size: (\d+)', text, re.MULTILINE)]
        self.assertEqual(len(queues), 3, 'one queue per signal, and one for hardware metrics')
        self.assertEqual(len(re.findall(r'^\s+storage: file_storage/queue$', text, re.MULTILINE)), 3)
        self.assertEqual(len(re.findall(r'^\s+sizer: bytes$', text, re.MULTILINE)), 3)
        max_size = int(re.search(r'^\s+max_size: (\d+)', text, re.MULTILINE)[1])
        self.assertGreaterEqual(max_size, 1.4 * max(queues))
        self.assertRegex(text, r'(?m)^\s+on_rebound: true$')

    def test_collector_config_batches_where_requests_leave_each_queue(self):
        # Without batching an exporter sends every request a client made on
        # its own. A `batch` processor ahead of the queue is the component the
        # collector is removing, and holds accepted data in memory.
        text = self.CONFIG.read_text()
        fragment = HostMetrics.FRAGMENT.read_text()
        pipelines = re.findall(r'^\s+processors: \[(.*)\]$', text + fragment, re.MULTILINE)
        self.assertEqual(len(pipelines), 3, 'logs, metrics and hardware metrics')
        for processors in pipelines:
            self.assertNotIn('batch', processors.split(', '))
        self.assertNotRegex(text, r'(?m)^  batch:')
        batch = re.search(r'^(\s+)batch: &batch\n((?:\1  .*\n)+)', text, re.MULTILINE)
        settings = dict(re.findall(r'(\w+): (\S+)', batch[2]))
        self.assertEqual(settings, {'enabled': 'true', 'sizer': 'items', 'min_size': '8192',
                                    'flush_timeout': '5s'})
        self.assertEqual(len(re.findall(r'^\s+batch: \*batch$', text, re.MULTILINE)), 2)

@unittest.skipUnless(sys.platform == 'darwin', 'host-metrics reads macOS registries through plutil')
class HostMetrics(Fixture):
    """bin/host-metrics against stand-ins for the exporters and the macOS tools
    it reads: notifyutil, ioreg, diskutil, smartctl and lsof."""

    SCRIPT = ROOT / 'bin/host-metrics'
    FRAGMENT = FEATURES / 'macos.host-metrics/home/.config/otel-agent/conf.d/host-metrics.yaml'
    # smartctl's JSON for studio's three drives, serial numbers replaced.
    DRIVES = ROOT / 'tests/fixtures/smartctl'

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.state = self.home / '.local/state/host-metrics'
        self.textfile = self.state / 'textfile'
        self.fake = self.path / 'fake'
        self.fake.mkdir()
        self.env.update(HOME=str(self.home), FAKE=str(self.fake), HOST_METRICS_NODE_EXPORTER_PORT='9100',
                        HOST_METRICS_MACMON_PORT='9101', HOST_METRICS_SMART_INTERVAL='300',
                        HOST_METRICS_SMARTCTL_TIMEOUT='60', HOST_METRICS_SMARTCTL_KILL_AFTER='5')
        self.env.pop('HOST_METRICS_STATE', None)
        for name in ('node_exporter', 'macmon'):
            self.cli(name, 'printf "%s\\n" "$0" "$@"')
        self.cli('sysctl', 'echo "${FAKE_ARM64:-1}"')
        self.cli('lsof', 'cat "$FAKE/lsof" 2>/dev/null; exit 0')
        self.cli('notifyutil', 'echo "com.apple.system.thermalpressurelevel ${FAKE_THERMAL:-0}"')
        self.cli('ioreg', 'cat "$FAKE/battery.plist" 2>/dev/null; exit 0')
        self.cli('diskutil', 'case "$1" in list) cat "$FAKE/disks.plist" ;; info) cat "$FAKE/info-$3.plist" ;; esac')
        self.cli('smartctl', 'printf "%s\\n" "$*" >> "$FAKE/smartctl-calls"\n'
                 'for last; do :; done; disk=${last#/dev/}\n'
                 '[ ! -f "$FAKE/hang-$disk" ] || sleep 30\n'
                 # A read that ignores TERM, as one inside a system call does: the
                 # same process, so its ID tells whether it was ended.
                 '[ ! -f "$FAKE/deaf-$disk" ] || { echo $$ > "$FAKE/deaf-$disk.pid"; trap "" TERM; exec sleep 300; }\n'
                 'cat "$FAKE/smart-$disk.json"; exit "$(cat "$FAKE/smart-$disk.exit")"')
        self.disks()

    def run_metrics(self, *args):
        return subprocess.run(['/bin/bash', str(self.SCRIPT), *args], cwd=self.path, env=self.env,
                              capture_output=True, text=True, timeout=30, check=False)

    def disks(self, *disks):
        """diskutil's physical disks: each (name, bytes, smartctl's output, exit status),
        the output a dict for JSON or a string as it is."""
        (self.fake / 'disks.plist').write_bytes(plistlib.dumps({'WholeDisks': [d[0] for d in disks]}))
        for name, size, report, status in disks:
            (self.fake / f'info-{name}.plist').write_bytes(plistlib.dumps({'TotalSize': size}))
            (self.fake / f'smart-{name}.json').write_text(report if isinstance(report, str) else json.dumps(report))
            (self.fake / f'smart-{name}.exit').write_text(str(status))

    def drive(self, name):
        report = json.loads((self.DRIVES / f'{name}.json').read_text())
        return report, report['smartctl']['exit_status']

    def expected_samples(self, device, report, size):
        """What smartctl_exporter 0.15.0 would export for this NVMe drive (smartctl.go),
        computed from its JSON here, values smartctl did not report left out."""
        health = report['nvme_smart_health_information_log']
        d = f'device="{device}"'
        info = ','.join([d, 'interface="nvme"', 'protocol="NVMe"', 'model_family="unknown"',
                         f'model_name="{report["model_name"]}"', f'serial_number="{report["serial_number"]}"',
                         'ata_additional_product_id="unknown"', f'firmware_version="{report["firmware_version"]}"',
                         'ata_version=""', 'sata_version=""', 'form_factor=""', 'scsi_vendor=""', 'scsi_product=""',
                         'scsi_revision=""', 'scsi_version=""'])
        samples = [f'smartctl_device{{{info}}} 1',
                   f'smartctl_device_smartctl_exit_status{{{d}}} {report["smartctl"]["exit_status"]}',
                   f'smartctl_device_capacity_bytes{{{d}}} {report.get("nvme_total_capacity", size)}']
        if 'nvme_total_capacity' in report:
            samples.append(f'smartctl_device_nvme_capacity_bytes{{{d}}} {report["nvme_total_capacity"]}')
        samples.append(f'smartctl_device_power_on_seconds{{{d}}} {report["power_on_time"]["hours"] * 3600}')
        samples += [f'smartctl_device_temperature{{{d},temperature_type="{kind}"}} {value}'
                    for kind, value in report['temperature'].items()]
        samples += [f'smartctl_device_power_cycle_count{{{d}}} {report["power_cycle_count"]}',
                    f'smartctl_device_smart_status{{{d}}} 1']
        for field in ('percentage_used', 'available_spare', 'available_spare_threshold', 'critical_warning',
                      'media_errors', 'num_err_log_entries'):
            samples.append(f'smartctl_device_{field}{{{d}}} {health[field]}')
        samples += [f'smartctl_device_bytes_read{{{d}}} {health["data_units_read"] * 512000}',
                    f'smartctl_device_bytes_written{{{d}}} {health["data_units_written"] * 512000}']
        return samples

    def samples(self, lines, device):
        return [line for line in lines if f'device="{device}"' in line]

    def textfile_lines(self, name):
        return (self.textfile / name).read_text().splitlines()

    def test_node_exporter_publishes_its_loopback_address_and_serves_the_textfiles(self):
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 0, p.stderr)
        args = p.stdout.splitlines()
        self.assertEqual(args[0], str(self.bin / 'node_exporter'))
        self.assertIn('--web.listen-address=127.0.0.1:9100', args)
        self.assertIn(f'--collector.textfile.directory={self.textfile}', args)
        self.assertIn('--collector.filesystem.mount-points-include=^/$', args, 'no external volume is read')
        self.assertIn('--no-collector.thermal', args)
        self.assertEqual((self.state / 'targets/node-exporter.json').read_text(), '[{"targets": ["127.0.0.1:9100"]}]\n')
        self.assertTrue(self.textfile.is_dir())

    def test_a_port_another_process_holds_stops_the_exporter_and_withdraws_its_target(self):
        (self.state / 'targets').mkdir(parents=True)
        (self.state / 'targets/node-exporter.json').write_text('[{"targets": ["127.0.0.1:9100"]}]\n')
        (self.fake / 'lsof').write_text('p4242\ncsomething\n')
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 75)
        self.assertIn('port 9100 is taken by something', p.stderr)
        self.assertEqual(p.stdout, '', 'node_exporter did not start')
        self.assertFalse((self.state / 'targets/node-exporter.json').exists(), 'the collector does not scrape it')

    def test_ports_come_from_the_generated_settings_and_must_be_valid(self):
        del self.env['HOST_METRICS_NODE_EXPORTER_PORT']
        generated = self.home / '.config/dotfiles/generated/env.sh'
        generated.parent.mkdir(parents=True)
        generated.write_text("export HOST_METRICS_NODE_EXPORTER_PORT='9200'\n")
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('--web.listen-address=127.0.0.1:9200', p.stdout.splitlines())
        self.env['HOST_METRICS_NODE_EXPORTER_PORT'] = '80'
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 78)
        self.assertIn("HOST_METRICS_NODE_EXPORTER_PORT='80': want a whole number from 1024 to 65535", p.stderr)

    def test_macmon_samples_once_a_minute_on_loopback_and_only_on_apple_silicon(self):
        p = self.run_metrics('macmon')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines()[1:], ['serve', '--host', '127.0.0.1', '--port', '9101', '--interval', '60000'])
        self.assertEqual((self.state / 'targets/macmon.json').read_text(), '[{"targets": ["127.0.0.1:9101"]}]\n')
        self.env['FAKE_ARM64'] = '0'
        p = self.run_metrics('macmon')
        self.assertEqual(p.returncode, 78)
        self.assertIn('Intel Mac', p.stderr)

    def test_collect_writes_thermal_pressure_and_no_battery_on_a_desktop(self):
        self.env['FAKE_THERMAL'] = '2'
        (self.fake / 'battery.plist').write_bytes(plistlib.dumps([{'BatteryInstalled': False}]))
        (self.textfile).mkdir(parents=True)
        (self.textfile / 'battery.prom').write_text('macos_battery_cycle_count 1\n')  # from before
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('macos_thermal_pressure_level 2', self.textfile_lines('thermal.prom'))
        self.assertFalse((self.textfile / 'battery.prom').exists())
        self.assertEqual([f.name for f in self.textfile.iterdir() if not f.name.endswith('.prom')], [], 'no scratch left')

    def test_an_unreadable_thermal_pressure_removes_the_old_reading_and_fails_the_run(self):
        self.textfile.mkdir(parents=True)
        (self.textfile / 'thermal.prom').write_text('macos_thermal_pressure_level 0\n')
        self.env['FAKE_THERMAL'] = 'unknown'
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 1)
        self.assertIn('unexpected thermal pressure reading', p.stderr)
        self.assertFalse((self.textfile / 'thermal.prom').exists())

    def test_collect_reads_a_laptop_battery_where_either_macos_layout_keeps_it(self):
        capacities = {'DesignCapacity': 6075, 'NominalChargeCapacity': 5136, 'AppleRawMaxCapacity': 4986}
        expected = ['macos_battery_cycle_count 402', 'macos_battery_design_cycle_count 1000',
                    'macos_battery_design_capacity_ampere_hours 6.075',
                    'macos_battery_nominal_capacity_ampere_hours 5.136',
                    'macos_battery_max_capacity_ampere_hours 4.986']
        for layout in ({'BatteryData': capacities}, capacities):  # macOS 27, then earlier releases
            entry = {'BatteryInstalled': True, 'CycleCount': 402, 'DesignCycleCount9C': 1000, **layout}
            (self.fake / 'battery.plist').write_bytes(plistlib.dumps([entry]))
            p = self.run_metrics('collect')
            self.assertEqual(p.returncode, 0, p.stderr)
            samples = [line for line in self.textfile_lines('battery.prom') if not line.startswith('#')]
            self.assertEqual(samples, expected)

    def test_smart_reports_each_drive_as_smartctl_exporter_would_apples_included(self):
        apple, apple_status = self.drive('apple-ssd-ap0512z')
        samsung, samsung_status = self.drive('samsung-ssd-9100-pro-2tb')
        wd, wd_status = self.drive('wd-black-sn7100-2tb')
        self.assertEqual(apple_status, 4, "Apple's SSD has no error-information log page")
        self.disks(('disk0', 500277792768, apple, apple_status),
                   ('disk4', 2000398934016, samsung, samsung_status),
                   ('disk6', 2000398934016, wd, wd_status))
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, '', 'exit bit 2 alone is no failure')
        lines = self.textfile_lines('smart.prom')
        for device, report in (('disk0', apple), ('disk4', samsung), ('disk6', wd)):
            self.assertEqual(sorted(self.samples(lines, device)), sorted(self.expected_samples(device, report, 500277792768)),
                             device)
        self.assertIn('smartctl_devices{} 3', lines)
        self.assertIn('smartctl_version{json_format_version="1.0",smartctl_version="7.5",svn_revision="5714",'
                      'build_info="(local build)"} 1', lines)
        families = [line.split()[2] for line in lines if line.startswith('# TYPE')]
        self.assertEqual(len(families), len(set(families)), 'one HELP and TYPE per family')
        self.assertEqual(families[:4], ['smartctl_version', 'smartctl_devices', 'smartctl_device',
                                        'smartctl_device_smartctl_exit_status'])
        self.assertIn('# TYPE smartctl_device_bytes_written counter', lines)
        self.assertIn('# TYPE smartctl_device_available_spare gauge', lines, 'a level that can fall')
        self.assertEqual(self.fake.joinpath('smartctl-calls').read_text().splitlines()[0],
                         '--json --info --health --attributes --capabilities --tolerance=verypermissive '
                         '--nocheck=standby --format=brief --log=error /dev/disk0', "smartctl_exporter's arguments")

    def test_a_disk_that_does_not_answer_shows_its_exit_status_and_the_others_keep_their_data(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        standby = {'json_format_version': [1, 0],
                   'smartctl': {'version': [7, 5], 'messages': [
                       {'string': 'Device is in STANDBY mode, exit(2)', 'severity': 'information'}], 'exit_status': 2},
                   'device': {'name': '/dev/disk3', 'type': 'nvme', 'protocol': 'NVMe'}}
        odd = dict(apple, model_name='Example "Pro" \\ 2TB')
        self.disks(('disk0', 500277792768, apple, status),
                   ('disk3', 1, standby, 2),
                   ('disk5', 1, '{"json_format_version": [1, 0], "smartctl": {', 0),  # cut short
                   ('disk7', 1, odd, 0))
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = self.textfile_lines('smart.prom')
        self.assertEqual(self.samples(lines, 'disk3'), ['smartctl_device_smartctl_exit_status{device="disk3"} 2'])
        self.assertEqual(self.samples(lines, 'disk5'), ['smartctl_device_smartctl_exit_status{device="disk5"} 2'],
                         'output that is not JSON counts as not answering')
        self.assertEqual(sorted(self.samples(lines, 'disk0')), sorted(self.expected_samples('disk0', apple, 500277792768)))
        self.assertIn('model_name="Example \\"Pro\\" \\\\ 2TB"', self.samples(lines, 'disk7')[0], 'escaped')
        self.assertIn('smartctl_devices{} 4', lines)
        self.assertIn('smartctl read nothing from disk3 (exit 2)', p.stderr)
        self.assertIn('smartctl left no JSON for disk5 (exit 0)', p.stderr)

    def test_a_smartctl_read_past_its_timeout_is_ended_and_reported_as_not_answering(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 500277792768, apple, status), ('disk4', 1, apple, status))
        (self.fake / 'hang-disk4').touch()
        self.env['HOST_METRICS_SMARTCTL_TIMEOUT'] = '1'
        started = time.monotonic()
        p = self.run_metrics('collect')
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = self.textfile_lines('smart.prom')
        self.assertEqual(self.samples(lines, 'disk4'), ['smartctl_device_smartctl_exit_status{device="disk4"} 2'])
        self.assertIn('smartctl_device_percentage_used{device="disk0"} 7', lines)
        self.assertIn('smartctl did not finish reading disk4 within 1s', p.stderr)

    def dotfiles_state(self, agents=(), attention=(), completed=None, failed=None):
        """What dotfiles apply and sync.sh left under the state directory."""
        state = self.home / '.local/state/dotfiles'
        state.mkdir(parents=True, exist_ok=True)
        applied = {'version': 1, 'agents': {label: {'path': f'/Library/{label}.plist'} for label in agents}}
        (state / 'applied.json').write_text(json.dumps(applied))
        if attention:
            (state / 'attention').write_text(''.join(item + '\n' for item in attention))
        if completed is not None:
            (state / 'sync-completed').write_text(f'{completed}\n')
        if failed is not None:
            (state / 'sync-failed').write_text(f'{failed}\nfetching origin failed\n')
        return state

    def dotfiles_samples(self):
        return [line for line in self.textfile_lines('dotfiles.prom') if not line.startswith('#')]

    def test_collect_reports_how_the_unattended_work_last_ended(self):
        self.dotfiles_state(agents=('com.dotfiles.sync', 'com.example.refused', 'com.example.unloaded'),
                            attention=('agents.claude.bash: missing; run `dotfiles apply --sudo`', 'a second item'),
                            completed=1767225600, failed=1767240000)
        self.loaded('com.dotfiles.sync', running=True)
        self.loaded('com.example.refused')
        # A job refused at its start, as one whose program macOS will not run is.
        (self.launchd / 'com.example.refused.status').write_text('77\n')
        # Loaded, and no agent of apply's: a label only its owner bounds.
        self.loaded('com.other.vendor')
        (self.launchd / 'com.other.vendor.status').write_text('1\n')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.dotfiles_samples(), [
            'dotfiles_sync_last_completed_timestamp_seconds 1767225600',
            'dotfiles_sync_last_failed_timestamp_seconds 1767240000',
            'dotfiles_attention_items 2',
            'dotfiles_launch_agent_last_exit_status{label="com.dotfiles.sync"} 0',
            'dotfiles_launch_agent_last_exit_status{label="com.example.refused"} 77',
        ])
        lines = self.textfile_lines('dotfiles.prom')
        for name in ('dotfiles_sync_last_completed_timestamp_seconds', 'dotfiles_sync_last_failed_timestamp_seconds',
                     'dotfiles_attention_items', 'dotfiles_launch_agent_last_exit_status'):
            self.assertEqual(sum(line.startswith(f'# TYPE {name} gauge') for line in lines), 1, name)
            self.assertEqual(sum(line.startswith(f'# HELP {name} ') for line in lines), 1, name)

    def test_a_machine_before_its_first_apply_and_sync_reports_zeros(self):
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.dotfiles_samples(), ['dotfiles_sync_last_completed_timestamp_seconds 0',
                                                   'dotfiles_sync_last_failed_timestamp_seconds 0',
                                                   'dotfiles_attention_items 0'])

    def test_an_apply_state_that_cannot_be_read_fails_collect_and_keeps_the_rest(self):
        state = self.dotfiles_state(agents=('com.dotfiles.sync',), completed=1767225600)
        (state / 'applied.json').write_text('{"agents": ')
        self.loaded('com.dotfiles.sync')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn(f'reading the installed LaunchAgents from {state}/applied.json failed', p.stderr)
        self.assertEqual(self.dotfiles_samples(), ['dotfiles_sync_last_completed_timestamp_seconds 1767225600',
                                                   'dotfiles_sync_last_failed_timestamp_seconds 0',
                                                   'dotfiles_attention_items 0'])
        self.assertTrue((self.textfile / 'thermal.prom').exists(), 'the other collectors still wrote')

    def test_a_label_that_could_not_be_a_label_value_is_left_out(self):
        self.dotfiles_state(agents=('com.example.fine', 'com.example."quoted"\nlabel'))
        self.loaded('com.example.fine')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.dotfiles_samples()[3:], ['dotfiles_launch_agent_last_exit_status{label="com.example.fine"} 0'])

    def test_a_smartctl_read_that_ignores_term_is_killed(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 500277792768, apple, status), ('disk4', 1, apple, status))
        (self.fake / 'deaf-disk4').touch()
        self.env.update(HOST_METRICS_SMARTCTL_TIMEOUT='1', HOST_METRICS_SMARTCTL_KILL_AFTER='1')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        reader = int((self.fake / 'deaf-disk4.pid').read_text())
        with self.assertRaises(ProcessLookupError, msg='the read was left running'):
            os.kill(reader, 0)
        lines = self.textfile_lines('smart.prom')
        self.assertEqual(self.samples(lines, 'disk4'), ['smartctl_device_smartctl_exit_status{device="disk4"} 2'])
        self.assertIn('smartctl_device_percentage_used{device="disk0"} 7', lines, 'the other disk is still read')
        self.assertIn('smartctl did not finish reading disk4 within 1s', p.stderr)
        self.assertFalse((self.state / 'smartctl.disk4.pid').exists(), 'KILL ended it: nothing is left to track')

    def test_a_disk_whose_earlier_read_could_not_be_ended_gets_no_second_one(self):
        """A read stuck in the kernel outlives KILL. collect records it, and
        starts no other for that disk while it lives."""
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 500277792768, apple, status), ('disk4', 1, apple, status))
        (self.fake / 'hang-disk4').touch()
        stuck = subprocess.Popen([str(self.bin / 'smartctl'), '/dev/disk4'], env=self.env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(stuck.wait)
        self.addCleanup(stuck.kill)
        self.state.mkdir(parents=True, exist_ok=True)
        record = self.state / 'smartctl.disk4.pid'
        record.write_text(f'{stuck.pid}\n')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'an earlier smartctl (pid {stuck.pid}) is still reading disk4 and cannot be ended', p.stderr)
        # The stuck read is a call of its own, with the device alone.
        calls = (self.fake / 'smartctl-calls').read_text()
        self.assertIn('--log=error /dev/disk0', calls)
        self.assertNotIn('--log=error /dev/disk4', calls)
        self.assertEqual(self.samples(self.textfile_lines('smart.prom'), 'disk4'),
                         ['smartctl_device_smartctl_exit_status{device="disk4"} 2'])
        # The read returns at last: the next reading of the disk is a normal one.
        stuck.kill()
        stuck.wait()
        (self.fake / 'hang-disk4').unlink()
        (self.textfile / 'smart.prom').unlink()
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(record.exists())
        self.assertIn('smartctl_device_percentage_used{device="disk4"} 7', self.textfile_lines('smart.prom'))

    def test_smart_waits_for_its_interval(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 1, apple, status))
        calls = lambda: (self.fake / 'smartctl-calls').read_text().splitlines()
        self.assertEqual(self.run_metrics('collect').returncode, 0)
        self.assertEqual(len(calls()), 1)
        self.assertEqual(self.run_metrics('collect').returncode, 0)
        self.assertEqual(len(calls()), 1, 'not again within the interval')
        earlier = time.time() - 290  # within the margin for a late run
        os.utime(self.textfile / 'smart.prom', (earlier, earlier))
        self.assertEqual(self.run_metrics('collect').returncode, 0)
        self.assertEqual(len(calls()), 2)

    def publish(self, name, port):
        (self.state / 'targets').mkdir(parents=True, exist_ok=True)
        (self.state / f'targets/{name}.json').write_text(f'[{{"targets": ["127.0.0.1:{port}"]}}]\n')

    def check(self):
        p = self.run_metrics('check')
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_check_wants_the_target_directory_and_exporters_where_their_settings_say(self):
        targets = self.state / 'targets'
        self.assertEqual(self.check(), {'state': 'drift', 'detail': f'no target directory {targets}'})
        p = self.run_metrics('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        ok = {'state': 'ok', 'detail': 'the target directory exists and each exporter listens where its setting says'}
        self.assertEqual(self.check(), ok, 'nothing running yet: launchd starts each exporter on its setting')
        self.publish('node-exporter', 9100)
        self.publish('macmon', 9101)
        self.assertEqual(self.check(), ok)
        self.env['HOST_METRICS_MACMON_PORT'] = '9301'
        self.assertEqual(self.check(), {'state': 'drift', 'detail': 'macmon listens on 127.0.0.1:9101, its setting says 127.0.0.1:9301'})

    def test_converge_restarts_a_moved_exporter_and_forgets_one_not_running(self):
        self.publish('node-exporter', 9100)
        self.publish('macmon', 9101)
        self.env.update(HOST_METRICS_NODE_EXPORTER_PORT='9200', HOST_METRICS_MACMON_PORT='9201')
        # launchd restarts the job, whose entry point publishes the new address.
        self.loaded('com.ashtonian.node-exporter', running=True)
        self.cli('launchctl', LAUNCHCTL_STUB.replace(
            'kickstart) [ -f "$dir/${3##*/}" ] || exit 113 ;;',
            'kickstart) [ -f "$dir/${3##*/}" ] || exit 113; '
            f'printf \'[{{"targets": ["127.0.0.1:9200"]}}]\\n\' > {self.state}/targets/node-exporter.json ;;'))
        p = self.run_metrics('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'kickstart -k gui/{os.getuid()}/com.ashtonian.node-exporter', self.launchctl_calls())
        self.assertFalse((self.state / 'targets/macmon.json').exists(), 'macmon is not loaded, so not running')
        self.assertEqual(self.check()['state'], 'ok', self.check())

    def test_status_shows_the_jobs_targets_and_textfile_ages(self):
        self.loaded('com.ashtonian.node-exporter', running=True)
        self.publish('node-exporter', 9100)
        self.textfile.mkdir(parents=True)
        (self.textfile / 'thermal.prom').write_text('macos_thermal_pressure_level 0\n')
        self.cli('curl', 'printf "# HELP x\\nx 1\\ny 2\\n"')
        p = self.run_metrics('status')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r'com\.ashtonian\.node-exporter +running')
        self.assertRegex(p.stdout, r'com\.ashtonian\.macmon +not loaded')
        self.assertRegex(p.stdout, r'node-exporter +127\.0\.0\.1:9100, 2 samples')
        self.assertRegex(p.stdout, r'macmon +no target published')
        self.assertRegex(p.stdout, r'thermal\.prom +\d+s old')
        self.assertRegex(p.stdout, r'smart\.prom +absent')

    def test_the_collector_scrapes_where_the_entry_points_publish(self):
        fragment = self.FRAGMENT.read_text()
        for name in ('node-exporter', 'macmon'):
            self.assertIn(f'"${{env:HOME}}/.local/state/host-metrics/targets/{name}.json"', fragment)
        self.assertRegex(fragment, r'(?m)^      exporters: \[otlp_http/host\]$')
        self.assertRegex(OtelAgent.CONFIG.read_text(), r'(?m)^  otlp_http/host:$', 'config.yaml defines its exporter')

    def test_unknown_command_is_a_usage_error(self):
        self.assertEqual(self.run_metrics('bogus').returncode, 64)


class AgentMcp(Fixture):
    SCRIPT = FEATURES / 'agents.agent-mcp/home/.local/bin/agent-mcp'

    MISE_CONFIG = FEATURES / 'agents.agent-mcp/home/.config/mise/conf.d/agent-mcp.toml'

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.mcp = self.path / 'mcp'
        self.config = self.path / 'agent-mcp'
        self.env.update(HOME=str(self.home), AGENT_MCP_HOME=str(self.mcp), AGENT_MCP_CONFIG=str(self.config))

    def run_mcp(self, *args):
        return subprocess.run(['/bin/sh', str(self.SCRIPT), *args], cwd=self.path, env=self.env,
                              capture_output=True, text=True, timeout=20, check=False)

    def fake(self, path, name='server'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'#!/bin/sh\necho "{name} $*"\n')
        path.chmod(0o755)

    def test_unknown_server_or_harness_is_a_usage_error(self):
        self.assertEqual(self.run_mcp('bogus').returncode, 64)
        p = self.run_mcp('serena', 'gemini')
        self.assertEqual(p.returncode, 64)
        self.assertIn("unknown harness 'gemini'", p.stderr)

    def test_missing_install_names_the_server(self):
        p = self.run_mcp('pprof')
        self.assertEqual(p.returncode, 69)
        self.assertIn('pprof:', p.stderr)
        self.assertIn('not installed', p.stderr)

    def test_serena_uses_the_claude_context_file_for_claude(self):
        self.fake(self.bin / 'serena', 'serena')
        (self.config).mkdir()
        (self.config / 'serena-claude-code.yml').write_text('')
        p = self.run_mcp('serena', 'claude')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'--context {self.config}/serena-claude-code.yml', p.stdout)
        for flag in ('--project-from-cwd', '--add-mode no-memories', '--enable-web-dashboard false',
                     '--open-web-dashboard false'):
            self.assertIn(flag, p.stdout)

    def test_serena_uses_upstream_context_for_codex(self):
        self.fake(self.bin / 'serena', 'serena')
        p = self.run_mcp('serena', 'codex')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('--context codex ', p.stdout)

    def test_serena_for_claude_without_context_file_is_a_config_error(self):
        self.fake(self.bin / 'serena', 'serena')
        p = self.run_mcp('serena')
        self.assertEqual(p.returncode, 78)
        self.assertIn('enable the agents.agent-mcp feature', p.stderr)

    def pin_codebase_memory(self):
        """A mise that resolves the pinned codebase-memory to a fake server, as
        it does once sync has installed the pin; Homebrew's prefix is the
        fixture's, so the real mise stays out."""
        server = self.path / 'mise-installs/codebase-memory-mcp'
        self.env['HOMEBREW_PREFIX'] = str(self.path)
        self.cli('mise', f'test "$*" = "-C $HOME which codebase-memory-mcp" && echo {server}')
        return server

    def test_codebase_memory_restricts_codex_to_the_analysis_profile(self):
        self.fake(self.pin_codebase_memory(), 'cbm')
        self.assertEqual(self.run_mcp('codebase-memory', 'codex').stdout.strip(), 'cbm --tool-profile=analysis')
        self.assertEqual(self.run_mcp('codebase-memory', 'claude').stdout.strip(), 'cbm')

    def test_codebase_memory_without_its_pin_installed_says_how_to_install_it(self):
        self.env['HOMEBREW_PREFIX'] = str(self.path)
        self.cli('mise', 'echo "mise ERROR codebase-memory-mcp is not a mise bin" >&2; exit 1')
        p = self.run_mcp('codebase-memory', 'claude')
        self.assertEqual((p.returncode, p.stdout), (69, ''))
        self.assertIn('codebase-memory: install the pinned server with mise -C ~ install', p.stderr)

    def test_codebase_memory_is_pinned_for_every_platform_with_only_the_server_on_path(self):
        pin = tomllib.loads(self.MISE_CONFIG.read_text())['tools']['github:DeusData/codebase-memory-mcp']
        # Its archive also holds upstream's install.sh, which registers itself in every client.
        self.assertEqual(pin['filter_bins'], 'codebase-memory-mcp')
        self.assertIn('attestations_since', pin, 'a missing attestation must fail the install')
        # Each release has several archives per platform, so each platform the feature supports names one.
        manifest = tomllib.loads((FEATURES / 'agents.agent-mcp/feature.toml').read_text())
        mise_os = {'darwin': 'macos', 'linux': 'linux'}
        expected = {f'{mise_os[os_]}-{arch}' for os_ in manifest['platforms'] for arch in ('arm64', 'x64')}
        self.assertEqual({p for p, options in pin['platforms'].items() if options.get('asset_pattern')}, expected)

    def test_codebase_memory_restores_its_settings_at_every_start(self):
        self.home.mkdir()
        server = self.pin_codebase_memory()
        server.parent.mkdir(parents=True)
        server.write_text('#!/bin/sh\necho "$*" >> "$HOME/calls"\n[ "$1" != config ] || { echo noise; exit 1; }\n')
        server.chmod(0o755)
        p = self.run_mcp('codebase-memory', 'claude')
        self.assertEqual((p.returncode, p.stdout), (0, ''), 'a setting that fails must not stop the server or reach its stdout')
        self.assertIn('could not set auto_index=true: noise', p.stderr, 'the warning carries the cause')
        self.assertEqual((self.home / 'calls').read_text().splitlines(),
                         ['config set auto_index true', 'config set ui_enabled false', ''])

    def test_grafana_enables_fewer_tool_categories_for_codex(self):
        self.fake(self.mcp / 'grafana.sh', 'grafana')
        claude = self.run_mcp('grafana').stdout
        codex = self.run_mcp('grafana', 'codex').stdout
        self.assertIn('pyroscope', claude)
        self.assertNotIn('pyroscope', codex)
        self.assertIn('-enabled-tools search,datasource,prometheus,loki,dashboard', codex)

    def test_github_uses_the_active_account_and_only_offers_reads(self):
        self.env["HOMEBREW_PREFIX"] = str(self.path)
        self.cli("gh", 'test "$*" = "auth token --hostname github.com" && echo fixture-token')
        self.cli("mise", 'test "$*" = "-C $HOME which github-mcp-server" && command -v github-mcp-server')
        self.cli("github-mcp-server", 'test "$GITHUB_PERSONAL_ACCESS_TOKEN" = fixture-token && echo "$@"')
        result = self.run_mcp("github")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "stdio --gh-host https://github.com --read-only --toolsets default,actions")
        self.cli("gh", "exit 1")
        result = self.run_mcp("github")
        self.assertEqual(result.returncode, 77)
        self.assertEqual(result.stdout, "")

    def test_kubernetes_stays_read_only(self):
        self.fake(self.mcp / 'bin/kubernetes-mcp-server', 'k8s')
        out = self.run_mcp('kubernetes').stdout
        for flag in ('--read-only', '--disable-destructive', '--disable-multi-cluster'):
            self.assertIn(flag, out)


DRIVE_ACCESS = ROOT / 'features/macos.drive-access/bin/dotfiles-drive-access'


def build_drive_exec(target, repo=ROOT):
    """Install drive-exec from repo's sources into target with
    dotfiles-drive-access, and return target."""
    p = subprocess.run(['/bin/bash', str(DRIVE_ACCESS), 'install'],
                       env=dict(os.environ, DOTFILES_DIR=str(repo), DRIVE_EXEC_DIR=str(target)),
                       capture_output=True, text=True, timeout=300, check=False)
    if p.returncode != 0:
        raise AssertionError('dotfiles-drive-access install failed: ' + p.stdout + p.stderr)
    return target


# launchctl for the grant job: bootstrap runs it at once, as RunAtLoad does,
# from / as launchd does, and keeps its exit status for print. drive-exec
# probes only as launchd's own child, which no stand-in can be, so the job runs
# $DOTFILES_TEST_PROBE with the program's arguments instead (the Go tests
# cover the probe itself). DOTFILES_TEST_GRANT_HANG set: the job never
# finishes, like one waiting on a prompt nobody answers.
# DOTFILES_TEST_GRANT_CRASH set: it ends with a reason and no exit code, as
# launchd prints a crash. bootout keeps the plist as <label>.booted-out.
GRANT_LAUNCHCTL_STUB = r"""dir=${DOTFILES_TEST_LAUNCHD:?}
printf '%s\n' "$*" >> "$dir/.audit"
case $1 in
bootstrap)
    plist=$3
    label=$(plutil -extract Label raw -o - "$plist")
    [ ! -f "$dir/$label" ] || { echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; }
    cp "$plist" "$dir/$label"
    [ -z "${DOTFILES_TEST_GRANT_HANG:-}" ] || exit 0
    if [ -n "${DOTFILES_TEST_GRANT_CRASH:-}" ]; then : > "$dir/$label.crashed"; exit 0; fi
    log=$(plutil -extract StandardOutPath raw -o - "$plist")
    set --
    i=1
    while arg=$(plutil -extract "ProgramArguments.$i" raw -o - "$plist" 2>/dev/null); do
        set -- "$@" "$arg"
        i=$((i + 1))
    done
    (cd / && "${DOTFILES_TEST_PROBE:?}" "$@") > "$log" 2>&1
    echo $? > "$dir/$label.exit" ;;
print)
    job=$dir/${2##*/}
    [ -f "$job" ] || { echo "Could not find service" >&2; exit 113; }
    if [ -f "$job.exit" ]; then
        printf '%s = {\n\tstate = not running\n\tlast exit code = %s\n}\n' "$2" "$(cat "$job.exit")"
    elif [ -f "$job.crashed" ]; then
        printf '%s = {\n\tstate = not running\n\tlast exit reason = OS_REASON_SIGNAL | Killed: 9\n}\n' "$2"
    else
        printf '%s = {\n\tstate = running\n\tlast exit code = (never exited)\n}\n' "$2"
    fi ;;
bootout)
    job=$dir/${2##*/}
    [ -f "$job" ] || { echo "Boot-out failed: 3: No such process" >&2; exit 3; }
    mv "$job" "$job.booted-out"
    rm -f "$job.exit" "$job.crashed" ;;
esac"""


@unittest.skipUnless(sys.platform == 'darwin', 'drive-exec is macOS only')
class DriveAccess(Fixture):
    """dotfiles-drive-access: builds drive-exec from its own sources only, says
    whether its jobs start, and records the grant once drive-exec, run as the
    grant job, has read each drive."""

    LABEL = 'com.ashtonian.drive-access-grant'

    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix='drive-exec-')
        cls.built = build_drive_exec(Path(cls.build.name) / 'drive-exec')

    @classmethod
    def tearDownClass(cls):
        cls.build.cleanup()

    def setUp(self):
        super().setUp()
        self.dir = self.path / 'libexec/drive-exec'
        shutil.copytree(self.built, self.dir)
        self.exe = self.dir / 'drive-exec'
        (self.path / 'drive').mkdir()
        # A real path, as macOS gives a mount point (/var is a link).
        self.drive = (self.path / 'drive').resolve()
        self.env.update(DOTFILES_DIR=str(ROOT), DRIVE_EXEC_DIR=str(self.dir), DRIVE_EXEC_DRIVES=str(self.drive))
        self.cli('launchctl', GRANT_LAUNCHCTL_STUB)
        # The grant job's stand-in: it answers as $PROBE_EXIT says (0, Allow).
        self.cli('probe', 'echo "probe $*"; exit "${PROBE_EXIT:-0}"')
        self.env['DOTFILES_TEST_PROBE'] = str(self.bin / 'probe')

    def access(self, *args, cwd=None):
        return subprocess.run(['/bin/bash', str(DRIVE_ACCESS), *args], env=self.env, cwd=cwd,
                              capture_output=True, text=True, timeout=120, check=False)

    def check(self):
        p = self.access('check', '--json')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def build_sha(self):
        return hashlib.sha256(self.exe.read_bytes()).hexdigest()

    def grant_job_args(self):
        job = self.launchd / f'{self.LABEL}.booted-out'
        self.assertTrue(job.exists(), 'the grant job is gone once it has answered')
        return json.loads(subprocess.run(['plutil', '-extract', 'ProgramArguments', 'json', '-o', '-', str(job)],
                                         capture_output=True, text=True, check=True, timeout=30).stdout)

    def starts(self):
        """Whether drive-exec starts a command now, with this test's drives."""
        marker = self.path / 'ran'
        marker.unlink(missing_ok=True)
        run = subprocess.run([str(self.exe), '/usr/bin/touch', str(marker)], env=self.env,
                             capture_output=True, text=True, timeout=30, check=False)
        self.assertIn(run.returncode, (0, 77), run.stderr)
        return marker.exists()

    def test_install_builds_from_its_own_sources_and_again_only_when_they_change(self):
        repo = self.path / 'repo'
        for path in ('go.mod', 'go.sum', 'cmd/drive-exec', 'internal/driveexec'):
            source = ROOT / path
            if source.is_dir():
                shutil.copytree(source, repo / path)
            else:
                repo.mkdir(exist_ok=True)
                shutil.copy2(source, repo / path)
        fresh = self.path / 'fresh'
        self.env.update(DOTFILES_DIR=str(repo), DRIVE_EXEC_DIR=str(fresh))
        exe = fresh / 'drive-exec'

        p = self.access('install')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, f'built      {exe}\n')
        signature = subprocess.run(['codesign', '-dv', str(exe)], capture_output=True, text=True, timeout=30,
                                   check=False)
        self.assertIn('Identifier=com.ashtonian.drive-exec', signature.stderr, 'its own name, not the linker\'s a.out')
        (fresh / 'granted').write_text(hashlib.sha256(exe.read_bytes()).hexdigest() + '\nremovable\n')
        self.assertEqual(self.check()['state'], 'ok', 'granted')
        built = exe.stat().st_mtime_ns

        with open(repo / 'internal/driveexec/driveexec_test.go', 'a') as test:
            test.write('\n// A test changes nothing macOS sees.\n')
        p = self.access('install')
        self.assertEqual((p.returncode, p.stdout), (0, ''), 'a current build is kept, and with it its grant')
        self.assertEqual(exe.stat().st_mtime_ns, built)
        self.assertEqual(self.check()['state'], 'ok')

        source = repo / 'internal/driveexec/driveexec.go'
        source.write_text(source.read_text().replace('so its jobs start"', 'so its jobs start."'))
        self.assertIn('built from other sources', self.check()['detail'])
        killed = fresh / '.drive-exec.Kd9xQ2'
        killed.write_bytes(b'what a build stopped by KILL left')
        p = self.access('install')
        self.assertEqual(p.stdout, f'built      {exe}\n', p.stderr)
        self.assertEqual(self.check()['state'], 'drift', 'a new build is a new program to macOS: not granted')
        self.assertFalse(killed.exists(), 'the next build removes what a killed one left')

    def test_check_says_whether_its_jobs_start(self):
        self.assertEqual(self.check()['state'], 'drift', 'a drive is mounted, and this build has no grant')
        self.assertIn(f'holds no grant for {self.drive} (removable), so its jobs do not start', self.check()['detail'])
        self.assertIn('run `dotfiles-drive-access grant`', self.check()['detail'])
        human = self.access('check')
        self.assertEqual(human.returncode, 1)
        self.assertTrue(human.stdout.startswith('drift      '), human.stdout)

        self.env['DRIVE_EXEC_DRIVES'] = ''
        self.assertEqual(self.check()['state'], 'ok', 'with no drive mounted its jobs start')

        self.env['DRIVE_EXEC_DIR'] = str(self.path / 'nothing-here')
        self.assertEqual(self.check()['state'], 'missing')

    def test_grant_starts_drive_exec_as_the_grant_job_and_reports_its_answer(self):
        p = self.access('grant', '--timeout', '30')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('allow "drive-exec" to access files on each volume macOS asks about', p.stdout)
        self.assertIn(f'probe --probe {self.drive}', p.stdout, "the job's output")
        self.assertIn(f'granted    {self.exe}', p.stdout)
        self.assertEqual(self.grant_job_args(), [str(self.exe), '--probe', str(self.drive)])

    def test_grant_reads_every_mounted_drive_by_default(self):
        (self.path / 'other drive').mkdir()
        other = (self.path / 'other drive').resolve()
        self.env['DRIVE_EXEC_DRIVES'] = f'{self.drive}:{other}'
        p = self.access('grant', '--timeout', '30')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.grant_job_args(), [str(self.exe), '--probe', str(self.drive), str(other)])

    def test_grant_resolves_a_relative_directory_for_the_job_launchd_starts_in_root(self):
        (self.drive / 'src').mkdir()
        link = self.path / 'link-to-drive'
        link.symlink_to(self.drive)
        p = self.access('grant', '--timeout', '30', 'src', cwd=link)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.grant_job_args(), [str(self.exe), '--probe', str(self.drive.resolve() / 'src')],
                         'the physical path')

    def test_grant_reports_a_refusal(self):
        self.env['PROBE_EXIT'] = '77'
        p = self.access('grant', '--timeout', '30')
        self.assertEqual(p.returncode, 77, p.stdout + p.stderr)
        self.assertIn('drive-exec was refused. Turn it on under System Settings', p.stderr)

    def test_grant_gives_up_when_nobody_answers_and_says_the_prompt_may_still_wait(self):
        self.env['DOTFILES_TEST_GRANT_HANG'] = '1'
        p = self.access('grant', '--timeout', '2')
        self.assertEqual(p.returncode, 75, p.stdout + p.stderr)
        self.assertIn('If a prompt is still on the screen, answer it', p.stderr)
        self.assertIn(f'bootout gui/{os.getuid()}/{self.LABEL}', self.launchctl_calls()[-1], 'the job goes')

    def test_grant_reports_a_job_that_ended_without_an_exit_code_at_once(self):
        self.env['DOTFILES_TEST_GRANT_CRASH'] = '1'
        started = time.monotonic()
        p = self.access('grant', '--timeout', '60')
        self.assertEqual(p.returncode, 70, p.stdout + p.stderr)
        self.assertIn('ended abnormally', p.stderr)
        self.assertLess(time.monotonic() - started, 30, 'not after the whole timeout')

    def test_grant_needs_a_mounted_drive_and_a_current_build(self):
        self.env['DRIVE_EXEC_DRIVES'] = ''
        p = self.access('grant')
        self.assertEqual(p.returncode, 69, p.stdout + p.stderr)
        self.assertIn('no drive that can show the grant is mounted', p.stderr)

        self.env['DRIVE_EXEC_DRIVES'] = str(self.drive)
        (self.dir / 'source.sha256').write_text('0' * 64 + '\n')
        p = self.access('grant')
        self.assertEqual(p.returncode, 69, p.stdout + p.stderr)
        self.assertIn('run `dotfiles apply` first, then grant the new build', p.stderr)
        self.assertNotIn('bootstrap', '\n'.join(self.launchctl_calls()))

    def test_a_probe_outside_the_grant_job_records_nothing(self):
        # As from a terminal, which macOS would judge instead of drive-exec,
        # also with the grant job's name set in the environment.
        for env in (self.env, dict(self.env, XPC_SERVICE_NAME=self.LABEL)):
            p = subprocess.run([str(self.exe), '--probe', str(self.drive)], env=env,
                               capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(p.returncode, 64, p.stderr)
            self.assertIn(f'runs only as the main program of the launchd job {self.LABEL}', p.stderr)
            self.assertFalse((self.dir / 'granted').exists())

    def test_drive_exec_starts_nothing_without_the_grant_while_a_drive_is_mounted(self):
        self.assertFalse(self.starts())
        self.env['DRIVE_EXEC_DRIVES'] = ''
        self.assertTrue(self.starts())

    def test_the_teardown_removes_drive_exec_and_its_grant(self):
        (self.dir / 'granted').write_text(self.build_sha() + '\nremovable\n')
        p = subprocess.run([str(ROOT / 'features/macos.drive-access/hooks/uninstall')], env=self.env,
                           capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(self.dir.exists())

    def test_the_source_hash_is_the_same_in_every_locale(self):
        """The hash decides whether drive-exec is rebuilt, and a rebuild costs
        the machine its grants: it is the SHA-256 of `shasum -a 256` over the
        sources in byte order, whatever locale the caller runs in."""
        repo = self.path / 'repo'
        # Names a UTF-8 locale that folds case or skips punctuation orders
        # differently from their bytes.
        sources = ('cmd/drive-exec/B.go', 'cmd/drive-exec/a.go', 'cmd/drive-exec/a_test.go',
                   'internal/driveexec/Z.go', 'internal/driveexec/a_b.go', 'internal/driveexec/ab.go')
        for name in sources:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(f'package {name}\n')
        listing = ''.join(f'{hashlib.sha256((repo / name).read_bytes()).hexdigest()}  {name}\n'
                          for name in sorted(sources) if not name.endswith('_test.go'))
        build = self.path / 'build'
        build.mkdir()
        (build / 'source.sha256').write_text(hashlib.sha256(listing.encode()).hexdigest() + '\n')
        exe = build / 'drive-exec'
        exe.write_text('#!/bin/sh\necho \'{"state": "ok", "detail": "the stand-in build"}\'\n')
        exe.chmod(0o755)
        self.env.update(DOTFILES_DIR=str(repo), DRIVE_EXEC_DIR=str(build))
        for locale in ('C', 'en_US.UTF-8', 'da_DK.UTF-8'):
            with self.subTest(locale=locale):
                self.env.update(LC_ALL=locale, LANG=locale)
                self.assertEqual(self.check(), {'state': 'ok', 'detail': 'the stand-in build'})


# A locale variable a function declares local. Before a command
# (`LC_ALL=C sort`) it is that command's environment, and assigned or exported
# without a declaration it is the script's own: bash undoes neither.
LOCAL_LOCALE = re.compile(r'(?:^|[;&|({]|\b(?:then|do|else)\b)\s*(?:local|declare|typeset)\b'
                          r'[^#;|&]*\b(?:LC_[A-Z]+|LANG|LANGUAGE)\b')


def local_locale_variables(script):
    """The lines of a bash script's functions that declare a locale variable
    local, as (line number, line). A function opens with `name() {` and closes
    with `}`, both at the margin, as this repository writes them."""
    found, inside = [], False
    for number, line in enumerate(script.splitlines(), 1):
        if re.match(r'(?:function\s+)?[A-Za-z_][\w-]*\s*\(\)\s*\{', line) or re.match(r'function\s+[\w-]+\s*\{', line):
            inside = True
        elif line.startswith('}'):
            inside = False
        elif inside and LOCAL_LOCALE.search(line.split(' #')[0]):
            found.append((number, line.strip()))
    return found


class ShellLocale(unittest.TestCase):
    """bash restores a function's local variables as it returns, and a locale
    variable through the system's locale library. In the forked shell of a
    command substitution that can crash it, so no function declares one local:
    a command that needs a locale gets it in its own environment."""

    def bash_scripts(self):
        tracked = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z'], capture_output=True, text=True,
                                 check=True, timeout=30).stdout.split('\0')
        scripts = []
        for name in filter(None, tracked):
            path = ROOT / name
            if not path.is_file() or path.is_symlink():
                continue
            with open(path, 'rb') as file:
                first = file.readline(200)
            shebang = first.decode('utf-8', 'replace') if first.startswith(b'#!') else ''
            if re.search(r'\bbash\b', shebang) or (not shebang and path.suffix in ('.sh', '.bash')):
                scripts.append(path)
        return scripts

    def test_the_check_tells_a_local_variable_from_a_command_environment(self):
        function = 'hash() {\n    %s\n}\n'
        for line in ('local LC_ALL=C files=() file', 'local files=() LC_ALL=C', 'declare -x LANGUAGE=en',
                     'typeset LC_COLLATE', 'if true; then local LANG=C; fi'):
            with self.subTest(local=line):
                self.assertEqual(local_locale_variables(function % line), [(2, line)])
        for line in ('LC_ALL=C sort -n "$listing"', 'done | LC_ALL=C sort', 'value=$(LC_ALL=C tr a-z A-Z <<< "$1")',
                     'local language=C', 'export LANG="${LANG:-en_US.UTF-8}"', 'LC_ALL=C',
                     'echo "local LC_ALL"  # local LC_ALL=C'):
            with self.subTest(kept=line):
                self.assertEqual(local_locale_variables(function % line), [])
        self.assertEqual(local_locale_variables('declare LC_ALL=C\nhash() {\n    sort\n}\n'), [],
                         'outside a function nothing restores it')

    def test_no_function_of_a_bash_script_declares_a_locale_variable_local(self):
        scripts = self.bash_scripts()
        self.assertGreater(len(scripts), 20, 'the repository\'s bash scripts')
        self.assertIn(DRIVE_ACCESS, scripts)
        found = [f'{script.relative_to(ROOT)}:{number}: {line}' for script in scripts
                 for number, line in local_locale_variables(script.read_text(errors='replace'))]
        self.assertEqual(found, [])


@unittest.skipUnless(sys.platform == 'darwin', 'go-cache-trim uses BSD stat and find')
class GoCacheTrim(Fixture):
    """bin/go-cache-trim against fake caches whose entries carry the mtime of
    their last use; a fake go reports the first cache as GOCACHE."""

    README = ('This directory holds cached build artifacts from the Go build system.\n'
              'Run "go clean -cache" if the directory is getting too large.\n')
    KIB = 64

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.cache = self.make_cache('cache')
        self.cli('go', 'echo "$FAKE_GOCACHE"')
        self.env.update(HOME=str(self.home), FAKE_GOCACHE=str(self.cache), GO_CACHE_TRIM_HOURS='24')
        for name in ('GO_EXTRA_BUILD_CACHES', 'GO_CACHE_TRIM_MAX_GIB'):
            self.env.pop(name, None)

    def make_cache(self, name):
        cache = self.path / name
        (cache / 'fuzz').mkdir(parents=True)
        (cache / 'README').write_text(self.README)
        return cache

    def entry(self, cache, name, hours_since_use):
        """Writes an entry in hex directory 'ab' and returns its allocated bytes."""
        path = cache / 'ab' / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'\1' * self.KIB * 1024)
        used = time.time() - hours_since_use * 3600
        os.utime(path, (used, used))
        return path.stat().st_blocks * 512

    def cap(self, allocated_bytes):
        self.env['GO_CACHE_TRIM_MAX_GIB'] = f'{allocated_bytes / 2**30:.12f}'

    def entries(self, cache):
        return sorted(p.name for p in (cache / 'ab').iterdir())

    def run_trim(self, *args):
        return subprocess.run(['/bin/bash', str(ROOT / 'bin/go-cache-trim'), *args],
                              cwd=self.path, env=self.env, capture_output=True, text=True, timeout=20, check=False)

    def test_drops_unused_entries_then_least_recently_used_down_to_the_cap(self):
        size = self.entry(self.cache, 'unused', 30)
        for name, hours in (('lru-oldest', 10), ('lru-next', 5), ('recent', 1), ('new', 0)):
            self.entry(self.cache, name, hours)
        (self.cache / 'fuzz' / 'corpus').write_text('x')
        self.cap(2 * size + 4096)
        p = self.run_trim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(self.cache), ['new', 'recent'])
        self.assertTrue((self.cache / 'fuzz' / 'corpus').exists())
        self.assertTrue((self.cache / 'README').exists())
        self.assertIn('deleted 3 entries', p.stdout)
        self.assertIn('listed 1 unused for 24 h and 2 least recently used', p.stdout)

    def test_a_cache_reached_through_a_link_is_trimmed_where_it_is(self):
        """disk-hygiene moves a cache to another volume and leaves a link."""
        moved = self.make_cache('volume/go-build')
        size = self.entry(moved, 'unused', 30)
        for name, hours in (('lru', 5), ('recent', 1)):
            self.entry(moved, name, hours)
        link = self.home / 'go-build'
        link.symlink_to(moved)
        # The same directory under both names, and once more with a slash.
        self.env.update(FAKE_GOCACHE=str(link), GO_EXTRA_BUILD_CACHES=f'{moved}:{link}/')
        self.cap(size + 4096)
        p = self.run_trim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(moved), ['recent'])
        self.assertTrue(link.is_symlink(), 'the link stays')
        self.assertEqual(p.stdout.count('\n'), 1, 'one directory, trimmed once: ' + p.stdout)
        self.assertIn('deleted 2 entries', p.stdout)
        self.assertIn(f'from {link}: listed 1 unused for 24 h and 1 least recently used', p.stdout)

    def test_keeps_entries_used_in_the_last_two_hours_over_the_cap(self):
        size = self.entry(self.cache, 'older', 3)
        self.entry(self.cache, 'recent', 1)
        self.cap(size // 2)
        p = self.run_trim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(self.cache), ['recent'])
        self.assertIn('still over the cap, with entries used in the last 2 h', p.stdout)

    def test_dry_run_deletes_nothing(self):
        size = self.entry(self.cache, 'unused', 30)
        self.entry(self.cache, 'lru', 5)
        self.cap(size + 4096)
        p = self.run_trim('--dry-run')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(self.cache), ['lru', 'unused'])
        self.assertIn('would delete 1 entries', p.stdout)

    def test_trims_extra_caches_and_refuses_a_directory_that_is_not_a_cache(self):
        extra = self.make_cache('extra')
        self.entry(extra, 'unused', 30)
        stranger = self.path / 'stranger'
        (stranger / 'ab').mkdir(parents=True)
        (stranger / 'ab' / 'keep').write_text('x')
        never_used = self.path / 'never-used'
        never_used.mkdir()
        self.env['GO_EXTRA_BUILD_CACHES'] = f'{stranger}:{extra}/:{self.cache}:{never_used}'
        p = self.run_trim()
        self.assertEqual(p.returncode, 1)
        self.assertIn(f'{stranger} is not a Go build cache', p.stderr)
        self.assertTrue((stranger / 'ab' / 'keep').exists())
        self.assertFalse((extra / 'ab' / 'unused').exists())
        self.assertIn(f'cache {never_used} empty', p.stdout)
        self.assertEqual(p.stdout.count(f'from {self.cache}:'), 1)

    def test_rejects_a_cap_that_is_not_a_positive_number_of_gib(self):
        for value in ('0', '-5', '400G', ''):
            self.env['GO_CACHE_TRIM_MAX_GIB'] = value
            with self.subTest(value=value):
                p = self.run_trim()
                if value == '':
                    self.assertEqual(p.returncode, 0, p.stderr)
                else:
                    self.assertEqual(p.returncode, 2)
                    self.assertIn('want a number of GiB above 0', p.stderr)


class DisableAerials(Fixture):
    """bin/disable-aerials against a store laid out as macOS 27 writes it before
    anyone picks a wallpaper: every entry linked to the default aerial."""

    SCRIPT = ROOT / 'bin/disable-aerials'

    def setUp(self):
        super().setUp()
        self.env['XDG_STATE_HOME'] = str(self.path / 'state')
        self.store = self.path / 'Store/Index.plist'
        self.picture = self.path / 'Still.png'
        self.picture.write_bytes(b'png')
        self.saver = self.path / 'Message.saver'
        (self.saver / 'Contents').mkdir(parents=True)
        (self.saver / 'Contents/Info.plist').write_bytes(plistlib.dumps({}))

    @staticmethod
    def linked():
        return {'Linked': {'Content': {'Choices': [{'Configuration': b'', 'Files': [], 'Provider': 'default'}],
                                       'EncodedOptionValues': '$null', 'Shuffle': '$null'}},
                'Type': 'linked'}

    def write_store(self, store):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_bytes(plistlib.dumps(store, fmt=plistlib.FMT_BINARY))

    def run_script(self, *args, saver=None):
        return subprocess.run([str(self.SCRIPT), '--store', str(self.store), '--picture', str(self.picture),
                               '--saver', str(saver or self.saver), *args],
                              env=self.env, capture_output=True, text=True, timeout=20, check=False)

    def choice(self, entry, slot):
        choice = entry[slot]['Content']['Choices'][0]
        return choice['Provider'], plistlib.loads(choice['Configuration'])

    def backups(self):
        directory = self.path / 'state/dotfiles/wallpaper'
        return sorted(directory.iterdir()) if directory.exists() else []

    def assert_still(self, entry):
        self.assertEqual(entry['Type'], 'individual')
        self.assertNotIn('Linked', entry)
        self.assertEqual(self.choice(entry, 'Desktop'),
                         ('com.apple.wallpaper.choice.image',
                          {'type': 'imageFile', 'url': {'relative': self.picture.resolve().as_uri()}}))
        self.assertEqual(self.choice(entry, 'Idle'),
                         ('com.apple.wallpaper.choice.screen-saver',
                          {'module': {'relative': self.saver.resolve().as_uri() + '/'}}))

    def test_every_linked_entry_gets_the_still_picture_and_saver(self):
        self.write_store({'AllSpacesAndDisplays': self.linked(), 'SystemDefault': self.linked(),
                          'Displays': {'37D8832A-2D66-02CA-B9F7-8F30A301B230': self.linked()}, 'Spaces': {}})
        before = self.store.read_bytes()
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        store = plistlib.loads(self.store.read_bytes())
        for entry in (store['AllSpacesAndDisplays'], store['SystemDefault'],
                      store['Displays']['37D8832A-2D66-02CA-B9F7-8F30A301B230']):
            self.assert_still(entry)
        self.assertEqual(store['Spaces'], {})
        [backup] = self.backups()
        self.assertEqual(backup.read_bytes(), before)

    def test_a_second_run_changes_nothing(self):
        self.write_store({'AllSpacesAndDisplays': self.linked(), 'SystemDefault': self.linked()})
        self.assertEqual(self.run_script().returncode, 0)
        after_first = self.store.read_bytes()
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('has no aerial', p.stdout)
        self.assertEqual(self.store.read_bytes(), after_first)
        self.assertEqual(len(self.backups()), 1)

    @staticmethod
    def slot(provider, configuration):
        return {'Content': {'Choices': [{'Configuration': plistlib.dumps(configuration, fmt=plistlib.FMT_BINARY),
                                         'Files': [], 'Provider': provider}],
                            'EncodedOptionValues': '$null', 'Shuffle': '$null'}}

    def chosen_picture(self):
        return self.slot('com.apple.wallpaper.choice.image',
                         {'type': 'imageFolder', 'url': {'relative': 'file:///Users/someone/Wallpapers/'}})

    def chosen_saver(self):
        return self.slot('com.apple.wallpaper.choice.screen-saver',
                         {'module': {'relative': 'file:///System/Library/Screen%20Savers/Hello.saver/'}})

    def test_chosen_pictures_and_savers_are_left_alone(self):
        # As a Mac whose owner picked a picture folder per display: nothing is an aerial.
        self.write_store({'AllSpacesAndDisplays': {'Type': 'individual', 'Idle': self.chosen_saver()},
                          'SystemDefault': {'Type': 'individual', 'Desktop': self.chosen_picture(),
                                            'Idle': self.chosen_saver()},
                          'Displays': {'32F6F12E': {'Type': 'individual', 'Desktop': self.chosen_picture(),
                                                    'Idle': self.chosen_saver()}},
                          'Spaces': {}})
        before = self.store.read_bytes()
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('has no aerial', p.stdout)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.backups(), [])

    def test_only_the_aerial_slot_of_an_entry_is_replaced(self):
        self.write_store({'AllSpacesAndDisplays': {'Type': 'individual', 'Desktop': self.chosen_picture(),
                                                   'Idle': self.slot('com.apple.wallpaper.choice.aerials', {})},
                          'SystemDefault': {'Type': 'linked',
                                            'Linked': self.slot('com.apple.wallpaper.choice.dynamic', {})}})
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        store = plistlib.loads(self.store.read_bytes())
        entry = store['AllSpacesAndDisplays']
        self.assertEqual(self.choice(entry, 'Desktop'),
                         ('com.apple.wallpaper.choice.image',
                          {'type': 'imageFolder', 'url': {'relative': 'file:///Users/someone/Wallpapers/'}}))
        self.assertEqual(self.choice(entry, 'Idle'),
                         ('com.apple.wallpaper.choice.screen-saver',
                          {'module': {'relative': self.saver.resolve().as_uri() + '/'}}))
        self.assertEqual(store['SystemDefault']['Type'], 'linked')
        self.assertEqual(store['SystemDefault']['Linked']['Content']['Choices'][0]['Provider'],
                         'com.apple.wallpaper.choice.dynamic')
        self.assertIn('/AllSpacesAndDisplays', p.stdout)
        self.assertNotIn('/SystemDefault', p.stdout)

    def test_dry_run_writes_nothing(self):
        self.write_store({'AllSpacesAndDisplays': self.linked()})
        before = self.store.read_bytes()
        p = self.run_script('--dry-run')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('/AllSpacesAndDisplays', p.stdout)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.backups(), [])

    def test_a_missing_store_is_created_with_stills(self):
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        store = plistlib.loads(self.store.read_bytes())
        self.assert_still(store['AllSpacesAndDisplays'])
        self.assert_still(store['SystemDefault'])

    def test_an_unknown_entry_layout_is_refused_untouched(self):
        self.write_store({'AllSpacesAndDisplays': self.linked(), 'SystemDefault': {'Type': 'per-app', 'Desktop': {}}})
        before = self.store.read_bytes()
        p = self.run_script()
        self.assertEqual(p.returncode, 1)
        self.assertIn("/SystemDefault: unknown entry type 'per-app'", p.stderr)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.backups(), [])

    def test_a_saver_that_is_not_a_bundle_is_refused(self):
        self.write_store({'AllSpacesAndDisplays': self.linked()})
        p = self.run_script(saver=self.picture)
        self.assertEqual(p.returncode, 2)
        self.assertIn('not a screen saver bundle', p.stderr)


class SpotlightExclusions(Fixture):
    """Config parsing and planning; the calls into mds are exercised by `spotlight-exclusions check`."""
    FEATURE = FEATURES / 'macos.spotlight'

    @classmethod
    def setUpClass(cls):
        import importlib.machinery
        import importlib.util
        script = cls.FEATURE / 'home/.local/bin/spotlight-exclusions'
        loader = importlib.machinery.SourceFileLoader('spotlight_exclusions', str(script))
        cls.tool = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.tool)

    def config(self, text):
        path = self.path / 'exclusions'
        path.write_text(text)
        return path

    def test_config_expands_home_normalizes_and_drops_comments_and_duplicates(self):
        from unittest import mock
        home = self.path / 'home'
        text = '# comment\n\n~/Library/pnpm\n  /usr/local/  \n~/Library/../Library/pnpm\n'
        with mock.patch.dict(os.environ, HOME=str(home)):
            folders = self.tool.read_config(self.config(text))
        self.assertEqual(folders, [str(home / 'Library/pnpm'), '/usr/local'])

    def test_relative_path_is_rejected_with_its_line(self):
        with self.assertRaisesRegex(self.tool.ConfigError, r'exclusions:2: .*not an absolute'):
            self.tool.read_config(self.config('/usr/local\nLibrary/pnpm\n'))

    def test_shipped_config_parses(self):
        folders = self.tool.read_config(self.FEATURE / 'home/.config/spotlight/exclusions')
        self.assertIn('/usr/local', folders)
        self.assertTrue(all(os.path.isabs(f) for f in folders))

    def test_plan_matches_folders_by_identity_not_spelling(self):
        kept, new = self.path / 'kept', self.path / 'new'
        kept.mkdir()
        new.mkdir()
        alias = self.path / 'alias'
        alias.symlink_to(kept)
        absent = str(self.path / 'absent')
        result = self.tool.plan([str(kept), str(new), absent], current=[str(alias), str(self.path / 'gone')])
        self.assertEqual(result.excluded, [str(kept)])
        self.assertEqual(result.add, [str(new)])
        self.assertEqual(result.absent, [absent])

    def configured(self, shared, local=None):
        from unittest import mock
        self.config(shared)
        if local is not None:
            (self.path / 'exclusions.local').write_text(local)
        with mock.patch.dict(os.environ, SPOTLIGHT_EXCLUSIONS_FILE=str(self.path / 'exclusions')):
            return self.tool.configured_folders()

    def test_local_list_follows_the_shared_list_without_duplicates(self):
        folders = self.configured('/usr/local\n/opt/shared\n', local='/opt/checkout\n/usr/local\n')
        self.assertEqual(folders, ['/usr/local', '/opt/shared', '/opt/checkout'])

    def test_missing_local_list_leaves_the_shared_list(self):
        self.assertEqual(self.configured('/usr/local\n'), ['/usr/local'])

    def test_the_feature_check_reports_what_apply_would_exclude(self):
        kept, new = self.path / 'kept', self.path / 'new'
        kept.mkdir()
        new.mkdir()
        self.config(f'{kept}\n{new}\n{self.path / "absent"}\n')
        store = self.path / 'store.json'
        store.write_text(json.dumps([str(kept)]))
        tool = self.FEATURE / 'home/.local/bin/spotlight-exclusions'
        env = dict(self.env, SPOTLIGHT_EXCLUSIONS_FILE=str(self.path / 'exclusions'),
                   SPOTLIGHT_EXCLUSIONS_STORE=str(store))

        def check():
            p = subprocess.run([sys.executable, str(tool), 'check', '--json'], env=env,
                               capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)

        if sys.platform != 'darwin':
            self.skipTest('Spotlight exists only on macOS')
        self.assertEqual(check(), {'state': 'drift', 'detail': f'Spotlight indexes {new}'})
        p = subprocess.run([sys.executable, str(tool), 'apply'], env=env, capture_output=True, text=True, timeout=30,
                           check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(store.read_text()), [str(kept), str(new)])
        self.assertEqual(check(), {'state': 'ok', 'detail': ''})
        env['SPOTLIGHT_EXCLUSIONS_FILE'] = str(self.path / 'missing')
        self.assertEqual(check()['state'], 'error', 'a check that cannot read its list says so, and exits 0')

    def fake_mdfind(self, results, status=0):
        """An mdfind on PATH that logs its scope and prints RESULTS (one path per line)."""
        log = self.path / 'mdfind.log'
        listing = self.path / 'mdfind.out'
        listing.write_text(''.join(f'{r}\n' for r in results))
        script = self.bin / 'mdfind'
        script.write_text(f'#!/bin/sh\necho "$2" >> "{log}"\ncat "{listing}"\nexit {status}\n')
        script.chmod(0o755)
        return log

    def test_counts_come_from_one_query_on_the_parent(self):
        from unittest import mock
        work, code = self.path / 'work', self.path / 'code'
        work.mkdir()
        code.mkdir()
        # mdfind prints canonical paths: /private/var, not the /var symlink.
        real = Path(os.path.realpath(self.path))
        log = self.fake_mdfind([real / 'work/a', real / 'work/b/c', real / 'code/d', real / 'workshop/e', real / 'f'])
        with mock.patch.dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}'):
            counts = self.tool.indexed_items([str(work), str(code)], timeout=10)
        self.assertEqual(counts, {str(work): '2', str(code): '1'})
        self.assertEqual(log.read_text().split(), [os.path.realpath(self.path)])

    def test_failed_count_reads_unknown(self):
        from unittest import mock
        work = self.path / 'work'
        work.mkdir()
        self.fake_mdfind([work / 'a'], status=1)
        with mock.patch.dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}'):
            self.assertEqual(self.tool.indexed_items([str(work)], timeout=10), {str(work): '?'})

    def test_local_list_errors_name_the_local_file(self):
        (self.path / 'file').write_text('')
        with self.assertRaisesRegex(self.tool.ConfigError, r'exclusions\.local: .*file is not a folder'):
            self.configured('/usr/local\n', local=f'{self.path / "file"}\n')



NIGHT_SHIFT = FEATURES / 'macos.night-shift/bin/dotfiles-night-shift'
NIGHT_SHIFT_TEARDOWN = FEATURES / 'macos.night-shift/hooks/teardown'

# The Night Shift helper's compiler for tests. It writes a helper that keeps
# the temperature in $NIGHT_SHIFT_TEST_STATE instead of the display daemon and
# records each call in $NIGHT_SHIFT_TEST_STATE.calls. NIGHT_SHIFT_CC_FAIL fails
# the build; NIGHT_SHIFT_RESTORE_FAIL fails the helper's restore.
NIGHT_SHIFT_CC_STUB = r"""[ -z "${NIGHT_SHIFT_CC_FAIL:-}" ] || { echo "cc: $NIGHT_SHIFT_CC_FAIL" >&2; exit 1; }
while [ $# -gt 1 ]; do [ "$1" != -o ] || out=$2; shift; done
cat > "$out" <<'HELPER'
#!/bin/sh
state=${NIGHT_SHIFT_TEST_STATE:?}
printf '%s\n' "$*" >> "$state.calls"
current=$(cat "$state" 2>/dev/null)
case $1 in
check) if [ "$current" = none ]; then
           printf '{"state": "pending", "detail": "%s K waits for a display"}\n' "$3"
       elif [ "$current" = "$3" ]; then
           printf '{"state": "ok", "detail": "on all day at %s K"}\n' "$3"
       else
           printf '{"state": "drift", "detail": "want %s K"}\n' "$3"
       fi ;;
apply) [ -f "$5" ] || { mkdir -p "$(dirname "$5")"; printf '%s\n' "$current" > "$5"; }
       [ "$current" = none ] || printf '%s\n' "$3" > "$state" ;;
restore) [ -z "${NIGHT_SHIFT_RESTORE_FAIL:-}" ] || exit 70
       cp "$2" "$state" ;;
esac
HELPER
chmod +x "$out"
"""


class NightShift(Fixture):
    """dotfiles-night-shift builds the helper from its own source only and holds
    the set temperature; the teardown hook puts back what the first apply found."""

    def setUp(self):
        super().setUp()
        self.stub_night_shift()
        self.dir = self.path / 'libexec/night-shift'
        self.state_dir = self.path / 'state/night-shift'
        self.record = self.state_dir / 'previous.plist'
        self.daemon = Path(self.env['NIGHT_SHIFT_TEST_STATE'])
        self.env.update(DOTFILES_DIR=str(ROOT), NIGHT_SHIFT_DIR=str(self.dir),
                        NIGHT_SHIFT_STATE_DIR=str(self.state_dir), DOTFILES_NIGHT_SHIFT_KELVIN='3500')

    def night_shift(self, *args):
        return subprocess.run(['/bin/bash', str(NIGHT_SHIFT), *args], env=self.env,
                              capture_output=True, text=True, timeout=120, check=False)

    def teardown(self):
        return subprocess.run(['/bin/sh', str(NIGHT_SHIFT_TEARDOWN)], env=self.env,
                              capture_output=True, text=True, timeout=60, check=False)

    def check(self):
        p = self.night_shift('check', '--json')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def calls(self):
        calls = Path(f'{self.daemon}.calls')
        return calls.read_text().splitlines() if calls.exists() else []

    def test_apply_builds_once_and_holds_the_setting(self):
        self.daemon.write_text('4100\n')
        self.assertEqual(self.check()['state'], 'missing')

        p = self.night_shift('apply')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'built      {self.dir / "night-shift"}', p.stdout)
        self.assertEqual(self.calls()[-1], f'apply --kelvin 3500 --record {self.record}')
        self.assertEqual(self.check(), {'state': 'ok', 'detail': 'on all day at 3500 K'})

        self.env['DOTFILES_NIGHT_SHIFT_KELVIN'] = '3000'
        self.assertEqual(self.check()['state'], 'drift')
        p = self.night_shift('apply')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn('built', p.stdout, 'an unchanged source is not built again')
        self.assertEqual(self.check(), {'state': 'ok', 'detail': 'on all day at 3000 K'})

    def test_a_temperature_waiting_for_a_display_is_pending_not_a_failure(self):
        self.daemon.write_text('none\n')
        self.assertEqual(self.night_shift('apply').returncode, 0)

        self.assertEqual(self.check(), {'state': 'pending', 'detail': '3500 K waits for a display'})
        p = self.night_shift('check')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.split(), ['pending', '3500', 'K', 'waits', 'for', 'a', 'display'])

    def test_a_helper_built_from_other_sources_is_drift_until_apply_rebuilds_it(self):
        self.assertEqual(self.night_shift('apply').returncode, 0)
        (self.dir / 'source.sha256').write_text('0' * 64 + '\n')

        result = self.check()
        self.assertEqual(result['state'], 'drift')
        self.assertIn('was built from other sources', result['detail'])
        p = self.night_shift('apply')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('built', p.stdout)
        self.assertEqual(self.check()['state'], 'ok')

    def test_a_failed_build_leaves_no_helper(self):
        self.env['NIGHT_SHIFT_CC_FAIL'] = 'no SDK'

        p = self.night_shift('apply')
        self.assertEqual(p.returncode, 70)
        self.assertIn('cc: no SDK', p.stderr)
        self.assertEqual(list(self.dir.iterdir()), [])
        self.assertEqual(self.check()['state'], 'missing')

    def test_the_temperature_must_be_set_and_a_whole_number(self):
        self.assertEqual(self.night_shift('apply').returncode, 0)
        cases = [
            ('unset', None, 'DOTFILES_NIGHT_SHIFT_KELVIN is not set'),
            ('fractional', '3500.5', 'night_shift.kelvin is 3500.5, not a whole number of kelvin'),
        ]
        for name, value, message in cases:
            with self.subTest(name):
                self.env.pop('DOTFILES_NIGHT_SHIFT_KELVIN', None)
                if value is not None:
                    self.env['DOTFILES_NIGHT_SHIFT_KELVIN'] = value
                result = self.check()
                self.assertEqual(result['state'], 'error')
                self.assertIn(message, result['detail'])
                p = self.night_shift('apply')
                self.assertEqual(p.returncode, 64)
                self.assertIn(message, p.stderr)

    def test_teardown_puts_back_what_the_first_apply_found_and_removes_everything(self):
        self.daemon.write_text('4100\n')
        self.assertEqual(self.night_shift('apply').returncode, 0)
        self.assertEqual(self.daemon.read_text(), '3500\n')

        for _ in range(2):
            p = self.teardown()
            self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.daemon.read_text(), '4100\n')
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.state_dir.exists())
        self.assertEqual([call for call in self.calls() if call.startswith('restore')], [f'restore {self.record}'])

    def test_a_failed_restore_keeps_the_helper_and_record_for_the_next_try(self):
        self.assertEqual(self.night_shift('apply').returncode, 0)
        self.env['NIGHT_SHIFT_RESTORE_FAIL'] = '1'

        p = self.teardown()
        self.assertNotEqual(p.returncode, 0)
        self.assertTrue((self.dir / 'night-shift').exists())
        self.assertTrue(self.record.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'Night Shift is macOS only')
    def test_the_real_helper_builds_and_finds_the_display_daemon(self):
        """The real build, and the private CoreBrightness calls it needs on this
        macOS. Read-only: no Mac takes a temperature of 1 K, so with a display
        that supports Night Shift the check stops at the range. Without one the
        daemon reports no range to hold 1 K against, so the check reports the
        temperature pending, or the schedule's drift, and changes nothing."""
        tools = subprocess.run(['xcode-select', '-p'], capture_output=True, timeout=30, check=False)
        if tools.returncode != 0:
            self.skipTest('the Command Line Tools are not installed')
        del self.env['NIGHT_SHIFT_CC']
        self.env['DOTFILES_NIGHT_SHIFT_KELVIN'] = '1'

        p = self.night_shift('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        result = self.check()
        unsupported = {'state': 'ok', 'detail': 'this Mac does not support Night Shift'}
        if result == unsupported:
            return
        if result['state'] == 'error':
            self.assertRegex(result['detail'], r"^1 K is outside this Mac's Night Shift range, \d+ K to \d+ K$")
        elif result['state'] == 'pending':
            self.assertRegex(result['detail'], r'^1 K waits for a display that supports Night Shift;')
        else:
            self.assertEqual(result['state'], 'drift')
            self.assertRegex(result['detail'], r'^schedule ')


class DiskHygiene(Fixture):
    """bin/disk-hygiene deletes what nobody has used for its window."""

    OLD = time.time() - 30 * 86400
    SESSION = '0e351e5b-ab30-4b92-ba41-ef1112fdc582'
    OTHER = '7afe0905-7498-4687-ad48-608587873eb8'

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.tmp = self.path / 'tmp'
        self.volumes = self.path / 'Volumes'
        for d in (self.home / '.cache', self.tmp, self.volumes):
            d.mkdir(parents=True)
        self.env.update(HOME=str(self.home), DISK_HYGIENE_TMP=str(self.tmp),
                        DISK_HYGIENE_VOLUMES=str(self.volumes), XDG_STATE_HOME=str(self.path / 'state'),
                        CODEX_HOME=str(self.home / '.codex'))
        self.env.pop('DISK_HYGIENE_KEEP', None)
        self.env.pop('DISK_HYGIENE_TRANSCRIPT_DAYS', None)
        self.env.pop('DISK_HYGIENE_KEYED', None)
        self.env.pop('DISK_HYGIENE_CACHE_DRIVE', None)
        self.env.pop('DISK_HYGIENE_RELOCATE', None)

    def tree(self, root, files=('data',), age=None):
        """A directory holding FILES; with AGE, every entry was last used that long ago."""
        root.mkdir(parents=True, exist_ok=True)
        for name in files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text('x')
        if age is not None:
            for entry in sorted(root.rglob('*'), key=lambda e: -len(e.parts)) + [root]:
                os.utime(entry, (age, age), follow_symlinks=False)
        return root

    def run_hygiene(self, *args):
        return subprocess.run([str(ROOT / 'bin/disk-hygiene'), *args], env=self.env,
                              capture_output=True, text=True, timeout=60, check=False)

    def scratch(self, tmp, project, session):
        return tmp / f'claude-{os.getuid()}' / project / session

    def test_deletes_only_scratch_of_sessions_unused_for_the_window(self):
        stale = self.tree(self.scratch(self.tmp, '-Users-me', self.SESSION), ('tasks/a.output',), self.OLD)
        # A live session's markers are directories with nothing inside.
        live = self.scratch(self.tmp, '-Users-me', self.OTHER)
        for d in ('started', 'scratchpad'):
            (live / d).mkdir(parents=True)
        not_a_session = self.tree(self.scratch(self.tmp, '-Users-me', 'notes'), age=self.OLD)
        not_a_project = self.tree(self.scratch(self.tmp, 'bundled-skills', '2.1.325'), age=self.OLD)
        on_drive = self.tree(self.scratch(self.volumes / 'D/tmp', '-Volumes-D-w', self.SESSION), age=self.OLD)
        stale_pad = self.tree(self.scratch(self.tmp, 's', '085238855701'), ('scratchpad/render.yaml',), self.OLD)
        live_pad = self.tree(self.scratch(self.volumes / 'D/tmp', 's', '787038752657'), ('scratchpad/a.json',))
        not_a_pad = self.tree(self.scratch(self.tmp, 's', 'notes'), age=self.OLD)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(stale.exists())
        self.assertFalse(on_drive.exists())
        self.assertFalse(on_drive.parent.exists(), 'an emptied project directory stays behind')
        self.assertFalse(stale_pad.exists())
        for kept in (live, not_a_session, not_a_project, live_pad, not_a_pad):
            self.assertTrue(kept.exists(), kept)

    def rollout(self, rel, session, written, read=None):
        """A Codex transcript under CODEX_HOME/REL, last written at WRITTEN and read at READ."""
        f = self.home / '.codex' / rel / f'rollout-2026-01-02T03-04-05-{session}.jsonl'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('{}\n')
        os.utime(f, (read or written, written))
        return f

    def stub_codex(self, failing=''):
        """A codex whose `delete --force ID` removes ID's transcript, except FAILING's."""
        audit = self.path / 'codex-audit'
        self.cli('codex', f'printf "%s\\n" "$*" >> {audit}\n'
                          '[ "$1" = delete ] && [ "$2" = --force ] || exit 2\n'
                          f'[ "$3" = "{failing}" ] && exit 1\n'
                          'find "$CODEX_HOME" -name "rollout-*-$3.jsonl" -delete')
        return lambda: sorted(audit.read_text().splitlines()) if audit.exists() else []

    def test_codex_sessions_unwritten_for_the_window_are_deleted_through_codex(self):
        stale_ids = ('11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222',
                     '33333333-3333-4333-8333-333333333333')
        long_ago = time.time() - 120 * 86400
        stale = self.rollout('sessions/2026/01/02', stale_ids[0], long_ago)
        only_read = self.rollout('sessions/2026/01/03', stale_ids[1], long_ago, read=time.time())
        archived = self.rollout('archived_sessions', stale_ids[2], long_ago)
        fresh = self.rollout('sessions/2026/11/25', self.SESSION, time.time(), read=long_ago)
        within_window = self.rollout('sessions/2026/09/26', self.OTHER, time.time() - 60 * 86400)
        notes = self.home / '.codex/sessions/notes.txt'
        notes.write_text('x')
        os.utime(notes, (long_ago, long_ago))
        calls = self.stub_codex()

        p = self.run_hygiene('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(calls(), [], 'a dry run deletes nothing')
        self.assertEqual(p.stdout.count('would delete Codex session'), 3, p.stdout)

        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(calls(), sorted(f'delete --force {i}' for i in stale_ids))
        for gone in (stale, only_read, archived):
            self.assertFalse(gone.exists(), gone)
        self.assertFalse(stale.parent.exists(), 'the emptied date directory goes')
        for stays in (fresh, within_window, notes, self.home / '.codex/sessions'):
            self.assertTrue(stays.exists(), stays)

    def test_a_codex_session_codex_cannot_delete_fails_the_run(self):
        stuck = self.rollout('sessions/2026/01/02', self.OTHER, time.time() - 120 * 86400)
        self.stub_codex(failing=self.OTHER)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'could not delete Codex session {self.OTHER}', p.stdout)
        self.assertTrue(stuck.exists())

    def test_caches_go_whole_or_a_key_at_a_time(self):
        cache = self.home / '.cache'
        unused = self.tree(cache / 'oldtool', ('a', 'deep/b'), self.OLD)
        in_use = self.tree(cache / 'livetool', ('old',), self.OLD)
        (in_use / 'fresh').write_text('x')
        old_key = self.tree(cache / 'repo-a/pr1-sync', age=self.OLD)
        new_key = self.tree(cache / 'repo-a/pr2-sync')
        generated = self.home / '.config/dotfiles/generated'
        generated.mkdir(parents=True)
        (generated / 'env.sh').write_text("export DISK_HYGIENE_KEYED='repo-a'\n")
        kept = self.tree(cache / 'models', age=self.OLD)
        target = self.tree(self.path / 'elsewhere', age=self.OLD)
        (cache / 'linked').symlink_to(target)
        on_drive = self.tree(self.volumes / 'D/cache/xdg/oldtool', age=self.OLD)
        self.env['DISK_HYGIENE_KEEP'] = 'models'
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for gone in (unused, old_key, on_drive):
            self.assertFalse(gone.exists(), gone)
        for stays in (in_use / 'old', new_key, kept, target / 'data', cache / 'linked'):
            self.assertTrue(stays.exists(), stays)

    def test_read_only_trees_are_removed(self):
        tool = self.tree(self.home / '.cache/tool', ('mod/example.com@v1/go.mod',), self.OLD)
        module = tool / 'mod/example.com@v1'
        (module / 'go.mod').chmod(0o444)
        module.chmod(0o555)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((self.home / '.cache/tool').exists())

    def test_an_entry_it_cannot_read_all_of_counts_as_used(self):
        tool = self.tree(self.home / '.cache/tool', ('private/data', 'other'), self.OLD)
        (tool / 'private').chmod(0)
        self.addCleanup((tool / 'private').chmod, 0o755)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((tool / 'other').exists())

    def test_file_caches_lose_only_their_unused_files(self):
        index = self.home / 'Library/Caches/goimports'
        self.tree(index, ('old.idx',), self.OLD)
        (index / 'new.idx').write_text('x')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(f.name for f in index.iterdir()), ['new.idx'])

    def cache_drive(self, relocate):
        """A mounted drive D named as the cache drive, relocating RELOCATE."""
        drive = self.volumes / 'D'
        drive.mkdir()
        self.env.update(DISK_HYGIENE_CACHE_DRIVE=str(drive), DISK_HYGIENE_RELOCATE=relocate)
        return drive

    def test_caches_move_to_the_cache_drive_and_their_internal_copies_go(self):
        drive = self.cache_drive('Library/Caches/gopls .cache/uv Library/Caches/staticcheck '
                                 'Library/Caches/absent .npm/_cacache=npm')
        caches = self.home / 'Library/Caches'
        gopls = self.tree(caches / 'gopls', ('index/a',))
        uv = self.tree(self.home / '.cache/uv', ('wheels/b',))
        elsewhere = self.tree(self.path / 'elsewhere')
        (caches / 'staticcheck').symlink_to(elsewhere)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for src, name in ((gopls, 'gopls'), (uv, 'uv')):
            with self.subTest(name):
                self.assertTrue(src.is_symlink(), src)
                self.assertEqual(os.readlink(src), str(drive / 'cache/xdg' / name))
                self.assertEqual(list((drive / 'cache/xdg' / name).iterdir()), [], 'a moved cache starts over')
                self.assertIn(f'moved cache {src} to {drive}/cache/xdg/{name}', p.stdout)
        self.assertEqual(os.readlink(caches / 'staticcheck'), str(elsewhere), 'a link it did not make stays')
        self.assertFalse(os.path.lexists(caches / 'absent'), 'a cache its tool never made is not linked')
        self.assertFalse((self.home / '.npm').exists())
        self.assertEqual(list(self.home.rglob('*.disk-hygiene-*')), [], 'the internal copy is deleted')

    def test_a_relocated_cache_pruned_whole_on_the_drive_gets_its_directory_back(self):
        drive = self.cache_drive('Library/Caches/gopls')
        target = self.tree(drive / 'cache/xdg/gopls', ('old',), self.OLD)
        (self.home / 'Library/Caches').mkdir(parents=True)
        (self.home / 'Library/Caches/gopls').symlink_to(target)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(target.is_dir(), 'a tool would find its link dangling')
        self.assertFalse((target / 'old').exists())
        self.assertIn(f'recreated {target}', p.stdout)

    def test_a_relocated_file_cache_still_loses_only_its_unused_files(self):
        drive = self.cache_drive('Library/Caches/goimports')
        target = self.tree(drive / 'cache/xdg/goimports', ('old.idx',), self.OLD)
        (target / 'new.idx').write_text('x')
        (self.home / 'Library/Caches').mkdir(parents=True)
        (self.home / 'Library/Caches/goimports').symlink_to(target)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(f.name for f in target.iterdir()), ['new.idx'])

    def test_a_cache_a_running_process_has_open_waits(self):
        self.cache_drive('Library/Caches/index')
        index = self.tree(self.home / 'Library/Caches/index', ('db.sqlite',))
        holder = subprocess.Popen([sys.executable, '-c', 'import sys, time; f = open(sys.argv[1]); print("open", flush=True); time.sleep(60)',
                                   str(index / 'db.sqlite')], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), 'open')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(index.is_symlink())
        self.assertTrue((index / 'db.sqlite').exists())
        self.assertIn(f'cache {index} is open in a running process', p.stdout)

    def test_the_cache_drive_is_found_among_more_volumes_than_a_pipe_holds(self):
        drive = self.cache_drive('Library/Caches/gopls')
        # Enough names after D that the listing is still being written when
        # the search for D already has its answer.
        for n in range(300):
            (self.volumes / f'z{n:03}{"x" * 240}').mkdir()
        gopls = self.tree(self.home / 'Library/Caches/gopls', ('index/a',))
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('is not mounted', p.stdout)
        self.assertEqual(os.readlink(gopls), str(drive / 'cache/xdg/gopls'))

    def test_caches_stay_while_the_cache_drive_is_not_mounted(self):
        self.env.update(DISK_HYGIENE_CACHE_DRIVE=str(self.volumes / 'Gone'), DISK_HYGIENE_RELOCATE='Library/Caches/gopls')
        gopls = self.tree(self.home / 'Library/Caches/gopls')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(gopls.is_symlink())
        self.assertTrue((gopls / 'data').exists())
        self.assertIn('is not mounted', p.stdout)

    def test_dry_run_moves_no_cache(self):
        drive = self.cache_drive('Library/Caches/gopls')
        gopls = self.tree(self.home / 'Library/Caches/gopls')
        p = self.run_hygiene('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(gopls.is_symlink())
        self.assertFalse((drive / 'cache').exists())
        self.assertIn(f'would move cache {gopls} to {drive}/cache/xdg/gopls', p.stdout)

    def test_rejects_relocate_entries_outside_home(self):
        drive = self.cache_drive('/etc/x Library/../../up Library/Caches/ok=a/b')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        for entry in ('/etc/x', 'Library/../../up', 'Library/Caches/ok=a/b'):
            self.assertIn(f'DISK_HYGIENE_RELOCATE entry {entry}: want', p.stdout)
        self.assertFalse((drive / 'cache').exists())

    def test_dry_run_changes_nothing(self):
        stale = self.tree(self.scratch(self.tmp, '-Users-me', self.SESSION), age=self.OLD)
        unused = self.tree(self.home / '.cache/oldtool', age=self.OLD)
        p = self.run_hygiene('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(stale.exists() and unused.exists())
        self.assertIn(f'would remove cache {unused}', p.stdout)

    def test_rejects_windows_that_are_not_whole_days(self):
        for value in ('0', '-1', '1.5', 'week'):
            with self.subTest(value=value):
                self.env['DISK_HYGIENE_CACHE_DAYS'] = value
                p = self.run_hygiene('--dry-run')
                self.assertEqual(p.returncode, 2)
                self.assertIn('DISK_HYGIENE_CACHE_DAYS', p.stderr)


class RotateLog(Fixture):
    """rotate_log moves an outgrown log aside and keeps the newest archives."""

    def test_rotates_past_the_limit_and_keeps_the_newest_archives(self):
        log = self.path / 'sync.log'
        for epoch in (1700000000, 1700000100, 1700000200):
            (self.path / f'sync.log.{epoch}.old').write_text('old')
        log.write_text('x' * 20)
        p = self.bash('rotate_log "$1" 10 2', str(log), source='lib_sh/rotate-log.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(log.exists())
        archives = sorted(f.name for f in self.path.glob('sync.log.*.old'))
        self.assertEqual(len(archives), 2)
        self.assertEqual(archives[0], 'sync.log.1700000200.old')

    def test_leaves_a_log_within_the_limit(self):
        log = self.path / 'sync.log'
        log.write_text('x' * 5)
        p = self.bash('rotate_log "$1" 10 2', str(log), source='lib_sh/rotate-log.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(log.read_text(), 'x' * 5)


class SessionDrive(Fixture):
    """A session working on a drive keeps its scratch and its commands' caches there."""

    def drive_env(self, cwd, volumes):
        source = (FEATURES / 'agents.claude/zshrc.zsh').read_text()
        helper = source[source.index('_claude_drive_env() {'):]
        helper = helper[:helper.index('\n}\n') + 3]
        p = subprocess.run(['/bin/zsh', '-fc', helper + '_claude_drive_env "$1"; print -rl -- $reply "scratch=$REPLY"',
                            'test', str(volumes)], cwd=cwd, env=self.env, capture_output=True, text=True, timeout=20,
                           check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.split()

    def test_a_linked_directory_on_a_drive_uses_that_drive(self):
        volumes = self.path.resolve() / 'Volumes'
        work = volumes / 'D/workgroups/repo'
        work.mkdir(parents=True)
        (self.path / 'workgroups').symlink_to(volumes / 'D/workgroups')
        env = self.drive_env(self.path / 'workgroups/repo', volumes)
        self.assertEqual(env, [f'CLAUDE_CODE_TMPDIR={volumes}/D/tmp',
                               f'DOTFILES_CACHE_HOME={volumes}/D/cache/xdg',
                               f'scratch={volumes}/D/tmp'])
        self.assertTrue((volumes / 'D/tmp').is_dir() and (volumes / 'D/cache/xdg').is_dir())

    def test_a_directory_off_the_drives_changes_nothing(self):
        (self.path / 'Volumes').mkdir()
        self.assertEqual(self.drive_env(self.path, self.path.resolve() / 'Volumes'), ['scratch='])

    def test_shells_cache_on_the_drive_but_gitstead_keeps_its_cache(self):
        home = self.path / 'home'
        home.mkdir()
        install_shell(home, set())
        drive_cache = self.path / 'cache-xdg'
        drive_cache.mkdir()
        code = '. "$HOME/.config/shell/env.sh"; . "$HOME/.config/shell/env.sh"; printf "%s\\n" "$XDG_CACHE_HOME" "$GITSTEAD_CACHE"'
        for cache_home, expected in ((str(drive_cache), [str(drive_cache), f'{home}/.cache/gitstead']),
                                     (str(self.path / 'missing'), ['', ''])):
            with self.subTest(cache_home=cache_home):
                env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'DOTFILES_CACHE_HOME': cache_home}
                p = subprocess.run(['/bin/sh', '-c', code], env=env, capture_output=True, text=True, timeout=20,
                                   check=False)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(p.stdout.split('\n')[:2], expected)


class PasskeysOff(Fixture):
    FEATURE = FEATURES / 'browser.passkeys-off'
    EXTENSION = FEATURE / 'home/.local/share/browser-extensions/passkeys-off'
    TOOL = FEATURE / 'home/.local/bin/passkeys-off'

    def setUp(self):
        super().setUp()
        self.firefox = self.path / 'Firefox'
        self.chromium = self.path / 'Brave-Browser'
        self.env.update(PASSKEYS_OFF_FIREFOX=str(self.firefox), PASSKEYS_OFF_CHROMIUM=str(self.chromium),
                        PASSKEYS_OFF_EXTENSION=str(self.EXTENSION))

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(self.TOOL), *args], env=self.env,
                              capture_output=True, text=True, timeout=20, check=False)

    def firefox_profiles(self):
        """One relative and one absolute profile, as profiles.ini lists them."""
        relative = self.firefox / 'Profiles/abc.default-release'
        absolute = self.path / 'elsewhere/xyz.work'
        relative.mkdir(parents=True)
        absolute.mkdir(parents=True)
        (self.firefox / 'profiles.ini').write_text(
            '[General]\nStartWithLastProfile=1\n\n'
            '[Profile0]\nName=default-release\nIsRelative=1\nPath=Profiles/abc.default-release\n\n'
            f'[Profile1]\nName=work\nIsRelative=0\nPath={absolute}\n\n[Install4F96D1932A9F858E]\nDefault=x\n')
        return relative, absolute

    def chromium_profile(self, name, extensions):
        profile = self.chromium / name
        profile.mkdir(parents=True)
        (profile / 'Secure Preferences').write_text(json.dumps({'extensions': {'settings': extensions}}))

    @unittest.skipUnless(shutil.which('node'), 'node required to run the extension script')
    def test_extension_refuses_passkeys_and_keeps_explicit_sign_in(self):
        manifest = json.loads((self.EXTENSION / 'manifest.json').read_text())
        script = manifest['content_scripts'][0]
        self.assertEqual((script['world'], script['run_at'], script['all_frames']), ('MAIN', 'document_start', True))
        harness = self.path / 'harness.mjs'
        harness.write_text("""
const {readFileSync} = await import('node:fs');
const calls = [];
globalThis.CredentialsContainer = class {
  create(options) { calls.push('create'); return Promise.resolve('native create'); }
  get(options) { calls.push('get'); return Promise.resolve('native get'); }
};
globalThis.PublicKeyCredential = class {};
PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable = async () => true;
PublicKeyCredential.isConditionalMediationAvailable = async () => true;
PublicKeyCredential.getClientCapabilities = async () => ({conditionalGet: true, hybridTransport: true});
(0, eval)(readFileSync(process.env.SCRIPT, 'utf8'));
const credentials = new CredentialsContainer();
const settle = (p) => p.then((v) => `resolved: ${v}`, (e) => e.name);
const page = new AbortController();
const conditional = settle(credentials.get({publicKey: {}, mediation: 'conditional', signal: page.signal}));
const pending = await Promise.race([conditional, new Promise((r) => setTimeout(() => r('pending'), 50))]);
page.abort(new DOMException('page cancelled', 'AbortError'));
process.stdout.write(JSON.stringify({
  uvpaa: await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(),
  conditionalAvailable: await PublicKeyCredential.isConditionalMediationAvailable(),
  capabilities: await PublicKeyCredential.getClientCapabilities(),
  createPasskey: await settle(credentials.create({publicKey: {}})),
  createPassword: await settle(credentials.create({password: {}})),
  conditionalBeforeAbort: pending,
  conditionalAfterAbort: await conditional,
  explicitSignIn: await settle(credentials.get({publicKey: {}})),
  nativeCalls: calls,
}));
""")
        env = dict(self.env, SCRIPT=str(self.EXTENSION / script['js'][0]))
        p = subprocess.run(['node', str(harness)], env=env, capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {
            'uvpaa': False,
            'conditionalAvailable': False,
            'capabilities': {'conditionalGet': False, 'hybridTransport': False},
            'createPasskey': 'NotAllowedError',
            'createPassword': 'resolved: native create',
            'conditionalBeforeAbort': 'pending',
            'conditionalAfterAbort': 'AbortError',
            'explicitSignIn': 'resolved: native get',
            'nativeCalls': ['create', 'get'],
        })

    def test_apply_writes_the_block_once_and_keeps_other_prefs(self):
        relative, absolute = self.firefox_profiles()
        (relative / 'user.js').write_text(
            'user_pref("browser.startup.page", 3);\n'
            '// BEGIN passkeys-off (old wording)\nuser_pref("security.webauthn.enable_macos_passkeys", true);\n'
            '// END passkeys-off\nuser_pref("general.smoothScroll", false);')
        dry = self.run_tool('apply', '--dry-run')
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn('would write', dry.stdout)
        self.assertFalse((absolute / 'user.js').exists())

        self.assertEqual(self.run_tool('check').returncode, 1)
        first = self.run_tool('apply')
        self.assertEqual(first.returncode, 0, first.stderr)
        expected_block = ('// BEGIN passkeys-off (written by ~/.local/bin/passkeys-off; edits between these lines are replaced)\n'
                          'user_pref("security.webauthn.enable_macos_passkeys", false);\n'
                          'user_pref("security.webauthn.enable_conditional_mediation", false);\n'
                          '// END passkeys-off\n')
        self.assertEqual((relative / 'user.js').read_text(),
                         'user_pref("browser.startup.page", 3);\nuser_pref("general.smoothScroll", false);\n' + expected_block)
        self.assertEqual((absolute / 'user.js').read_text(), expected_block)

        second = self.run_tool('apply')
        self.assertEqual(second.stdout.count(': ok'), 2, second.stdout)
        check = self.run_tool('check')
        self.assertEqual(check.returncode, 0, check.stdout)
        self.assertIn('Passwords app', check.stdout)

    def test_check_reports_each_chromium_profile(self):
        unpacked = {'location': 4, 'path': str(self.EXTENSION)}
        self.chromium_profile('Default', {'a' * 32: unpacked, 'aeblfdkhhhdcdjpifhhbdiojplfjncoa': {'location': 1}})
        self.chromium_profile('Profile 1', {'b' * 32: dict(unpacked, disable_reasons=[1])})
        self.chromium_profile('Profile 2', {'c' * 32: {'location': 4, 'path': str(self.path / 'other')}})
        self.chromium_profile('System Profile', {})
        p = self.run_tool('check')
        self.assertEqual(p.returncode, 1)
        lines = p.stdout.splitlines()
        self.assertIn('Brave-Browser Default: ok', lines)
        self.assertIn('Brave-Browser Profile 1: Passkeys Off is disabled (turn it on in the extensions page)', lines)
        self.assertTrue(any(l.startswith('Brave-Browser Profile 2: Passkeys Off not loaded') for l in lines), p.stdout)
        self.assertFalse(any('System Profile' in l for l in lines))
        self.assertTrue(any(l.strip().startswith('1Password, in each browser') for l in lines), p.stdout)



MUXY_APP = Path('/Applications/Muxy.app')
needs_muxy = unittest.skipUnless((MUXY_APP / 'Contents/MacOS/muxy').exists(),
                                 'Muxy.app required: its own parser checks what muxy-reconcile writes')

# Muxy's settings.toml as the app saves it: tables in key order, servers among
# them. The prompt holds a line that looks like a [[servers]] table.
MUXY_SETTINGS = '''commands = []

[ai.commit]
include_unstaged = true
push = true

[ai.prompts]
commit = """
Summarize the change.
[[servers]]
id = "not a server"
"""

[appearance]
dark_theme = "Dracula"
hidden_worktrees = [
    "0123456789abcdef0123456789abcdef",
]
tips_visible = true

[appearance.sidebar_servers_expanded]

[clipboard]
copy_on_select = false

[quick_terminal]
enabled = true

[quick_terminal.shortcut]
type = "unassigned"

{servers}[window]
close_behavior = "close_session"
default_size = [
    1200.0,
    800.0,
]

[worktrees.projects]
'''


class MuxyReconcile(Fixture):
    """muxy-reconcile against a real Muxy profile directory and Muxy's own parser;
    ssh -G and this Mac's addresses are stand-ins."""
    FEATURE = FEATURES / 'tool.muxy'
    TOOL = FEATURE / 'home/.local/bin/muxy-reconcile'
    WRAPPER = FEATURE / 'home/.local/bin/muxy'
    # Each destination's HostName, as `ssh -G` would print it. The desk has two
    # interfaces: its alias names one, its .local name answers with the other.
    HOSTS: Final = {'desk': '192.0.2.94', 'desk.local': '192.0.2.230', 'laptop': '192.0.2.91',
                    'tower': '192.0.2.93', 'tower.local': '192.0.2.93', 'devbox': '198.51.100.7',
                    'gone': 'nowhere.invalid'}
    # Each machine's sshd host key answers on these addresses.
    MACHINES: Final = {'desk': ('192.0.2.94', '192.0.2.230'), 'laptop': ('192.0.2.91',),
                       'tower': ('192.0.2.93',), 'devbox': ('198.51.100.7',)}
    # The tests run as the Laptop.
    SELF = '192.0.2.91 127.0.0.1'

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory(prefix='muxy-host-keys-')
        lines = []
        for machine, addresses in cls.MACHINES.items():
            key = Path(cls.keys.name) / machine
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', machine, '-f', str(key)], check=True)
            kind, blob = (key.with_suffix('.pub')).read_text().split()[:2]
            lines.append(f'{",".join(addresses)} {kind} {blob}\n')
        cls.known_hosts = Path(cls.keys.name) / 'known_hosts'
        cls.known_hosts.write_text(''.join(lines))
        # Hashed, as HashKnownHosts writes them.
        subprocess.run(['ssh-keygen', '-q', '-H', '-f', str(cls.known_hosts)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

    def setUp(self):
        super().setUp()
        self.user = subprocess.run(['id', '-un'], capture_output=True, text=True, check=True).stdout.strip()
        self.profile = self.path / 'muxy'
        self.profile.mkdir()
        self.settings = self.profile / 'settings.toml'
        self.lists = self.path / 'config/muxy/servers.d'
        self.lists.mkdir(parents=True)
        self.state = self.path / 'state/muxy-reconcile/managed.json'
        self.log = self.path / 'logs/muxy-reconcile.log'
        (self.path / 'hosts').write_text(''.join(f'{k} {v}\n' for k, v in self.HOSTS.items()))
        self.cli('ssh', r'''[ "$1" = -G ] || exit 2; shift; [ "$1" = -- ] && shift
d=$1; user=$(id -un); host=${d#*@}; [ "$host" = "$d" ] || user=${d%%@*}
[ "$host" != "${FAKE_SSH_FAIL:-}" ] || { echo "ssh: $host: bad configuration" >&2; exit 255; }
mapped=$(awk -v h="$host" '$1 == h {print $2}' "$FAKE_SSH_HOSTS")
printf 'user %s\nhostname %s\nport 22\nuserknownhostsfile %s\nglobalknownhostsfile none\n' \
    "$user" "${mapped:-$host}" "$FAKE_KNOWN_HOSTS"
if [ -n "${FAKE_SSH_TOUCH:-}" ] && [ ! -e "$FAKE_SSH_TOUCH.done" ]; then
    printf '\n' >> "$FAKE_SSH_TOUCH"; : > "$FAKE_SSH_TOUCH.done"
fi''')
        self.env.update(MUXY_DIR=str(self.profile), XDG_CONFIG_HOME=str(self.path / 'config'),
                        XDG_STATE_HOME=str(self.path / 'state'), MUXY_RECONCILE_LOG=str(self.log),
                        MUXY_RECONCILE_SSH=str(self.bin / 'ssh'), FAKE_SSH_HOSTS=str(self.path / 'hosts'),
                        MUXY_RECONCILE_SELF_ADDRESSES=self.SELF, FAKE_KNOWN_HOSTS=str(self.known_hosts),
                        MUXY_RECONCILE_HOST_KEYS=str(Path(self.keys.name) / 'laptop.pub'),
                        # Never this Mac's own generated settings.
                        HOME=str(self.path / 'home'))
        for name in ('DOTFILES_MUXY_APP', 'MUXY_RECONCILE_MODE', 'MUXY_RECONCILE_EXCLUDE'):
            self.env.pop(name, None)
        self.generate(mode='apply')

    def generate(self, mode=None, exclude=''):
        """The settings as dotfiles apply generates them into env.sh; mode None
        is an env.sh from before muxy.reconcile existed."""
        generated = Path(self.env['HOME']) / '.config/dotfiles/generated'
        generated.mkdir(parents=True, exist_ok=True)
        settings = {'MUXY_RECONCILE_EXCLUDE': ('muxy.exclude_servers', exclude)}
        if mode is not None:
            settings['MUXY_RECONCILE_MODE'] = ('muxy.reconcile', mode)
        (generated / 'env.sh').write_text(''.join(
            f'[ -n "${{{var}:-}}" ] || {var}={shlex.quote(value)}; export {var} # {name}\n'
            for var, (name, value) in settings.items()))

    def write_settings(self, *servers):
        body = ''.join('[[servers]]\n' + ''.join(f'{k} = {json.dumps(v)}\n' for k, v in sorted(s.items())) + '\n'
                       for s in servers)
        self.settings.write_text(MUXY_SETTINGS.replace('{servers}', body))
        return self.settings.read_bytes()

    def declare(self, *servers, name='personal', group='Macs'):
        text = f'group = "{group}"\n' + ''.join(
            '\n[[server]]\n' + ''.join(f'{k} = {json.dumps(v)}\n' for k, v in s.items()) for s in servers)
        (self.lists / f'{name}.toml').write_text(text)

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(self.TOOL), *args], env=self.env,
                              capture_output=True, text=True, timeout=60, check=False)

    def servers(self):
        return tomllib.loads(self.settings.read_text()).get('servers', [])

    def without_servers(self, text):
        """The file with its [[servers]] tables taken out."""
        return re.sub(r'^\[\[servers\]\]\n(?:[a-z_]+ = .*\n)*\n?', '', text, flags=re.MULTILINE)

    def managed(self):
        profiles = json.loads(self.state.read_text())['profiles']
        return profiles[str(self.settings)]

    def declare_macs(self):
        self.declare({'name': 'Desk', 'ssh': 'desk'}, {'name': 'Laptop', 'ssh': 'laptop'},
                     {'name': 'tower', 'ssh': 'tower'})

    # A Muxy command line tool that reads settings.toml as TOML and answers
    # `config reload` as the file MUXY_TEST_RELOAD says: fails, applies, or
    # anything else for no app running.
    STAND_IN_MUXY = """import json, os, pathlib, sys, tomllib
args = sys.argv[1:]
with open(os.environ['MUXY_TEST_CALLS'], 'a') as calls:
    calls.write(' '.join(args) + '\\n')
if args[:2] == ['config', 'list']:
    settings = tomllib.loads((pathlib.Path(os.environ['MUXY_DIR']) / 'settings.toml').read_text())
    print(json.dumps({'servers': settings.get('servers', [])}))
elif args[:2] == ['config', 'reload']:
    answer = pathlib.Path(os.environ['MUXY_TEST_RELOAD']).read_text().strip()
    if answer == 'fails':
        sys.exit('muxy: the app did not answer')
    print(json.dumps({'applied': answer == 'applies'}))
"""

    def stand_in_muxy(self, reload):
        """Run against the stand-in Muxy, whose reload answers as RELOAD says until
        the returned file says otherwise; self.reloads() counts the reloads asked for."""
        tool = self.path / 'Muxy.app/Contents/MacOS/muxy'
        tool.parent.mkdir(parents=True)
        tool.write_text(f'#!{sys.executable}\n{self.STAND_IN_MUXY}')
        tool.chmod(0o755)
        answer = self.path / 'muxy-reload'
        answer.write_text(reload)
        self.env.update(DOTFILES_MUXY_APP=str(self.path / 'Muxy.app'), MUXY_TEST_RELOAD=str(answer),
                        MUXY_TEST_CALLS=str(self.path / 'muxy-calls'))
        return answer

    def reloads(self):
        calls = self.path / 'muxy-calls'
        return calls.read_text().splitlines().count('config reload --json') if calls.exists() else 0

    def test_a_reload_that_failed_is_asked_for_again_until_the_app_applies_the_change(self):
        """The file is in step from the second run on: only the state file knows the app is behind."""
        reload = self.stand_in_muxy('fails')
        self.write_settings()
        self.declare({'name': 'tower', 'ssh': 'tower'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'wrote {self.settings}, but the running Muxy did not apply it (the app did not answer); '
                      'the next run asks again, and it applies when Muxy next starts', p.stderr)
        self.assertEqual([server['name'] for server in self.servers()], ['tower'])
        self.assertEqual(json.loads(self.state.read_text())['reload_owed'], [str(self.settings)])

        p = self.run_tool()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'{self.settings} is in step, but the running Muxy has still not applied it '
                      '(the app did not answer)', p.stderr)
        self.assertEqual(self.reloads(), 2)

        reload.write_text('applies')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('in step: ', p.stdout)
        self.assertIn('; the running app applied the earlier change', p.stdout)
        self.assertEqual(self.reloads(), 3)
        self.assertEqual(json.loads(self.state.read_text())['reload_owed'], [])

        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('earlier change', p.stdout)
        self.assertEqual(self.reloads(), 3, 'nothing is owed any more')

    def test_an_owed_reload_ends_when_muxy_is_not_running(self):
        """An app that starts later reads the file itself."""
        reload = self.stand_in_muxy('fails')
        self.write_settings()
        self.declare({'name': 'tower', 'ssh': 'tower'})
        self.assertEqual(self.run_tool().returncode, 1)
        reload.write_text('not running')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('; Muxy is not running; it reads the earlier change at start', p.stdout)
        self.assertEqual(self.run_tool().returncode, 0)
        self.assertEqual(self.reloads(), 2)

    def test_report_asks_for_no_reload_and_keeps_it_owed(self):
        self.stand_in_muxy('fails')
        self.write_settings()
        self.declare({'name': 'tower', 'ssh': 'tower'})
        self.assertEqual(self.run_tool().returncode, 1)
        state = self.state.read_bytes()
        p = self.run_tool('--mode', 'report')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('; the running Muxy has not applied an earlier change, and is not asked to, '
                      'as muxy.reconcile is report', p.stdout)
        self.assertEqual(self.reloads(), 1)
        self.assertEqual(self.state.read_bytes(), state)

    def test_a_change_the_app_applies_owes_nothing(self):
        self.stand_in_muxy('applies')
        self.write_settings()
        self.declare({'name': 'tower', 'ssh': 'tower'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('the running app applied it', p.stdout)
        self.assertEqual(json.loads(self.state.read_text())['reload_owed'], [])
        self.assertEqual(self.run_tool().returncode, 0)
        self.assertEqual(self.reloads(), 1)

    def test_an_ifconfig_that_does_not_answer_fails_the_run(self):
        self.write_settings()
        self.cli('ifconfig', 'sleep 30')
        del self.env['MUXY_RECONCILE_SELF_ADDRESSES']
        self.env.update(MUXY_RECONCILE_IFCONFIG=str(self.bin / 'ifconfig'), MUXY_RECONCILE_TIMEOUT='1')
        p = self.run_tool()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(p.stderr, 'muxy-reconcile: ifconfig: no answer within 1s\n')
        self.assertTrue(self.log.read_text().endswith(' error: ifconfig: no answer within 1s\n'))

    @needs_muxy
    def test_adopts_the_same_machine_by_host_key_skips_this_mac_and_adds_the_rest(self):
        desk_id = '5e1ec7ed5e1ec7ed5e1ec7ed5e1ec7ed'
        before = self.write_settings({'group': 'active', 'id': desk_id, 'name': 'desk',
                                      'password_login': True, 'ssh': f'{self.user}@desk.local'})
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 added, 1 adopted', p.stdout)
        desk, tower = self.servers()
        self.assertEqual(desk, {'group': 'Macs', 'id': desk_id, 'name': 'Desk', 'password_login': True, 'ssh': 'desk'},
                         'the entry keeps its id, and the keys a list does not set')
        self.assertEqual({k: tower[k] for k in ('group', 'name', 'ssh')}, {'group': 'Macs', 'name': 'tower', 'ssh': 'tower'})
        self.assertRegex(tower['id'], r'^[0-9a-f]{32}$')
        self.assertNotIn('laptop', [s.get('ssh') for s in self.servers()], 'this Mac is never listed')
        self.assertEqual(self.without_servers(self.settings.read_text()), self.without_servers(before.decode()),
                         'every byte outside [[servers]] is as it was')
        self.assertIn('[[servers]]\nid = "not a server"', self.settings.read_text(), 'the prompt is untouched')
        self.assertEqual(self.managed(), {desk_id: {'ssh': 'desk', 'adopted': True}, tower['id']: {'ssh': 'tower'}})

    @needs_muxy
    def test_adopts_by_address_when_no_host_key_is_known(self):
        tower_id = '70e470e470e470e470e470e470e470e4'
        self.write_settings({'id': tower_id, 'name': 'tower.local', 'ssh': f'{self.user}@tower.local'})
        self.env['FAKE_KNOWN_HOSTS'] = str(self.path / 'empty_known_hosts')
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 adopted', p.stdout)
        self.assertIn('2 no host key', p.stdout, 'Muxy cannot connect to either until a key is accepted')
        self.assertEqual(self.servers()[0], {'group': 'Macs', 'id': tower_id, 'name': 'tower', 'ssh': 'tower'})
        self.assertIn('`ssh desk` accepts one', self.log.read_text())

    @needs_muxy
    def test_this_mac_is_known_by_its_host_key_on_any_address(self):
        self.write_settings()
        self.env['MUXY_RECONCILE_SELF_ADDRESSES'] = '203.0.113.99'
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([s['ssh'] for s in self.servers()], ['desk', 'tower'])

    @needs_muxy
    def test_new_entries_go_where_muxy_writes_them_with_fresh_ids(self):
        before = self.write_settings()
        self.declare({'name': 'Desk', 'ssh': 'desk'}, {'name': 'tower', 'ssh': 'tower'},
                     {'name': 'devbox', 'ssh': 'devbox', 'ssh_command': 'orb ssh devbox'})
        self.env['FAKE_KNOWN_HOSTS'] = str(self.path / 'empty_known_hosts')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('3 added', p.stdout)
        self.assertIn('2 no host key', p.stdout, 'devbox logs in through its command, not known_hosts')
        text = self.settings.read_text()
        self.assertLess(text.index('[quick_terminal.shortcut]'), text.index('[[servers]]\ngroup'))
        self.assertLess(text.rindex('[[servers]]'), text.index('[window]'))
        ids = [s['id'] for s in self.servers()]
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(all(re.fullmatch(r'[0-9a-f]{32}', i) for i in ids), ids)
        self.assertEqual(self.servers()[2], {'group': 'Macs', 'id': ids[2], 'name': 'devbox',
                                             'ssh_command': 'orb ssh devbox'}, 'a command replaces the destination')
        self.assertEqual(self.without_servers(text), self.without_servers(before.decode()))

    @needs_muxy
    def test_keeps_entries_it_did_not_write_and_removes_its_own_when_undeclared(self):
        hand = {'id': 'c0ffee00c0ffee00c0ffee00c0ffee00', 'identity_file': '~/.ssh/devbox', 'name': 'devbox',
                'ssh': 'me@devbox'}
        self.write_settings(hand)
        hand_text = '[[servers]]\nid = "c0ffee00c0ffee00c0ffee00c0ffee00"\nidentity_file = "~/.ssh/devbox"\n'
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 not managed', p.stdout)
        self.assertEqual([s['name'] for s in self.servers()], ['devbox', 'Desk', 'tower'])

        self.declare({'name': 'Desk', 'ssh': 'desk'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 removed', p.stdout)
        self.assertEqual(self.servers()[0], hand)
        self.assertIn(hand_text, self.settings.read_text(), 'its table is byte for byte as it was')
        self.assertEqual([s['name'] for s in self.servers()], ['devbox', 'Desk'])

        (self.lists / 'personal.toml').unlink()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.servers(), [hand], 'with no lists, only the hand-added entry stays')

    @needs_muxy
    def test_an_entry_that_turns_out_to_be_this_mac_is_removed_unless_added_by_hand(self):
        laptop_id = '0123456789abcdef0123456789abcdef'
        for record, left in (({'ssh': 'laptop'}, ['desk', 'tower']),
                             ({'ssh': 'laptop', 'adopted': True}, ['laptop', 'desk', 'tower'])):
            with self.subTest(record=record):
                self.write_settings({'id': laptop_id, 'name': 'Laptop', 'ssh': 'laptop'})
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_text(json.dumps({'version': 1, 'profiles': {str(self.settings): {laptop_id: record}}}))
                self.declare_macs()
                p = self.run_tool()
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual([s['ssh'] for s in self.servers()], left)
                self.assertNotIn(laptop_id, self.managed())

    @needs_muxy
    def test_a_second_run_writes_nothing_and_never_calls_muxy(self):
        self.write_settings()
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        written, stat = self.settings.read_bytes(), self.settings.stat()
        self.env['DOTFILES_MUXY_APP'] = str(self.path / 'no-such.app')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, 'muxy-reconcile: in step: 2 unchanged, 1 this Mac\n')
        self.assertEqual((self.settings.read_bytes(), self.settings.stat().st_mtime_ns), (written, stat.st_mtime_ns))

    @needs_muxy
    def test_a_value_muxy_refuses_leaves_the_file_as_it_was(self):
        before = self.write_settings()
        self.declare({'name': 'x' * 300, 'ssh': 'desk'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('Muxy refuses the new servers', p.stderr)
        self.assertIn('enter a name of 1', p.stderr, "Muxy's own message")
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertFalse(self.state.exists())
        self.assertEqual(sorted(p.name for p in self.profile.iterdir()), ['settings.toml'], 'no temporary files left')

    @needs_muxy
    def test_a_file_muxy_already_refuses_is_left_alone(self):
        before = self.write_settings({'id': '9eedd63357b54359b76e762c6bc2775c', 'name': 'here', 'ssh': 'devbox'})
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('Muxy refuses the current', p.stderr)
        self.assertIn("this computer's server ID cannot be listed", p.stderr)
        self.assertEqual(self.settings.read_bytes(), before)

    @needs_muxy
    def test_a_save_during_the_run_wins(self):
        before = self.write_settings()
        self.declare_macs()
        self.env['FAKE_SSH_TOUCH'] = str(self.settings)
        p = self.run_tool()
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn('changed during this run', p.stderr)
        self.assertEqual(self.settings.read_bytes(), before + b'\n', 'the other save is kept, this run wrote nothing')
        self.assertFalse(self.state.exists())

    @needs_muxy
    def test_a_name_that_stops_resolving_keeps_its_entry(self):
        self.write_settings()
        self.declare({'name': 'gone', 'ssh': 'gone'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 unresolved', p.stdout)
        self.assertEqual(self.servers(), [], 'an unknown name might be this Mac, so it is not added')

        (self.path / 'hosts').write_text('gone 203.0.113.5\n')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        added, = self.servers()
        (self.path / 'hosts').write_text('gone nowhere.invalid\n')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.servers(), [added], 'its entry stays while the name does not resolve')

    def test_the_log_stays_under_its_bound(self):
        self.write_settings()
        self.env['MUXY_RECONCILE_LOG_MAX_BYTES'] = '1024'
        for _ in range(30):
            p = self.run_tool()
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        logs = sorted(p.name for p in self.log.parent.iterdir())
        self.assertEqual(logs, ['muxy-reconcile.log', 'muxy-reconcile.log.1'])
        self.assertLessEqual(sum((self.log.parent / n).stat().st_size for n in logs), 2 * 1024 + 512)

    def test_a_bad_list_stops_the_run_and_writes_nothing(self):
        before = self.write_settings()
        for text, message in (('[[server]]\nname = "a"\nssh = "-oProxyCommand=x"\n', 'must be one destination'),
                              ('[[server]]\nname = "a"\nssh = "a"\nport = 22\n', 'unknown keys: port'),
                              ('[[server]]\nname = "a"\n', 'ssh is required'),
                              ('group = 1\n', 'group must be a string')):
            with self.subTest(text=text):
                (self.lists / 'bad.toml').write_text(text)
                p = self.run_tool()
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn(message, p.stderr)
                self.assertEqual(self.settings.read_bytes(), before)

    @needs_muxy
    def test_an_excluded_server_is_left_out_and_its_entry_removed(self):
        self.write_settings()
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([s['ssh'] for s in self.servers()], ['desk', 'tower'])

        self.generate(mode='apply', exclude='personal/tower')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 removed, 1 unchanged, 1 this Mac, 1 excluded', p.stdout)
        self.assertEqual([s['ssh'] for s in self.servers()], ['desk'])
        self.assertIn('excluded: tower (personal/tower): muxy.exclude_servers leaves it out on this Mac',
                      self.log.read_text())

        self.generate(mode='apply')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([s['ssh'] for s in self.servers()], ['desk', 'tower'], 'back once no longer excluded')

    @needs_muxy
    def test_a_server_excluded_and_declared_again_locally_keeps_its_entry(self):
        self.write_settings()
        self.declare_macs()
        self.assertEqual(self.run_tool().returncode, 0)
        tower_id = self.servers()[1]['id']

        # This Mac's own name and group for one server of a shared list.
        self.generate(mode='apply', exclude='personal/tower')
        self.declare({'name': 'Build tower', 'ssh': 'tower'}, name='local', group='Here')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 updated', p.stdout)
        tower = next(s for s in self.servers() if s['ssh'] == 'tower')
        self.assertEqual(tower, {'group': 'Here', 'id': tower_id, 'name': 'Build tower', 'ssh': 'tower'},
                         'the same entry, so its tabs stay')

    def test_an_exclusion_that_matches_no_server_writes_nothing(self):
        for value, message in (('personal/towr', 'muxy.exclude_servers names personal/towr, which no list in'),
                               ('work/tower', 'muxy.exclude_servers names work/tower'),
                               ('tower', "'tower' is not <list>/<ssh>"),
                               ('personal/', "'personal/' is not <list>/<ssh>")):
            with self.subTest(value=value):
                before = self.write_settings()
                self.declare_macs()
                self.generate(mode='apply', exclude=value)
                p = self.run_tool()
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn(message, p.stderr)
                self.assertEqual(self.settings.read_bytes(), before, 'a typo never adds what it meant to leave out')
                self.assertFalse(self.state.exists())

    def test_the_settings_are_what_dotfiles_apply_generated_unless_a_flag_says_otherwise(self):
        self.generate(mode='apply', exclude='personal/desk')
        # A shell that loaded an older env.sh passes its values on.
        self.env.update(MUXY_RECONCILE_EXCLUDE='', MUXY_RECONCILE_MODE='apply')
        self.write_settings()
        self.declare({'name': 'Desk', 'ssh': 'desk'}, {'name': 'Laptop', 'ssh': 'laptop'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, 'muxy-reconcile: in step: 1 this Mac, 1 excluded\n',
                         'the desk is left out, so nothing needs writing and Muxy never runs')

        p = self.run_tool('--exclude-servers', 'personal/dsk')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('names personal/dsk', p.stderr)

        self.generate(mode='aply')
        p = self.run_tool()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("muxy.reconcile (MUXY_RECONCILE_MODE) is 'aply'; want one of report, apply", p.stderr)

    @needs_muxy
    def test_report_logs_the_change_and_writes_nothing(self):
        before = self.write_settings({'id': '5e1ec7ed5e1ec7ed5e1ec7ed5e1ec7ed', 'name': 'desk', 'ssh': 'desk.local',
                                      'identity_file': '~/.ssh/desk'})
        mtime = self.settings.stat().st_mtime_ns
        self.declare_macs()
        env_sh = Path(self.env['HOME']) / '.config/dotfiles/generated/env.sh'
        # The setting; an env.sh from before it; no env.sh at all: until apply generates it, report.
        for generated in ('report', None, 'no env.sh'):
            with self.subTest(generated=generated):
                self.generate(mode=generated)
                if generated == 'no env.sh':
                    env_sh.unlink()
                p = self.run_tool()
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertTrue(p.stdout.endswith('muxy-reconcile: report: would change: 1 added, 1 adopted, '
                                                  '1 this Mac (Muxy accepts it); nothing written, as muxy.reconcile '
                                                  'is report\n'), p.stdout)
                self.assertIn('+name = "Desk"', p.stdout)
                self.assertIn('-ssh = "desk.local"', p.stdout)
                self.assertEqual((self.settings.read_bytes(), self.settings.stat().st_mtime_ns), (before, mtime))
                self.assertFalse(self.state.exists(), 'no state written either')
                log = self.log.read_text()
                self.assertIn('diff: +name = "tower"', log, 'the log holds the diff')
                self.assertNotIn('wrote ', log)

        p = self.run_tool('--mode', 'apply')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('changed: 1 added, 1 adopted', p.stdout)

    @needs_muxy
    def test_an_adopted_entry_keeps_its_own_keys_and_is_released_not_removed(self):
        hand = {'id': '33333333333333333333333333333333', 'identity_file': '~/.ssh/desk', 'name': 'My desk',
                'password_login': False, 'ssh': 'desk.local'}
        self.write_settings(hand)
        self.declare({'name': 'Desk', 'ssh': 'desk'}, {'name': 'tower', 'ssh': 'tower'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        desk = {'group': 'Macs', 'id': hand['id'], 'identity_file': '~/.ssh/desk', 'name': 'Desk',
                'password_login': False, 'ssh': 'desk'}
        self.assertEqual(self.servers()[0], desk, 'only the keys a list sets are overwritten')
        self.assertEqual(self.managed()[hand['id']], {'ssh': 'desk', 'adopted': True})

        released = (f'released: Desk ({hand["id"]}): no longer declared, but it was added by hand, '
                    'so it stays as it is and is no longer managed')
        self.generate(mode='apply', exclude='personal/desk')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 released', p.stdout)
        self.assertEqual(self.servers()[0], desk, 'excluded: left as it is')
        self.assertNotIn(hand['id'], self.managed())
        self.assertIn(released, self.log.read_text())

        self.generate(mode='apply')
        self.assertIn('1 adopted', self.run_tool().stdout)
        self.declare({'name': 'tower', 'ssh': 'tower'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 released', p.stdout)
        self.assertEqual(self.servers()[0], desk, 'undeclared: left as it is')
        self.assertNotIn(hand['id'], self.managed())

    @needs_muxy
    def test_an_entry_muxy_paired_is_released_not_removed(self):
        self.write_settings()
        self.declare({'name': 'Desk', 'ssh': 'desk'}, {'name': 'tower', 'ssh': 'tower'})
        self.assertEqual(self.run_tool().returncode, 0)
        desk_id = self.servers()[0]['id']
        # Muxy pairs with the desk: a [servers.paired] table takes the place of its ssh.
        table = f'[[servers]]\ngroup = "Macs"\nid = "{desk_id}"\nname = "Desk"\n'
        text = self.settings.read_text()
        self.settings.write_text(text.replace(table + 'ssh = "desk"\n', table + (
            '\n[servers.paired]\nhosts = ["192.0.2.94"]\nport = 4433\n'
            f'fingerprint = "{"ab" * 32}"\ndevice = "{"01" * 16}"\n')))
        paired = self.settings.read_bytes()

        self.generate(mode='apply', exclude='personal/desk')
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('1 released', p.stdout)
        self.assertEqual(self.settings.read_bytes(), paired, 'left as it is')
        self.assertNotIn(desk_id, self.managed())
        self.assertIn(f'released: Desk ({desk_id}): no longer declared, but Muxy paired it', self.log.read_text())

    @needs_muxy
    def test_a_missing_list_directory_with_managed_entries_writes_nothing(self):
        self.write_settings()
        self.declare_macs()
        self.assertEqual(self.run_tool().returncode, 0)
        written = (self.settings.read_bytes(), self.state.read_bytes())

        shutil.rmtree(self.lists)
        p = self.run_tool()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(f'{self.lists} is missing, but {self.state} manages 2 entries', p.stderr)
        self.assertEqual((self.settings.read_bytes(), self.state.read_bytes()), written)

        # A list linked from a volume that is not mounted is as unreadable.
        self.lists.mkdir()
        (self.lists / 'personal.toml').symlink_to(self.path / 'unmounted/personal.toml')
        p = self.run_tool()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('personal.toml', p.stderr)
        self.assertEqual((self.settings.read_bytes(), self.state.read_bytes()), written)

    def test_a_state_file_it_did_not_write_stops_the_run(self):
        entry_id = '22222222222222222222222222222222'
        before = self.write_settings({'id': entry_id, 'name': 'x', 'ssh': 'desk'})
        self.declare({'name': 'Desk', 'ssh': 'desk'})
        self.state.parent.mkdir(parents=True)
        for records in ({entry_id: 'desk'}, {entry_id: {'ssh': 'desk', 'adopted': 'yes'}},
                        {entry_id: {'ssh': 'desk', 'port': 22}}, []):
            with self.subTest(records=records):
                self.state.write_text(json.dumps({'version': 1, 'profiles': {str(self.settings): records}}))
                p = self.run_tool()
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn('not muxy-reconcile records; delete it to start over', p.stderr)
                self.assertNotIn('Traceback', p.stderr)
                self.assertEqual(self.settings.read_bytes(), before)
        for owed in (str(self.settings), [1], {str(self.settings): True}):
            with self.subTest(reload_owed=owed):
                self.state.write_text(json.dumps({'version': 1, 'profiles': {}, 'reload_owed': owed}))
                p = self.run_tool()
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn('its reload_owed is not a list of settings files; delete it to start over', p.stderr)
                self.assertNotIn('Traceback', p.stderr)
                self.assertEqual(self.settings.read_bytes(), before)

    @needs_muxy
    def test_an_empty_inline_list_of_servers_becomes_tables(self):
        # Muxy saves an empty list of servers as `servers = []` among the root keys.
        self.settings.write_text(MUXY_SETTINGS.replace('{servers}', '').replace(
            'commands = []\n', 'commands = []\nservers = []\n'))
        self.declare({'name': 'Desk', 'ssh': 'desk'})
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([s['ssh'] for s in self.servers()], ['desk'])
        self.assertNotIn('servers = []', self.settings.read_text())

    def test_a_destination_declared_twice_is_refused(self):
        self.write_settings()
        self.declare({'name': 'Desk', 'ssh': 'desk'})
        self.declare({'name': 'Desk again', 'ssh': 'desk'}, name='work', group='Work')
        p = self.run_tool()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("ssh 'desk' is declared in both personal.toml and work.toml", p.stderr)

    def test_ssh_failing_for_a_declared_server_is_an_error(self):
        before = self.write_settings()
        self.declare_macs()
        self.env['FAKE_SSH_FAIL'] = 'tower'
        p = self.run_tool()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('ssh -G tower: ssh: tower: bad configuration', p.stderr)
        self.assertEqual(self.settings.read_bytes(), before)

    def test_without_muxy_a_needed_change_exits_unavailable(self):
        self.write_settings()
        self.declare_macs()
        self.env['DOTFILES_MUXY_APP'] = str(self.path / 'no-such.app')
        p = self.run_tool()
        self.assertEqual(p.returncode, 69, p.stdout + p.stderr)
        self.assertIn('install Muxy', p.stderr)

    def test_a_profile_muxy_has_not_created_is_left_for_later(self):
        self.declare_macs()
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('does not exist yet', p.stdout)
        self.assertFalse(self.settings.exists())

    @needs_muxy
    def test_the_wrapper_runs_the_apps_own_tool(self):
        p = subprocess.run([str(self.WRAPPER), '--version'], env=self.env, capture_output=True, text=True, timeout=20,
                           check=False)
        bundled = subprocess.run([str(MUXY_APP / 'Contents/MacOS/muxy'), '--version'],
                                 capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual((p.returncode, p.stdout), (0, bundled.stdout))

    def test_the_wrapper_prefers_a_per_user_app(self):
        home = self.path / 'home'
        tool = home / 'Applications/Muxy.app/Contents/MacOS/muxy'
        tool.parent.mkdir(parents=True)
        tool.write_text('#!/bin/sh\necho "per-user $*"\n')
        tool.chmod(0o755)
        env = dict(self.env, HOME=str(home))
        p = subprocess.run([str(self.WRAPPER), '--version'], env=env, capture_output=True, text=True, timeout=20,
                           check=False)
        self.assertEqual((p.returncode, p.stdout), (0, 'per-user --version\n'))
        env['DOTFILES_MUXY_APP'] = str(self.path / 'no-such.app')
        p = subprocess.run([str(self.WRAPPER), '--version'], env=env, capture_output=True, text=True, timeout=20,
                           check=False)
        self.assertEqual(p.returncode, 69, 'DOTFILES_MUXY_APP, when set, is the only app')

    def test_the_wrapper_names_a_missing_app(self):
        self.env['DOTFILES_MUXY_APP'] = str(self.path / 'no-such.app')
        p = subprocess.run([str(self.WRAPPER), '--version'], env=self.env, capture_output=True, text=True, timeout=20,
                           check=False)
        self.assertEqual(p.returncode, 69)
        self.assertIn('no-such.app/Contents/MacOS/muxy is missing', p.stderr)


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


if __name__ == '__main__':
    unittest.main()
