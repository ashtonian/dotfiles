"""The shell features: the environment every shell shares, what an agent's shell gets, and cached init."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

import tomllib

from tests.support import DRIVE_ACCESS, FEATURES, ROOT, ZSH_DIR, Fixture, cached_eval_helper, current_bash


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
