"""What the test files share: where the checkout is, the fixture every test starts from,
and the repositories, engine sources and stand-ins more than one of them builds on.
"""
import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from typing import Final

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ROOT / 'features'
ZSH_DIR = FEATURES / 'shell.zsh/home/.config/zsh'
SKILLS = FEATURES / 'agents.skills/home/.claude/skills'


def skill_module(skill, name):
    """A shared skill's script, loaded under a name of its own: every report's folder has a render.py."""
    spec = importlib.util.spec_from_file_location(f'{skill.replace("-", "_")}_{name}', SKILLS / skill / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Balance(HTMLParser):
    """Collects a page's text and fails on a tag closed out of order."""

    VOID: Final = frozenset(('meta', 'br', 'hr', 'img', 'input', 'link'))

    def __init__(self):
        super().__init__()
        self.open, self.text, self.errors = [], [], []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            self.errors.append(tag)

    def handle_data(self, data):
        self.text.append(data)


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


def current_bash():
    """A bash 4 or later the .zshenv hand-off would pick, or None."""
    for candidate in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', '/usr/bin/bash'):
        if Path(candidate).exists() and subprocess.run(
                [candidate, '-c', '(( BASH_VERSINFO[0] >= 4 ))'], check=False).returncode == 0:
            return candidate
    return None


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
