"""sync.sh on real repositories: what it publishes, what it receives, and what a merge must pass first."""
import json
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests.support import (
    ENGINE_SOURCES,
    ROOT,
    ReceivingRepo,
    SignedRepo,
    WholeSync,
    age,
    copy_engine_sources,
    enabling,
    feature,
    go_caches,
)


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
