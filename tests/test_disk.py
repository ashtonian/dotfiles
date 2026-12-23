"""What keeps a disk from filling: bin/go-cache-trim, bin/disk-hygiene and rotate_log."""
import os
import subprocess
import sys
import time
import unittest

from tests.support import ROOT, Fixture


@unittest.skipUnless(sys.platform == 'darwin', 'go-cache-trim uses BSD stat and find')
class GoCacheTrim(Fixture):
    """bin/go-cache-trim against fake caches whose entries carry the mtime of
    their last use; a fake go reports the first cache as GOCACHE."""

    README = ('This directory holds cached build artifacts from the Go build system.\n'
              'Run "go clean -cache" if the directory is getting too large.\n')
    KIB = 64

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.cache = self.make_cache('cache')
        self.cli('go', 'echo "$FAKE_GOCACHE"')
        self.env.update(HOME=str(self.home), FAKE_GOCACHE=str(self.cache), GO_CACHE_TRIM_HOURS='24')
        for name in ('GO_EXTRA_BUILD_CACHES', 'GO_CACHE_TRIM_MAX_GIB'):
            self.env.pop(name, None)

    def make_cache(self, name):
        cache = self.path / name
        (cache / 'fuzz').mkdir(parents=True)
        (cache / 'README').write_text(self.README)
        return cache

    def entry(self, cache, name, hours_since_use):
        """Writes an entry in hex directory 'ab' and returns its allocated bytes."""
        path = cache / 'ab' / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'\1' * self.KIB * 1024)
        used = time.time() - hours_since_use * 3600
        os.utime(path, (used, used))
        return path.stat().st_blocks * 512

    def cap(self, allocated_bytes):
        self.env['GO_CACHE_TRIM_MAX_GIB'] = f'{allocated_bytes / 2**30:.12f}'

    def entries(self, cache):
        return sorted(p.name for p in (cache / 'ab').iterdir())

    def run_trim(self, *args):
        return subprocess.run(['/bin/bash', str(ROOT / 'bin/go-cache-trim'), *args],
                              cwd=self.path, env=self.env, capture_output=True, text=True, timeout=20, check=False)

    def test_drops_unused_entries_then_least_recently_used_down_to_the_cap(self):
        size = self.entry(self.cache, 'unused', 30)
        for name, hours in (('lru-oldest', 10), ('lru-next', 5), ('recent', 1), ('new', 0)):
            self.entry(self.cache, name, hours)
        (self.cache / 'fuzz' / 'corpus').write_text('x')
        self.cap(2 * size + 4096)
        p = self.run_trim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(self.cache), ['new', 'recent'])
        self.assertTrue((self.cache / 'fuzz' / 'corpus').exists())
        self.assertTrue((self.cache / 'README').exists())
        self.assertIn('deleted 3 entries', p.stdout)
        self.assertIn('listed 1 unused for 24 h and 2 least recently used', p.stdout)

    def test_a_cache_reached_through_a_link_is_trimmed_where_it_is(self):
        """disk-hygiene moves a cache to another volume and leaves a link."""
        moved = self.make_cache('volume/go-build')
        size = self.entry(moved, 'unused', 30)
        for name, hours in (('lru', 5), ('recent', 1)):
            self.entry(moved, name, hours)
        link = self.home / 'go-build'
        link.symlink_to(moved)
        # The same directory under both names, and once more with a slash.
        self.env.update(FAKE_GOCACHE=str(link), GO_EXTRA_BUILD_CACHES=f'{moved}:{link}/')
        self.cap(size + 4096)
        p = self.run_trim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(moved), ['recent'])
        self.assertTrue(link.is_symlink(), 'the link stays')
        self.assertEqual(p.stdout.count('\n'), 1, 'one directory, trimmed once: ' + p.stdout)
        self.assertIn('deleted 2 entries', p.stdout)
        self.assertIn(f'from {link}: listed 1 unused for 24 h and 1 least recently used', p.stdout)

    def test_keeps_entries_used_in_the_last_two_hours_over_the_cap(self):
        size = self.entry(self.cache, 'older', 3)
        self.entry(self.cache, 'recent', 1)
        self.cap(size // 2)
        p = self.run_trim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(self.cache), ['recent'])
        self.assertIn('still over the cap, with entries used in the last 2 h', p.stdout)

    def test_dry_run_deletes_nothing(self):
        size = self.entry(self.cache, 'unused', 30)
        self.entry(self.cache, 'lru', 5)
        self.cap(size + 4096)
        p = self.run_trim('--dry-run')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.entries(self.cache), ['lru', 'unused'])
        self.assertIn('would delete 1 entries', p.stdout)

    def test_trims_extra_caches_and_refuses_a_directory_that_is_not_a_cache(self):
        extra = self.make_cache('extra')
        self.entry(extra, 'unused', 30)
        stranger = self.path / 'stranger'
        (stranger / 'ab').mkdir(parents=True)
        (stranger / 'ab' / 'keep').write_text('x')
        never_used = self.path / 'never-used'
        never_used.mkdir()
        self.env['GO_EXTRA_BUILD_CACHES'] = f'{stranger}:{extra}/:{self.cache}:{never_used}'
        p = self.run_trim()
        self.assertEqual(p.returncode, 1)
        self.assertIn(f'{stranger} is not a Go build cache', p.stderr)
        self.assertTrue((stranger / 'ab' / 'keep').exists())
        self.assertFalse((extra / 'ab' / 'unused').exists())
        self.assertIn(f'cache {never_used} empty', p.stdout)
        self.assertEqual(p.stdout.count(f'from {self.cache}:'), 1)

    def test_rejects_a_cap_that_is_not_a_positive_number_of_gib(self):
        for value in ('0', '-5', '400G', ''):
            self.env['GO_CACHE_TRIM_MAX_GIB'] = value
            with self.subTest(value=value):
                p = self.run_trim()
                if value == '':
                    self.assertEqual(p.returncode, 0, p.stderr)
                else:
                    self.assertEqual(p.returncode, 2)
                    self.assertIn('want a number of GiB above 0', p.stderr)


