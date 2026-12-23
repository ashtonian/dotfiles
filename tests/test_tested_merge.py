import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / '.github/scripts/tested-merge.sh'

REPOSITORY = 'owner/dotfiles'
API = f'repos/{REPOSITORY}'
BEFORE = '1' * 40   # master before the push
HEAD = '2' * 40     # the pull request's head
PUSHED = '3' * 40   # the merge commit the push landed
TESTED = '4' * 40   # the merge commit the pull request run checked out
TREE = '5' * 40
OTHER = '6' * 40
RUN_ID = 101

COMMIT_PUSHED = f'{API}/git/commits/{PUSHED}'
COMMIT_TESTED = f'{API}/git/commits/{TESTED}'
RUNS = f'{API}/actions/workflows/ci.yml/runs?event=pull_request&head_sha={HEAD}&per_page=1'
JOBS = f'{API}/actions/runs/{RUN_ID}/jobs?filter=latest&per_page=100'

# gh api with --jq, answered from FAKE_GH_RESPONSES; a path missing from it
# fails the way gh does on an HTTP error, and a number is an exit status.
FAKE_GH = '''\
import json, os, subprocess, sys
args = sys.argv[1:]
path = args[1]
with open(os.environ['FAKE_GH_LOG'], 'a') as log:
    log.write(path + '\\n')
with open(os.environ['FAKE_GH_RESPONSES']) as f:
    responses = json.load(f)
if args[0] != 'api' or path not in responses:
    sys.stderr.write('gh: Not Found (HTTP 404)\\n')
    sys.exit(1)
if isinstance(responses[path], int):
    sys.exit(responses[path])
body = json.dumps(responses[path])
if '--jq' not in args:
    print(body)
    sys.exit(0)
query = args[args.index('--jq') + 1]
sys.exit(subprocess.run(['jq', '-rc', query], input=body, text=True).returncode)
'''


def commit(tree, parents):
    return {'sha': 'unused', 'tree': {'sha': tree}, 'parents': [{'sha': p} for p in parents]}


def job(name, conclusion='success'):
    return {'name': name, 'status': 'completed', 'conclusion': conclusion}


def covered():
    """The API as GitHub answers it after a covered merge."""
    run = {
        'id': RUN_ID,
        'html_url': f'https://github.com/{REPOSITORY}/actions/runs/{RUN_ID}',
        'event': 'pull_request',
        'head_sha': HEAD,
        'head_repository': {'full_name': REPOSITORY},
        'status': 'completed',
        'conclusion': 'success',
        'run_attempt': 1,
        'display_title': f'PR merge {TESTED}',
    }
    jobs = [job('merge', 'skipped'), job('engine (macos-latest)'), job('engine (ubuntu-latest)'),
            job('shell and sync (macos)'), job('Finder (macOS 27)')]
    return {
        COMMIT_PUSHED: commit(TREE, [BEFORE, HEAD]),
        RUNS: {'total_count': 1, 'workflow_runs': [run]},
        COMMIT_TESTED: commit(TREE, [BEFORE, HEAD]),
        JOBS: {'total_count': len(jobs), 'jobs': jobs},
    }


def run_of(api):
    return api[RUNS]['workflow_runs'][0]


def jobs_of(api):
    return api[JOBS]['jobs']


def set_run(**fields):
    return lambda api: run_of(api).update(fields)


def set_job(name, conclusion):
    def change(api):
        for j in jobs_of(api):
            if j['name'] == name:
                j['conclusion'] = conclusion
    return change


def drop(path):
    return lambda api: api.pop(path)


def put(path, value):
    return lambda api: api.__setitem__(path, value)


