"""The macOS features' scripts: the Local Network lists, drive access, aerials, Spotlight and Night Shift."""
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.support import DRIVE_ACCESS, FEATURES, ROOT, Fixture, build_drive_exec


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
