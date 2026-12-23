"""bin/stable-exec and bin/unquarantine on a cask's releases."""
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests.support import ROOT, CaskFlags, Fixture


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