@unittest.skipUnless(shutil.which('jq'), 'tested-merge.sh needs jq')
class TestedMerge(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        stubs = self.dir / 'bin'
        stubs.mkdir()
        gh = stubs / 'gh'
        gh.write_text(f'#!{sys.executable}\n{FAKE_GH}')
        gh.chmod(0o755)
        # macOS has no timeout(1); the fake gh never hangs, so pass the call on.
        shim = stubs / 'timeout'
        shim.write_text('#!/bin/sh\nshift\nexec "$@"\n')
        shim.chmod(0o755)
        self.stubs = stubs

    def decide(self, api):
        responses = self.dir / 'responses.json'
        responses.write_text(json.dumps(api))
        output = self.dir / 'output'
        output.write_text('')
        calls = self.dir / 'calls'
        calls.write_text('')
        env = {
            'PATH': f'{self.stubs}{os.pathsep}{os.environ["PATH"]}',
            'GITHUB_REPOSITORY': REPOSITORY,
            'GITHUB_SHA': PUSHED,
            'GITHUB_WORKFLOW_REF': f'{REPOSITORY}/.github/workflows/ci.yml@refs/heads/master',
            'GITHUB_JOB': 'merge',
            'GITHUB_OUTPUT': str(output),
            'BEFORE': BEFORE,
            'GH_TOKEN': 'unused',
            'FAKE_GH_RESPONSES': str(responses),
            'FAKE_GH_LOG': str(calls),
        }
        # One stream, as the job log shows it.
        result = subprocess.run([SCRIPT], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout)
        return output.read_text(), result.stdout, calls.read_text().splitlines()

    def test_exact_tested_merge_is_covered(self):
        output, stdout, _ = self.decide(covered())
        self.assertEqual(output, 'covered=true\n')
        self.assertIn('::notice title=Reused pull request run::', stdout)
        self.assertIn(TESTED, stdout)

    def test_direct_push_never_consults_pull_request_runs(self):
        api = covered()
        api[COMMIT_PUSHED] = commit(TREE, [BEFORE])
        output, stdout, calls = self.decide(api)
        self.assertEqual(output, '')
        self.assertIn('not a merge whose first parent is the previous tip', stdout)
        self.assertEqual(calls, [COMMIT_PUSHED])

    def test_anything_else_runs_the_full_suite(self):
        cases = [
            ('pushed commit unreadable', drop(COMMIT_PUSHED), 'cannot read the pushed commit'),
            ('merge onto another commit', put(COMMIT_PUSHED, commit(TREE, [OTHER, HEAD])),
             'not a merge whose first parent'),
            ('parents swapped', put(COMMIT_PUSHED, commit(TREE, [HEAD, BEFORE])),
             'not a merge whose first parent'),
            ('octopus merge', put(COMMIT_PUSHED, commit(TREE, [BEFORE, HEAD, OTHER])),
             'not a merge whose first parent'),
            ('run list unreadable', drop(RUNS), 'cannot list the pull request runs'),
            ('run list timed out', put(RUNS, 124), 'timed out after 15s'),
            ('no pull request run', put(RUNS, {'total_count': 0, 'workflow_runs': []}),
             'no pull request run tested'),
            ('run from a fork', set_run(head_repository={'full_name': 'someone/dotfiles'}),
             'came from someone/dotfiles'),
            ('run for another head', set_run(head_sha=OTHER), f'ran for {OTHER}'),
            ('run failed', set_run(conclusion='failure'), 'is failure'),
            ('run still going', set_run(status='in_progress', conclusion=None), 'is in_progress'),
            ('run re-run', set_run(run_attempt=2), 're-run (attempt 2)'),
            ('title names no merge', set_run(display_title='Add a feature'),
             'does not name the merge commit'),
            ('title names a short sha', set_run(display_title=f'PR merge {TESTED[:12]}'),
             'does not name the merge commit'),
            ('tested merge unreadable', drop(COMMIT_TESTED), 'cannot read the tested merge'),
            ('tested merge has another tree', put(COMMIT_TESTED, commit(OTHER, [BEFORE, HEAD])),
             'differs from'),
            ('master moved after the run', put(COMMIT_TESTED, commit(TREE, [OTHER, HEAD])),
             'differs from'),
            ('job list unreadable', drop(JOBS), 'cannot list the jobs'),
            ('job list truncated', lambda api: api[JOBS].update(total_count=6),
             'incomplete or empty job list'),
            ('only this check listed', put(JOBS, {'total_count': 1, 'jobs': [job('merge', 'skipped')]}),
             'incomplete or empty job list'),
            ('Finder failed', set_job('Finder (macOS 27)', 'failure'),
             'Finder (macOS 27): failure'),
            ('shell job skipped', set_job('shell and sync (macos)', 'skipped'),
             'shell and sync (macos): skipped'),
            ('engine job cancelled', set_job('engine (ubuntu-latest)', 'cancelled'),
             'engine (ubuntu-latest): cancelled'),
        ]
        for name, change, reason in cases:
            with self.subTest(name):
                api = covered()
                change(api)
                output, stdout, _ = self.decide(api)
                self.assertEqual(output, '')
                self.assertIn('Running the full suite: ', stdout)
                self.assertIn(reason, stdout)


if __name__ == '__main__':
    unittest.main()
