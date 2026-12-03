"""Exercise the two hook events against scratch checkouts and real Git refs."""
import concurrent.futures
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / 'features/agents.repo-guard/bin/repo-guard'


class RepoApproval(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.repo = self.home / 'repo'
        self.env = dict(os.environ, HOME=temp.name)
        self.env.pop('REPO_GUARD_LIST', None)
        lists = self.home / '.config/repo-guard/protected.d'
        lists.mkdir(parents=True)
        (lists / 'test.txt').write_text('example-owner/protected-repo chat\n')
        self.git('init', '-q', self.repo)
        self.git('-C', self.repo, 'remote', 'add', 'origin', 'https://github.com/example-owner/protected-repo.git')

    def git(self, *args):
        return subprocess.check_output(['git', *args], env=self.env, text=True).strip()

    def invoke(self, event, *, command=None, prompt=None, session='one', cwd=None, **fields):
        data = dict(hook_event_name=event, session_id=session, cwd=str(cwd or self.repo), **fields)
        if command is not None:
            data.update(tool_name='Bash', tool_input={'command': command})
        if prompt is not None:
            data['prompt'] = prompt
        p = subprocess.run(['bash', GUARD], input=json.dumps(data), capture_output=True, text=True,
                           env=self.env, cwd=self.repo, timeout=5, check=True)
        return json.loads(p.stdout)['hookSpecificOutput'] if p.stdout else {}

    def blocked(self, command, **fields):
        result = self.invoke('PreToolUse', command=command, **fields)
        self.assertEqual('deny', result['permissionDecision'])
        request = re.search(r'repo-guard approve [0-9a-f]{32}', result['permissionDecisionReason'])
        self.assertIsNotNone(request, result)
        return request[0]

    def test_approved_push_reaches_only_local_destination(self):
        target = self.home / 'destination.git'
        self.git('clone', '--bare', '--shared', '-q', ROOT, target)
        self.git('-C', self.repo, 'remote', 'add', 'destination', target)
        self.git('-C', self.repo, 'fetch', '-q', '--depth=1', ROOT, 'HEAD')
        cmd = 'git push destination FETCH_HEAD:refs/heads/review'
        prompt = self.blocked(cmd)
        self.assertEqual('', self.git('--git-dir', target, 'for-each-ref', 'refs/heads/review'))
        self.invoke('UserPromptSubmit', prompt=prompt)
        self.assertEqual({}, self.invoke('PreToolUse', command=cmd))
        pushed = subprocess.run(cmd.split(), cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(0, pushed.returncode, pushed.stderr)
        self.assertEqual(self.git('-C', self.repo, 'rev-parse', 'FETCH_HEAD'),
                         self.git('--git-dir', target, 'rev-parse', 'refs/heads/review'))
        self.assertNotEqual(prompt, self.blocked(cmd))

    def test_exact_prompt_and_scope(self):
        cmd = 'git push origin topic'
        prompt = self.blocked(cmd, turn_id='first')
        for message, identity in [('please ' + prompt, {}), ('do it', {}), (prompt, {'session': 'other'}),
                                  (prompt, {'agent_id': 'child'})]:
            self.invoke('UserPromptSubmit', prompt=message, turn_id='second', **identity)
            self.assertEqual(prompt, self.blocked(cmd, turn_id='second'))
        self.invoke('UserPromptSubmit', prompt=prompt)  # Other harness with the same session id.
        self.assertEqual(prompt, self.blocked(cmd, turn_id='second'))
        self.invoke('UserPromptSubmit', prompt=prompt, turn_id='second')
        self.blocked('git push origin main', turn_id='second')
        self.blocked(cmd, turn_id='second', session='other')
        other = self.repo / 'sub'
        other.mkdir()
        self.blocked(cmd, cwd=other, turn_id='second')
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.invoke('PreToolUse', command=cmd, turn_id='second'), range(2)))
        self.assertEqual(1, results.count({}))
        self.assertEqual(1, sum(result.get('permissionDecision') == 'deny' for result in results))

    def test_expiry_replay_and_eviction(self):
        cmd = 'git push origin topic'
        prompt = self.blocked(cmd)
        self.invoke('UserPromptSubmit', prompt=prompt)
        with closing(sqlite3.connect(self.home / '.cache/repo-guard/requests.sqlite3')) as db, db:
            db.execute('UPDATE requests SET expires=0')
        fresh = self.blocked(cmd)
        self.assertNotEqual(prompt, fresh)
        self.invoke('UserPromptSubmit', prompt=prompt)
        self.assertEqual(fresh, self.blocked(cmd))
        # An evicted pending request must also require a new approval.
        with closing(sqlite3.connect(self.home / '.cache/repo-guard/requests.sqlite3')) as db, db:
            db.executemany('INSERT INTO requests(scope,session,id,expires) VALUES (?, ?, ?, ?)',
                           [(str(i), 'fixture', str(i), 4102444800) for i in range(255)])
        self.blocked('git push origin another')
        self.invoke('UserPromptSubmit', prompt=fresh)
        self.assertNotEqual(fresh, self.blocked(cmd))
        with closing(sqlite3.connect(self.home / '.cache/repo-guard/requests.sqlite3')) as db, db:
            self.assertEqual(256, db.execute('SELECT count(*) FROM requests').fetchone()[0])

    def test_regular_prompt_and_read_allocate_no_state(self):
        self.assertEqual({}, self.invoke('UserPromptSubmit', prompt='show repository status'))
        self.assertEqual({}, self.invoke('PreToolUse', command='git status'))
        self.assertFalse((self.home / '.cache/repo-guard').exists())

    def test_hard_deny_in_any_list_precedes_granted_retry(self):
        cmd = 'git push origin topic'
        prompt = self.blocked(cmd)
        self.invoke('UserPromptSubmit', prompt=prompt)
        strict = self.home / '.config/repo-guard/protected.d/strict.txt'
        strict.write_text('Example-Owner/Protected-Repo\n')
        result = self.invoke('PreToolUse', command=cmd)
        self.assertEqual('deny', result['permissionDecision'])
        self.assertNotIn('repo-guard approve', result['permissionDecisionReason'])
