"""Trusted signers: the list a machine keeps, and what sync takes from a commit by who signed it."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.support import Fixture, SignedRepo, WholeSync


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