class DiskHygiene(Fixture):
    """bin/disk-hygiene deletes what nobody has used for its window."""

    OLD = time.time() - 30 * 86400
    SESSION = '0e351e5b-ab30-4b92-ba41-ef1112fdc582'
    OTHER = '7afe0905-7498-4687-ad48-608587873eb8'

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.tmp = self.path / 'tmp'
        self.volumes = self.path / 'Volumes'
        for d in (self.home / '.cache', self.tmp, self.volumes):
            d.mkdir(parents=True)
        self.env.update(HOME=str(self.home), DISK_HYGIENE_TMP=str(self.tmp),
                        DISK_HYGIENE_VOLUMES=str(self.volumes), XDG_STATE_HOME=str(self.path / 'state'),
                        CODEX_HOME=str(self.home / '.codex'))
        self.env.pop('DISK_HYGIENE_KEEP', None)
        self.env.pop('DISK_HYGIENE_TRANSCRIPT_DAYS', None)
        self.env.pop('DISK_HYGIENE_KEYED', None)
        self.env.pop('DISK_HYGIENE_CACHE_DRIVE', None)
        self.env.pop('DISK_HYGIENE_RELOCATE', None)

    def tree(self, root, files=('data',), age=None):
        """A directory holding FILES; with AGE, every entry was last used that long ago."""
        root.mkdir(parents=True, exist_ok=True)
        for name in files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text('x')
        if age is not None:
            for entry in sorted(root.rglob('*'), key=lambda e: -len(e.parts)) + [root]:
                os.utime(entry, (age, age), follow_symlinks=False)
        return root

    def run_hygiene(self, *args):
        return subprocess.run([str(ROOT / 'bin/disk-hygiene'), *args], env=self.env,
                              capture_output=True, text=True, timeout=60, check=False)

    def scratch(self, tmp, project, session):
        return tmp / f'claude-{os.getuid()}' / project / session

    def test_deletes_only_scratch_of_sessions_unused_for_the_window(self):
        stale = self.tree(self.scratch(self.tmp, '-Users-me', self.SESSION), ('tasks/a.output',), self.OLD)
        # A live session's markers are directories with nothing inside.
        live = self.scratch(self.tmp, '-Users-me', self.OTHER)
        for d in ('started', 'scratchpad'):
            (live / d).mkdir(parents=True)
        not_a_session = self.tree(self.scratch(self.tmp, '-Users-me', 'notes'), age=self.OLD)
        not_a_project = self.tree(self.scratch(self.tmp, 'bundled-skills', '2.1.325'), age=self.OLD)
        on_drive = self.tree(self.scratch(self.volumes / 'D/tmp', '-Volumes-D-w', self.SESSION), age=self.OLD)
        stale_pad = self.tree(self.scratch(self.tmp, 's', '085238855701'), ('scratchpad/render.yaml',), self.OLD)
        live_pad = self.tree(self.scratch(self.volumes / 'D/tmp', 's', '787038752657'), ('scratchpad/a.json',))
        not_a_pad = self.tree(self.scratch(self.tmp, 's', 'notes'), age=self.OLD)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(stale.exists())
        self.assertFalse(on_drive.exists())
        self.assertFalse(on_drive.parent.exists(), 'an emptied project directory stays behind')
        self.assertFalse(stale_pad.exists())
        for kept in (live, not_a_session, not_a_project, live_pad, not_a_pad):
            self.assertTrue(kept.exists(), kept)

    def rollout(self, rel, session, written, read=None):
        """A Codex transcript under CODEX_HOME/REL, last written at WRITTEN and read at READ."""
        f = self.home / '.codex' / rel / f'rollout-2026-01-02T03-04-05-{session}.jsonl'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('{}\n')
        os.utime(f, (read or written, written))
        return f

    def stub_codex(self, failing=''):
        """A codex whose `delete --force ID` removes ID's transcript, except FAILING's."""
        audit = self.path / 'codex-audit'
        self.cli('codex', f'printf "%s\\n" "$*" >> {audit}\n'
                          '[ "$1" = delete ] && [ "$2" = --force ] || exit 2\n'
                          f'[ "$3" = "{failing}" ] && exit 1\n'
                          'find "$CODEX_HOME" -name "rollout-*-$3.jsonl" -delete')
        return lambda: sorted(audit.read_text().splitlines()) if audit.exists() else []

    def test_codex_sessions_unwritten_for_the_window_are_deleted_through_codex(self):
        stale_ids = ('11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222',
                     '33333333-3333-4333-8333-333333333333')
        long_ago = time.time() - 120 * 86400
        stale = self.rollout('sessions/2026/01/02', stale_ids[0], long_ago)
        only_read = self.rollout('sessions/2026/01/03', stale_ids[1], long_ago, read=time.time())
        archived = self.rollout('archived_sessions', stale_ids[2], long_ago)
        fresh = self.rollout('sessions/2026/11/25', self.SESSION, time.time(), read=long_ago)
        within_window = self.rollout('sessions/2026/09/26', self.OTHER, time.time() - 60 * 86400)
        notes = self.home / '.codex/sessions/notes.txt'
        notes.write_text('x')
        os.utime(notes, (long_ago, long_ago))
        calls = self.stub_codex()

        p = self.run_hygiene('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(calls(), [], 'a dry run deletes nothing')
        self.assertEqual(p.stdout.count('would delete Codex session'), 3, p.stdout)

        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(calls(), sorted(f'delete --force {i}' for i in stale_ids))
        for gone in (stale, only_read, archived):
            self.assertFalse(gone.exists(), gone)
        self.assertFalse(stale.parent.exists(), 'the emptied date directory goes')
        for stays in (fresh, within_window, notes, self.home / '.codex/sessions'):
            self.assertTrue(stays.exists(), stays)

    def test_a_codex_session_codex_cannot_delete_fails_the_run(self):
        stuck = self.rollout('sessions/2026/01/02', self.OTHER, time.time() - 120 * 86400)
        self.stub_codex(failing=self.OTHER)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f'could not delete Codex session {self.OTHER}', p.stdout)
        self.assertTrue(stuck.exists())

    def test_caches_go_whole_or_a_key_at_a_time(self):
        cache = self.home / '.cache'
        unused = self.tree(cache / 'oldtool', ('a', 'deep/b'), self.OLD)
        in_use = self.tree(cache / 'livetool', ('old',), self.OLD)
        (in_use / 'fresh').write_text('x')
        old_key = self.tree(cache / 'repo-a/pr1-sync', age=self.OLD)
        new_key = self.tree(cache / 'repo-a/pr2-sync')
        generated = self.home / '.config/dotfiles/generated'
        generated.mkdir(parents=True)
        (generated / 'env.sh').write_text("export DISK_HYGIENE_KEYED='repo-a'\n")
        kept = self.tree(cache / 'models', age=self.OLD)
        target = self.tree(self.path / 'elsewhere', age=self.OLD)
        (cache / 'linked').symlink_to(target)
        on_drive = self.tree(self.volumes / 'D/cache/xdg/oldtool', age=self.OLD)
        self.env['DISK_HYGIENE_KEEP'] = 'models'
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for gone in (unused, old_key, on_drive):
            self.assertFalse(gone.exists(), gone)
        for stays in (in_use / 'old', new_key, kept, target / 'data', cache / 'linked'):
            self.assertTrue(stays.exists(), stays)

    def test_read_only_trees_are_removed(self):
        tool = self.tree(self.home / '.cache/tool', ('mod/example.com@v1/go.mod',), self.OLD)
        module = tool / 'mod/example.com@v1'
        (module / 'go.mod').chmod(0o444)
        module.chmod(0o555)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((self.home / '.cache/tool').exists())

    def test_an_entry_it_cannot_read_all_of_counts_as_used(self):
        tool = self.tree(self.home / '.cache/tool', ('private/data', 'other'), self.OLD)
        (tool / 'private').chmod(0)
        self.addCleanup((tool / 'private').chmod, 0o755)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((tool / 'other').exists())

    def test_file_caches_lose_only_their_unused_files(self):
        index = self.home / 'Library/Caches/goimports'
        self.tree(index, ('old.idx',), self.OLD)
        (index / 'new.idx').write_text('x')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(f.name for f in index.iterdir()), ['new.idx'])

    def cache_drive(self, relocate):
        """A mounted drive D named as the cache drive, relocating RELOCATE."""
        drive = self.volumes / 'D'
        drive.mkdir()
        self.env.update(DISK_HYGIENE_CACHE_DRIVE=str(drive), DISK_HYGIENE_RELOCATE=relocate)
        return drive

    def test_caches_move_to_the_cache_drive_and_their_internal_copies_go(self):
        drive = self.cache_drive('Library/Caches/gopls .cache/uv Library/Caches/staticcheck '
                                 'Library/Caches/absent .npm/_cacache=npm')
        caches = self.home / 'Library/Caches'
        gopls = self.tree(caches / 'gopls', ('index/a',))
        uv = self.tree(self.home / '.cache/uv', ('wheels/b',))
        elsewhere = self.tree(self.path / 'elsewhere')
        (caches / 'staticcheck').symlink_to(elsewhere)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for src, name in ((gopls, 'gopls'), (uv, 'uv')):
            with self.subTest(name):
                self.assertTrue(src.is_symlink(), src)
                self.assertEqual(os.readlink(src), str(drive / 'cache/xdg' / name))
                self.assertEqual(list((drive / 'cache/xdg' / name).iterdir()), [], 'a moved cache starts over')
                self.assertIn(f'moved cache {src} to {drive}/cache/xdg/{name}', p.stdout)
        self.assertEqual(os.readlink(caches / 'staticcheck'), str(elsewhere), 'a link it did not make stays')
        self.assertFalse(os.path.lexists(caches / 'absent'), 'a cache its tool never made is not linked')
        self.assertFalse((self.home / '.npm').exists())
        self.assertEqual(list(self.home.rglob('*.disk-hygiene-*')), [], 'the internal copy is deleted')

    def test_a_relocated_cache_pruned_whole_on_the_drive_gets_its_directory_back(self):
        drive = self.cache_drive('Library/Caches/gopls')
        target = self.tree(drive / 'cache/xdg/gopls', ('old',), self.OLD)
        (self.home / 'Library/Caches').mkdir(parents=True)
        (self.home / 'Library/Caches/gopls').symlink_to(target)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(target.is_dir(), 'a tool would find its link dangling')
        self.assertFalse((target / 'old').exists())
        self.assertIn(f'recreated {target}', p.stdout)

    def test_a_relocated_file_cache_still_loses_only_its_unused_files(self):
        drive = self.cache_drive('Library/Caches/goimports')
        target = self.tree(drive / 'cache/xdg/goimports', ('old.idx',), self.OLD)
        (target / 'new.idx').write_text('x')
        (self.home / 'Library/Caches').mkdir(parents=True)
        (self.home / 'Library/Caches/goimports').symlink_to(target)
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(f.name for f in target.iterdir()), ['new.idx'])

    def test_a_cache_a_running_process_has_open_waits(self):
        self.cache_drive('Library/Caches/index')
        index = self.tree(self.home / 'Library/Caches/index', ('db.sqlite',))
        holder = subprocess.Popen([sys.executable, '-c', 'import sys, time; f = open(sys.argv[1]); print("open", flush=True); time.sleep(60)',
                                   str(index / 'db.sqlite')], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), 'open')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(index.is_symlink())
        self.assertTrue((index / 'db.sqlite').exists())
        self.assertIn(f'cache {index} is open in a running process', p.stdout)

    def test_the_cache_drive_is_found_among_more_volumes_than_a_pipe_holds(self):
        drive = self.cache_drive('Library/Caches/gopls')
        # Enough names after D that the listing is still being written when
        # the search for D already has its answer.
        for n in range(300):
            (self.volumes / f'z{n:03}{"x" * 240}').mkdir()
        gopls = self.tree(self.home / 'Library/Caches/gopls', ('index/a',))
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('is not mounted', p.stdout)
        self.assertEqual(os.readlink(gopls), str(drive / 'cache/xdg/gopls'))

    def test_caches_stay_while_the_cache_drive_is_not_mounted(self):
        self.env.update(DISK_HYGIENE_CACHE_DRIVE=str(self.volumes / 'Gone'), DISK_HYGIENE_RELOCATE='Library/Caches/gopls')
        gopls = self.tree(self.home / 'Library/Caches/gopls')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(gopls.is_symlink())
        self.assertTrue((gopls / 'data').exists())
        self.assertIn('is not mounted', p.stdout)

    def test_dry_run_moves_no_cache(self):
        drive = self.cache_drive('Library/Caches/gopls')
        gopls = self.tree(self.home / 'Library/Caches/gopls')
        p = self.run_hygiene('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(gopls.is_symlink())
        self.assertFalse((drive / 'cache').exists())
        self.assertIn(f'would move cache {gopls} to {drive}/cache/xdg/gopls', p.stdout)

    def test_rejects_relocate_entries_outside_home(self):
        drive = self.cache_drive('/etc/x Library/../../up Library/Caches/ok=a/b')
        p = self.run_hygiene()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        for entry in ('/etc/x', 'Library/../../up', 'Library/Caches/ok=a/b'):
            self.assertIn(f'DISK_HYGIENE_RELOCATE entry {entry}: want', p.stdout)
        self.assertFalse((drive / 'cache').exists())

    def test_dry_run_changes_nothing(self):
        stale = self.tree(self.scratch(self.tmp, '-Users-me', self.SESSION), age=self.OLD)
        unused = self.tree(self.home / '.cache/oldtool', age=self.OLD)
        p = self.run_hygiene('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(stale.exists() and unused.exists())
        self.assertIn(f'would remove cache {unused}', p.stdout)

    def test_rejects_windows_that_are_not_whole_days(self):
        for value in ('0', '-1', '1.5', 'week'):
            with self.subTest(value=value):
                self.env['DISK_HYGIENE_CACHE_DAYS'] = value
                p = self.run_hygiene('--dry-run')
                self.assertEqual(p.returncode, 2)
                self.assertIn('DISK_HYGIENE_CACHE_DAYS', p.stderr)


class RotateLog(Fixture):
    """rotate_log moves an outgrown log aside and keeps the newest archives."""

    def test_rotates_past_the_limit_and_keeps_the_newest_archives(self):
        log = self.path / 'sync.log'
        for epoch in (1700000000, 1700000100, 1700000200):
            (self.path / f'sync.log.{epoch}.old').write_text('old')
        log.write_text('x' * 20)
        p = self.bash('rotate_log "$1" 10 2', str(log), source='lib_sh/rotate-log.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(log.exists())
        archives = sorted(f.name for f in self.path.glob('sync.log.*.old'))
        self.assertEqual(len(archives), 2)
        self.assertEqual(archives[0], 'sync.log.1700000200.old')

    def test_leaves_a_log_within_the_limit(self):
        log = self.path / 'sync.log'
        log.write_text('x' * 5)
        p = self.bash('rotate_log "$1" 10 2', str(log), source='lib_sh/rotate-log.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(log.read_text(), 'x' * 5)
