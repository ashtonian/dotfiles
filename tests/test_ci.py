"""CI's own tools: the lint driver, the suite runner and the workflow's pins."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINT = ROOT / '.github/scripts/lint.py'
RUN_SUITE = ROOT / '.github/scripts/run-suite.py'
WORKFLOWS = ROOT / '.github/workflows'

LINTERS = ('shellcheck', 'zsh', 'ruff', 'actionlint')

CLEAN = {
    'tool.sh': '#!/bin/sh\necho "$1"\n',
    'prompt.zsh': 'print -r -- ${(q)1}\n',
    'report.py': 'import os\n\nprint(os.getcwd())\n',
    '.github/workflows/ci.yml': 'on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: "true"\n',
}

# One finding of each kind: the file, and what its linter says about it.
SEEDED = {
    'shell': ('tool.sh', '#!/bin/sh\necho $1\n', 'SC2086'),
    'zsh': ('prompt.zsh', 'if then\n', 'parse error'),
    'python': ('report.py', 'import os\n', 'F401'),
    'workflows': ('.github/workflows/ci.yml', 'on: push\njobs:\n  a:\n    steps:\n      - run: "true"\n', 'runs-on'),
}


class Checkout(unittest.TestCase):
    """A git checkout of the test's own for a script to run in."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        self.env = os.environ.copy()
        # Never the developer's Git config or hooks.
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        self.git('init', '-q')

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.repo, env=self.env, check=True, capture_output=True, timeout=30)

    def track(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            self.git('add', name)

    def run_script(self, script, *args, cwd=None):
        return subprocess.run([sys.executable, '-B', str(script), *args], cwd=cwd or self.repo, env=self.env,
                              capture_output=True, text=True, timeout=120, check=False)


class Lint(Checkout):
    def setUp(self):
        super().setUp()
        missing = [linter for linter in LINTERS if not shutil.which(linter)]
        if missing:
            self.skipTest('the pinned linters required (.github/scripts/install-linters.sh)')

    def lint(self, *kinds):
        return self.run_script(LINT, *kinds)

    def test_a_clean_tree_passes(self):
        self.track(CLEAN)
        p = self.lint()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for kind in ('shell', 'zsh', 'python', 'workflows'):
            self.assertIn(f'lint: {kind}: 1 file clean', p.stdout)

    def test_a_finding_of_each_kind_fails_the_run(self):
        for kind, (name, text, finding) in SEEDED.items():
            with self.subTest(kind=kind):
                files = dict(CLEAN)
                files[name] = text
                self.track(files)
                p = self.lint()
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn(finding, p.stdout + p.stderr)
                self.assertIn(f'lint: findings in: {kind}\n', p.stderr)

    def test_lints_only_the_kinds_it_is_asked_for(self):
        files = dict(CLEAN)
        name, text, _ = SEEDED['shell']
        files[name] = text
        self.track(files)
        p = self.lint('zsh', 'python')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('shell', p.stdout)
        p = self.lint('shell')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def test_a_first_line_names_the_linter_and_an_extension_is_the_fallback(self):
        self.track({
            # zsh under a .sh name: shellcheck would refuse its syntax.
            'config.sh': '#!/usr/bin/env zsh\nprint -r -- ${(q)1}\n',
            # A Python script that uv runs, with nothing after its name.
            'bin/onboard': '#!/usr/bin/env -S uv run --quiet --script\nimport os\n',
            # A library the scripts source: no first line, so its extension.
            'lib/helpers.sh': '# shellcheck shell=bash\necho $1\n',
            'notes.txt': 'if then\n',
        })
        p = self.lint('zsh')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('lint: zsh: 1 file clean', p.stdout)
        p = self.lint('python')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('bin/onboard', p.stdout)
        self.assertIn('F401', p.stdout)
        p = self.lint('shell')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('lib/helpers.sh', p.stdout)
        self.assertNotIn('config.sh', p.stdout)

    def test_a_link_is_not_linted_in_place_of_its_file(self):
        self.track(CLEAN)
        (self.repo / 'untracked').write_text('#!/bin/sh\necho $1\n')
        (self.repo / 'link.sh').symlink_to('untracked')
        self.git('add', 'link.sh')
        p = self.lint('shell')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('lint: shell: 1 file clean', p.stdout)


class LintWithoutItsTools(Checkout):
    def test_a_missing_linter_is_not_a_pass(self):
        self.track(CLEAN)
        only_git = Path(self.temp.name) / 'bin'
        only_git.mkdir()
        (only_git / 'git').symlink_to(shutil.which('git'))
        self.env['PATH'] = str(only_git)
        p = self.run_script(LINT, 'shell')
        self.assertEqual(p.returncode, 69, p.stdout + p.stderr)
        self.assertEqual(p.stderr, 'lint: shellcheck is not installed; see install-linters.sh\n')

    def test_outside_a_checkout_it_lints_nothing_and_says_so(self):
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        p = self.run_script(LINT, cwd=outside)
        self.assertEqual(p.returncode, 69, p.stdout + p.stderr)
        self.assertIn('lint: git ls-files: ', p.stderr)

    def test_an_unknown_kind_is_a_usage_error(self):
        p = self.run_script(LINT, 'go')
        self.assertEqual(p.returncode, 64, p.stdout + p.stderr)
        self.assertEqual(p.stderr, "lint: unknown kind 'go'; the kinds are shell, zsh, python, workflows\n")


SAMPLE_TESTS = '''\
import os
import unittest

from tests.sample_support import WIDGET


class Sample(unittest.TestCase):
    def test_passes(self):
        self.assertEqual(WIDGET, 'widget')

    def test_needs_a_widget(self):
        self.skipTest('widget required')

    def test_fails_on_request(self):
        self.assertNotIn('SAMPLE_FAILS', os.environ)
'''


class RunSuite(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'tests').mkdir()
        (self.root / 'tests/__init__.py').write_text('')
        # What a suite's files share, imported as the suite's own do.
        (self.root / 'tests/sample_support.py').write_text("WIDGET = 'widget'\n")
        (self.root / 'tests/test_sample.py').write_text(SAMPLE_TESTS)
        self.env = os.environ.copy()
        self.env.pop('SAMPLE_FAILS', None)

    def run_suite(self, *args):
        return subprocess.run([sys.executable, '-B', str(RUN_SUITE), *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=120, check=False)

    def test_a_skip_nobody_allowed_fails_the_run(self):
        p = self.run_suite()
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('run-suite: 1 skipped, not allowed: widget required\n', p.stderr)
        self.assertIn('run-suite: install what those tests need, or allow each skip with --allow-skip\n', p.stderr)

    def test_an_allowed_skip_passes(self):
        p = self.run_suite('--allow-skip', '^widget required$')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('run-suite: 1 skipped, allowed: widget required\n', p.stderr)
        self.assertIn('Ran 3 tests', p.stderr)

    def test_a_test_file_that_cannot_be_loaded_fails_the_run(self):
        (self.root / 'tests/test_broken.py').write_text('from tests.absent import NOTHING\n')
        p = self.run_suite('--allow-skip', 'widget')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("No module named 'tests.absent'", p.stderr)

    def test_allowing_one_skip_does_not_allow_another(self):
        p = self.run_suite('--allow-skip', '^gadget required$')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('run-suite: 1 skipped, not allowed: widget required\n', p.stderr)

    def test_a_failing_test_fails_the_run_whatever_is_allowed(self):
        self.env['SAMPLE_FAILS'] = '1'
        p = self.run_suite('--allow-skip', 'widget')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('FAILED (failures=1, skipped=1)', p.stderr)

    def test_a_pattern_that_loads_no_test_is_not_a_pass(self):
        p = self.run_suite('-p', 'test_absent.py')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('run-suite: tests holds no test matching test_absent.py\n', p.stderr)

    def test_an_allowance_that_is_no_pattern_is_a_usage_error(self):
        p = self.run_suite('--allow-skip', '(')
        self.assertEqual(p.returncode, 64, p.stderr)
        self.assertIn("run-suite: argument --allow-skip: '(' is not a regular expression", p.stderr)


# `uses: owner/repo[/path]@<40 hex digits> # v1.2.3`
PINNED_ACTION = re.compile(r'^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$')


class Workflows(unittest.TestCase):
    def workflows(self):
        found = sorted(WORKFLOWS.glob('*.yml'))
        self.assertTrue(found, f'{WORKFLOWS} holds no workflow')
        return found

    def test_every_action_is_pinned_to_a_commit_with_its_version_beside_it(self):
        used = []
        for workflow in self.workflows():
            for line in workflow.read_text().splitlines():
                step = line.strip()
                step = step.removeprefix('- ')
                if step.startswith('uses: '):
                    used.append((workflow.name, step[len('uses: '):]))
        self.assertTrue(used, 'no workflow uses an action')
        for name, action in used:
            with self.subTest(workflow=name, action=action):
                self.assertRegex(action, PINNED_ACTION)

    def test_every_job_has_a_timeout(self):
        jobs = {}
        for workflow in self.workflows():
            job = None
            in_jobs = False
            for line in workflow.read_text().splitlines():
                if not line.startswith(' '):
                    in_jobs = line.rstrip() == 'jobs:'
                    continue
                if not in_jobs:
                    continue
                named = re.fullmatch(r'  ([\w-]+):', line.rstrip())
                if named:
                    job = (workflow.name, named.group(1))
                    jobs[job] = False
                elif job and re.fullmatch(r'    timeout-minutes: [1-9]\d*', line.rstrip()):
                    jobs[job] = True
        self.assertTrue(jobs, 'no workflow has a job')
        for (name, job), bounded in jobs.items():
            with self.subTest(workflow=name, job=job):
                self.assertTrue(bounded, 'no timeout-minutes')


if __name__ == '__main__':
    unittest.main()
