"""The agent features: launchers, rules, delegation, the status line and the MCP servers."""
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import unittest

import tomllib

from tests.support import FEATURES, ROOT, Fixture, current_bash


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
