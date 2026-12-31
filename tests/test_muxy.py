"""muxy-reconcile against a real Muxy profile directory."""
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Final

import tomllib

from tests.support import FEATURES, Fixture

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


class MuxyAtThePrompt(Fixture):
    """The zsh function muxy, with open, pgrep and the command line tool stood in."""
    FRAGMENT = FEATURES / 'tool.muxy/zshrc.zsh'

    def setUp(self):
        super().setUp()
        self.calls = self.path / 'calls'
        self.env['MUXY_CALLS'] = str(self.calls)
        self.env.pop('SSH_CONNECTION', None)
        self.cli('open', 'echo "open $*" >>"$MUXY_CALLS"')
        self.cli('muxy', 'echo "muxy $*" >>"$MUXY_CALLS"; exit 7')
        self.cli('pgrep', 'exit 1')

    def muxy(self, *args):
        p = subprocess.run(['/bin/zsh', '-fc', f'source {self.FRAGMENT}; muxy "$@"', 'test', *args],
                           env=self.env, capture_output=True, text=True, timeout=20, check=False)
        return p, self.calls.read_text()

    def test_on_its_own_it_opens_the_app_with_motion(self):
        p, calls = self.muxy()
        self.assertEqual((p.returncode, p.stderr), (0, ''))
        self.assertEqual(calls, 'open -b com.muxy.app --args -reduceMotion 0\n')

    def test_arguments_go_to_the_command_line_tool(self):
        p, calls = self.muxy('ls', '--project', 'my app')
        self.assertEqual((p.returncode, calls), (7, 'muxy ls --project my app\n'))

    def test_over_ssh_it_is_the_command_line_tool(self):
        self.env['SSH_CONNECTION'] = '192.0.2.91 50000 192.0.2.94 22'
        p, calls = self.muxy()
        self.assertEqual((p.returncode, calls), (7, 'muxy \n'))

    def test_a_muxy_already_open_without_motion_is_named(self):
        self.cli('pgrep', 'exit 0')
        p, calls = self.muxy()
        self.assertEqual(p.returncode, 0)
        self.assertIn('quit it and run muxy again', p.stderr)
        self.assertEqual(calls, 'open -b com.muxy.app --args -reduceMotion 0\n')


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
