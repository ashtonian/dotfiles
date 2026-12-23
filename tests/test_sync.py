"""sync.sh: its lock, and each step it runs."""
import json
import os
import pty
import select
import shutil
import signal
import subprocess
import time
import unittest
from pathlib import Path

from tests.support import ROOT, Fixture, copy_engine_sources, go_caches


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
