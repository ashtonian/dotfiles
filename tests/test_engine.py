"""The feature engine, built from this checkout: its commands, and the repository's own features applied."""
import fcntl
import json
import os
import plistlib
import pty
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

import tomllib

from tests.support import FEATURES, ROOT, Fixture, build_drive_exec, enabling

CLAUDE_PLUGINS = FEATURES / 'agents.claude.theme/plugins.json'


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
class PublicProfiles(unittest.TestCase):
    """A profile in this repository holds nothing about one machine: that is an overlay's or machine.toml's."""

    def test_no_profile_names_a_machine_or_one_of_its_paths(self):
        profiles = sorted((ROOT / 'profiles').glob('*.toml'))
        self.assertTrue(profiles)
        for profile in profiles:
            with self.subTest(profile=profile.name):
                body = profile.read_text()
                self.assertNotIn('/Volumes/', body, 'a volume path belongs to one machine')
                self.assertNotIn('mise.canary', body, 'the canary is one machine, named by its context')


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

    def converge(self, profiles, overlays=()):
        self.install_muxy()
        listed = ['--overlays', ','.join(overlays)] if overlays else []
        p = self.dotfiles('init', '--profiles', profiles, *listed)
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
                    '.claude/references/upstream-writing.md', '.claude/references/documentation.md'):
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
        for skill in ('domain-research', 'decision-brief', 'html-report', 'issue-ops'):
            with self.subTest(skill=skill):
                claude = self.home / '.claude/skills' / skill
                codex = self.home / '.codex/skills' / skill
                self.assertTrue((claude / 'SKILL.md').is_symlink(), 'linked file by file')
                self.assertTrue(codex.is_symlink(), 'one link to the folder')
                self.assertTrue((codex / 'SKILL.md').samefile(claude / 'SKILL.md'))
                self.assertTrue((codex / 'agents/openai.yaml').samefile(claude / 'agents/openai.yaml'))
        for skill in ('decision-brief', 'html-report'):
            for part in ('render.py', 'serve.py', 'page.css', 'page.js'):
                self.assertTrue((self.home / '.claude/skills' / skill / part).is_symlink(), f'{skill}: {part} comes with it')
        for part in ('labels.json', 'labels.py', 'issue.py', 'board.py'):
            self.assertTrue((self.home / '.claude/skills/issue-ops' / part).is_symlink(), f'{part} comes with it')
        for part in ('__init__.py', 'text.py', 'checks.py', 'parts.py', 'server.py', 'base.css'):
            self.assertTrue((self.home / '.claude/skills/html-report/reportkit' / part).is_symlink(),
                            f'{part}: both reports render with it')

    def test_an_overlays_host_profile_sets_the_paths_features_here_declare(self):
        overlays = self.path / 'overlays'
        profiles = overlays / 'site/profiles'
        profiles.mkdir(parents=True)
        (profiles / 'site.laptop.toml').write_text(
            '[settings]\n'
            '"paths.playwright_browsers" = "/Volumes/Cache/ms-playwright"\n'
            '"paths.go_extra_build_caches" = "/Volumes/Cache/go/build"\n'
            '"disk_hygiene.cache_drive" = "/Volumes/Cache"\n')
        self.env['DOTFILES_OVERLAY_DIR'] = str(overlays)
        self.converge('base,dev,desktop,site.laptop', overlays=('site',))
        env = (self.home / '.config/dotfiles/generated/env.sh').read_text()
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH='/Volumes/Cache/ms-playwright'", env)
        self.assertIn("GO_EXTRA_BUILD_CACHES='/Volumes/Cache/go/build'", env)
        if sys.platform == 'darwin':
            self.assertIn("DISK_HYGIENE_CACHE_DRIVE='/Volumes/Cache'", env)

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
