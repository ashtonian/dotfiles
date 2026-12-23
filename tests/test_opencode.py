"""agents.opencode: the server's wrapper, the homelab plugin and the delegate plugin, loaded by Bun."""
import json
import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path

from tests.support import FEATURES, ROOT, Fixture


class OpencodeHomelab(Fixture):
    @unittest.skipUnless(shutil.which('bun'), 'Bun required for OpenCode plugins')
    def test_credentials_stay_with_the_enrolled_gateway(self):
        settings = self.path / '.local/share/opencode/homelab'
        settings.mkdir(parents=True)
        (settings / 'base-url').write_text('http://opencode.local/v1\n')
        plugin = FEATURES / 'agents.opencode/home/.config/opencode/plugins/homelab.ts'
        script = """
import { Homelab } from 'PLUGIN'
import { strict as assert } from 'node:assert'
import { writeFile } from 'node:fs/promises'
const hook = await Homelab()
async function provider(options) {
  const config = {provider: {homelab: {options, models: {local: {}}}}}
  await hook.config(config)
  return config.provider.homelab
}
assert.equal(await provider({}), undefined)
await writeFile(process.env.HOME + '/.local/share/opencode/homelab/litellm.key', 'opencode-key\\n')
const enrolled = await provider({headerTimeout: 42})
assert.deepEqual(enrolled.options, {headerTimeout: 42, baseURL: 'http://opencode.local/v1', apiKey: 'opencode-key'})
assert.ok(enrolled.models.local)
assert.equal(await provider({baseURL: 'https://other.invalid'}), undefined)
const custom = {baseURL: 'https://other.invalid', apiKey: 'other-key'}
assert.deepEqual((await provider(custom)).options, custom)
""".replace('PLUGIN', plugin.as_posix())
        subprocess.run(['bun', '-e', script], cwd=self.path, env=dict(self.env, HOME=str(self.path)),
                       check=True, timeout=15)


class OpencodeServer(Fixture):
    """bin/opencode-server, run beside a stub stable-exec that prints its
    arguments and the password it was given."""

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.password = self.home / '.local/share/opencode/homelab/server-password'
        self.password.parent.mkdir(parents=True)
        self.password.write_text('fixture\n')
        self.password.chmod(0o600)
        bin_dir = self.path / 'server-bin'
        bin_dir.mkdir()
        shutil.copy(ROOT / 'bin/opencode-server', bin_dir)
        (bin_dir / 'stable-exec').write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@"\nprintf "password=[%s]\\n" "$OPENCODE_SERVER_PASSWORD"\n')
        (bin_dir / 'stable-exec').chmod(0o755)
        self.server = bin_dir / 'opencode-server'

    def start(self, **overrides):
        env = dict(self.env, HOME=str(self.home))
        env.pop('OPENCODE_HOSTNAME', None)
        env.update(overrides)
        return subprocess.run(['/bin/zsh', '-f', str(self.server)], cwd=self.path, env=env,
                              capture_output=True, text=True, timeout=20, check=False)

    def run_server(self, **overrides):
        p = self.start(**overrides)
        self.assertEqual(p.returncode, 0, p.stderr)
        args = p.stdout.split()
        return args[args.index('--hostname') + 1]

    def test_listens_on_loopback_unless_told_otherwise(self):
        self.assertEqual(self.run_server(), '127.0.0.1')
        self.assertEqual(self.run_server(OPENCODE_HOSTNAME='192.0.2.10'), '192.0.2.10')

    def test_starts_with_the_password_its_owner_alone_can_read(self):
        self.password.write_text('s3cret words\n\n')
        p = self.start(OPENCODE_SERVER_PASSWORD='inherited')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('password=[s3cret words]\n', p.stdout, 'the file\'s value, without its trailing newlines')
        self.password.chmod(0o400)
        self.assertEqual(self.start().returncode, 0)

    def test_does_not_start_without_a_password_only_its_owner_reads(self):
        """OpenCode given an empty password serves without authentication."""
        def missing():
            self.password.unlink()

        def unreadable():
            self.password.chmod(0o000)

        cases = (('a missing file', missing, 'is missing'),
                 ('an unreadable file', unreadable, 'cannot be read'),
                 ('an empty file', lambda: self.password.write_text(''), 'holds no password'),
                 ('a file of newlines', lambda: self.password.write_text('\n\n'), 'holds no password'),
                 ('a file of blanks', lambda: self.password.write_text(' \t\n'), 'holds no password'),
                 ('a file its group reads', lambda: self.password.chmod(0o640),
                  f'is open to group or others (mode 640); run: chmod 600 {self.password}'),
                 ('a file others read', lambda: self.password.chmod(0o644),
                  f'is open to group or others (mode 644); run: chmod 600 {self.password}'),
                 ('a directory', lambda: (self.password.unlink(), self.password.mkdir()), 'is missing'))
        for name, arrange, reason in cases:
            with self.subTest(name):
                # A new file each time: the one before may be unreadable or a directory.
                if self.password.is_dir():
                    self.password.rmdir()
                self.password.unlink(missing_ok=True)
                self.password.write_text('fixture\n')
                self.password.chmod(0o600)
                arrange()
                if name == 'an unreadable file' and os.access(self.password, os.R_OK):
                    self.skipTest('this user reads every file')
                p = self.start()
                self.assertEqual((p.returncode, p.stdout), (78, ''), p.stderr)
                self.assertEqual(p.stderr, f'opencode-server: not starting: {self.password} {reason}; '
                                 'see features/agents.opencode/README.md\n')


# Where OpenCode installed the plugin's dependencies: its config directory on a
# machine that runs it, or DOTFILES_TEST_OPENCODE_DEPS (a directory holding
# node_modules/@opencode-ai/plugin).
OPENCODE_DEPS = Path(os.environ.get('DOTFILES_TEST_OPENCODE_DEPS', Path.home() / '.config/opencode'))


class DelegatePlugin(Fixture):
    """The delegate plugin as apply installs it: linked into a config directory
    that holds OpenCode's node_modules, and loaded by Bun."""

    def setUp(self):
        super().setUp()
        if not shutil.which('bun'):
            self.skipTest('Bun required')
        if not (OPENCODE_DEPS / 'node_modules/@opencode-ai/plugin').is_dir():
            self.skipTest('OpenCode plugin dependencies required')
        config = self.path / 'opencode'
        (config / 'plugins').mkdir(parents=True)
        (config / 'node_modules').symlink_to(OPENCODE_DEPS / 'node_modules')
        (config / 'plugins/delegate.ts').symlink_to(FEATURES / 'agents.opencode/home/.config/opencode/plugins/delegate.ts')
        self.state = self.path / 'jobs-state'
        self.env.update(DELEGATE_STATE_DIR=str(self.state), DELEGATE_PLUGIN=str(config / 'plugins/delegate.ts'))
        for name in ('DELEGATE_MAX_RUNNING', 'DELEGATE_RETENTION_DAYS', 'DELEGATE_MAX_JOBS', 'DELEGATE_PRUNE_MS',
                     'DELEGATE_NOTICE_TIMEOUT_MS', 'DELEGATE_NOTICE_ATTEMPTS', 'DELEGATE_RESULT_CHARS'):
            self.env.pop(name, None)


class Delegate(DelegatePlugin):
    def worker_args(self, access):
        self.env['DELEGATE_POLL_MS'] = '60000'
        worker = self.bin / 'fake-claude'
        worker.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
pathlib.Path(os.environ['DELEGATE_JOB_DIR'], 'argv.json').write_text(json.dumps(sys.argv[1:]))
print(json.dumps({'type':'result','session_id':'fixture-session','result':'fixture complete','is_error':False}))
''')
        worker.chmod(0o755)
        self.env['DELEGATE_CLAUDE_BIN'] = str(worker)
        # Read jobs must never ask for write approval; write jobs are approved.
        ask = 'async()=>{throw Error("unexpected write approval")}' if access == 'read' else 'async()=>({})'
        harness = self.path / 'delegate.ts'
        harness.write_text('''
const {DelegatePlugin} = await import(process.env.DELEGATE_PLUGIN);
const {existsSync, readFileSync} = await import('node:fs');
const {join} = await import('node:path');
const hooks = await DelegatePlugin({client:{app:{log:async()=>({})},session:{promptAsync:async()=>({})}}});
const context = {sessionID:'fixture-owner',agent:'coordinator',directory:process.cwd(),ask:ASK};
const result = await hooks.tool.delegate_start.execute({worker:'claude',title:'fixture',task:'Fixture task',access:'ACCESS',cwd:process.cwd()},context);
const job = result.metadata.job;
const dir = join(process.env.DELEGATE_STATE_DIR,'jobs',job);
for (let i=0;i<100 && !existsSync(join(dir,'exit'));i++) await Bun.sleep(20);
if (!existsSync(join(dir,'exit'))) throw Error('worker did not exit');
process.stdout.write(readFileSync(join(dir,'argv.json'),'utf8'));
'''.replace('ASK', ask).replace('ACCESS', access))
        p = subprocess.run(['bun', str(harness)], cwd=self.path, env=self.env, capture_output=True, text=True,
                           timeout=15, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_read_worker_exposes_only_read_tools(self):
        args = self.worker_args('read')
        self.assertIn('--restricted', args)
        self.assertEqual(args[args.index('--tools') + 1], 'Read,Glob,Grep')
        self.assertIn('--strict-mcp-config', args)
        self.assertEqual(json.loads(args[args.index('--mcp-config') + 1]), {'mcpServers': {}})
        self.assertNotIn('--dangerously-skip-permissions', args)

    def test_write_worker_runs_like_claudemore_with_subagents(self):
        args = self.worker_args('write')
        self.assertIn('--dangerously-skip-permissions', args)
        self.assertEqual(args[args.index('--permission-mode') + 1], 'bypassPermissions')
        self.assertNotIn('--disallowedTools', args)
        self.assertNotIn('--restricted', args)

class DelegateJobs(DelegatePlugin):
    """The plugin's sweeper over jobs laid out on disk as it leaves them, with a
    stand-in OpenCode client that answers each notice as the test says."""

    # ANSWERS, one per delivery and the last for every later one: ok, throw, hang,
    # silent (an error without a response) or an HTTP status. __BODY__ runs once
    # the plugin has loaded, and the run ends when __DONE__ holds.
    HARNESS = r"""
const {DelegatePlugin} = await import(process.env.DELEGATE_PLUGIN);
const fs = await import('node:fs');
const path = await import('node:path');
const jobs = path.join(process.env.DELEGATE_STATE_DIR, 'jobs');
const active = path.join(process.env.DELEGATE_STATE_DIR, 'active');
const file = (job, name) => path.join(jobs, job, name);
const answers = JSON.parse(process.env.DELEGATE_TEST_ANSWERS);
const calls = [], logs = [];
const client = {
  app: {log: async ({body}) => { logs.push(`${body.level}: ${body.message}`); }},
  session: {promptAsync: async (request) => {
    const answer = answers[Math.min(calls.length, answers.length - 1)];
    calls.push({session: request.path.id, agent: request.body.agent, directory: request.query.directory,
                text: request.body.parts[0].text, at: Date.now()});
    if (answer === 'throw') throw new Error('socket hang up');
    if (answer === 'hang') return new Promise(() => {});
    if (answer === 'ok') return {data: undefined, error: undefined, response: {status: 204}};
    if (answer === 'silent') return {data: undefined, error: {}, response: undefined};
    return {data: undefined, error: {name: 'Error'}, response: {status: Number(answer)}};
  }},
};
const hooks = await DelegatePlugin({client});
const context = {sessionID: 'fixture-owner', agent: 'coordinator', directory: process.cwd(), ask: async () => ({})};
let out = null, quiet = 0;
// Holds once CONDITION has held for ten checks in a row: five sweeps in which nothing more happened.
const settled = (condition) => { quiet = condition ? quiet + 1 : 0; return quiet > 10; };
__BODY__
const deadline = Date.now() + 20000;
while (!(__DONE__)) {
  if (Date.now() > deadline) {
    console.error('the run did not end; calls: ' + JSON.stringify(calls) + ' logs: ' + JSON.stringify(logs));
    process.exit(3);
  }
  await Bun.sleep(10);
}
try { fs.chmodSync(jobs, 0o700); } catch {}
process.stdout.write(JSON.stringify({calls, logs, out}));
process.exit(0);
"""
    BASE = 1767225600  # 2026-01-01T00:00:00Z
    REPEAT = 'An earlier delivery of this notice may have reached you.'

    def job_id(self, number):
        return f'claude-{time.strftime("%Y%m%d-%H%M%S", time.gmtime(self.BASE + number))}-{number:04x}'

    def job(self, number, state='done', days_ago=0.0, active=False, pid=None, exited=True, markers=None, into=None):
        """Job NUMBER on disk. STATE None is one the plugin has not finalized: running under PID, or
        with its worker EXITED. Otherwise it was finalized DAYS_AGO. MARKERS are the files beside its
        record, by name. INTO is the directory that holds it instead of the job store."""
        job_id = self.job_id(number)
        directory = (into or self.state / 'jobs') / job_id
        directory.mkdir(parents=True)
        iso = lambda seconds: time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(seconds))
        record = {'id': job_id, 'worker': 'claude', 'modelAlias': 'opus', 'model': 'claude-opus-5-6', 'effort': 'xhigh',
                  'access': 'read', 'cwd': str(self.path), 'title': f'job {number}',
                  'owner': {'sessionID': 'fixture-owner', 'agent': 'coordinator', 'directory': str(self.path)},
                  'startedAt': iso(self.BASE + number), 'pid': pid or 1}
        if state:
            record.update(state=state, finishedAt=iso(time.time() - days_ago * 86400), exitCode=0)
        (directory / 'job.json').write_text(json.dumps(record))
        if state or exited:
            (directory / 'exit').write_text('0\n')
            (directory / 'events.jsonl').write_text(json.dumps(
                {'type': 'result', 'session_id': 'worker-session', 'result': f'job {number} complete', 'is_error': False}) + '\n')
        for name, text in (markers or {}).items():
            (directory / name).write_text(text)
        if active:
            (self.state / 'active').mkdir(parents=True, exist_ok=True)
            (self.state / 'active' / job_id).touch()
        return job_id

    def finished(self, number, **kwargs):
        """A job whose worker has exited, with its notice still owed."""
        return self.job(number, state=None, active=True, **kwargs)

    def run_plugin(self, answers=('ok',), done='true', body='', **env):
        harness = self.path / 'harness.ts'
        harness.write_text(self.HARNESS.replace('__DONE__', done).replace('__BODY__', body))
        env = dict(self.env, DELEGATE_TEST_ANSWERS=json.dumps(list(answers)), DELEGATE_POLL_MS='20', **env)
        p = subprocess.run(['bun', str(harness)], cwd=self.path, env=env, capture_output=True, text=True, timeout=60,
                           check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def files(self, job_id):
        return sorted(file.name for file in (self.state / 'jobs' / job_id).iterdir())

    def stored(self):
        return sorted(directory.name for directory in (self.state / 'jobs').iterdir())

    def active(self):
        return sorted(file.name for file in (self.state / 'active').iterdir())

    def notified(self, job_id):
        """How the notice ended, without its time."""
        return (self.state / 'jobs' / job_id / 'notified').read_text().split(' ', 1)[1].rstrip('\n')

    def is_settled(self, job_id):
        return f"settled(fs.existsSync(file('{job_id}', 'notified')) && !fs.existsSync(path.join(active, '{job_id}')))"

    def test_a_notice_the_server_accepts_is_delivered_once(self):
        job = self.finished(1)
        ran = self.run_plugin(done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 1, ran)
        call = ran['calls'][0]
        self.assertEqual((call['session'], call['agent'], call['directory']), ('fixture-owner', 'coordinator', str(self.path)))
        self.assertTrue(call['text'].startswith(f'[delegate] Job {job} finished: done. claude/opus, read access, "job 1".'))
        self.assertNotIn(self.REPEAT, call['text'])
        self.assertEqual(self.notified(job), 'delivered')
        self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified', 'result.md'])
        self.assertEqual(json.loads((self.state / 'jobs' / job / 'job.json').read_text())['state'], 'done')
        self.assertEqual(self.active(), [])

    def test_a_delivery_that_threw_is_made_again_and_says_it_may_repeat(self):
        """The request may have arrived before the connection failed."""
        for number, (answer, reason) in enumerate((('throw', 'Error: socket hang up'), ('silent', 'no response')), 1):
            with self.subTest(answer=answer):
                job = self.finished(number)
                ran = self.run_plugin([answer, 'ok'], done=self.is_settled(job))
                self.assertEqual(len(ran['calls']), 2, ran)
                self.assertNotIn(self.REPEAT, ran['calls'][0]['text'])
                self.assertIn(f'{self.REPEAT} If you have already handled job "{job}", do nothing more.', ran['calls'][1]['text'])
                self.assertEqual(self.notified(job), 'delivered')
                self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified', 'result.md'])
                self.assertIn(f'warn: could not notify session fixture-owner about job {job} ({reason}); '
                              'attempt 1 of 300, next in 0s', ran['logs'])

    def test_a_delivery_the_server_refused_is_made_again_as_the_first(self):
        job = self.finished(1)
        ran = self.run_plugin(['500', '503', 'ok'], done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 3, ran)
        self.assertNotIn(self.REPEAT, ''.join(call['text'] for call in ran['calls']), 'the server said it took nothing')
        self.assertEqual(self.notified(job), 'delivered')
        self.assertIn(f'warn: could not notify session fixture-owner about job {job} (HTTP 503); '
                      'attempt 2 of 300, next in 0s', ran['logs'])

    def test_a_delivery_a_restart_interrupted_is_made_again(self):
        """The server died between sending the notice and recording how that ended."""
        gone = subprocess.Popen(['true'])
        gone.wait()
        job = self.job(1, active=True, markers={'notifying': f'{gone.pid}\n'})
        ran = self.run_plugin(done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 1, ran)
        self.assertIn(self.REPEAT, ran['calls'][0]['text'])
        self.assertEqual(self.notified(job), 'delivered')
        self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified'])

    def test_a_delivery_in_flight_in_another_server_is_left_to_it_until_it_is_overdue(self):
        job = self.job(1, active=True, markers={'notifying': f'{os.getpid()}\n'})
        claimed = (self.state / 'jobs' / job / 'notifying').stat().st_mtime * 1000
        ran = self.run_plugin(done=self.is_settled(job), DELEGATE_NOTICE_TIMEOUT_MS='300')
        self.assertEqual(len(ran['calls']), 1, ran)
        self.assertGreaterEqual(ran['calls'][0]['at'] - claimed, 599, 'twice the timeout')
        self.assertIn(self.REPEAT, ran['calls'][0]['text'])
        self.assertEqual(self.notified(job), 'delivered')

    def test_a_deleted_owner_session_drops_the_notice(self):
        job = self.finished(1)
        ran = self.run_plugin(['404'], done=self.is_settled(job))
        self.assertEqual(len(ran['calls']), 1, ran)
        self.assertEqual(self.notified(job), 'dropped: owner session fixture-owner no longer exists')
        self.assertEqual(ran['logs'], [f'warn: owner session fixture-owner of job {job} no longer exists; notice dropped'])
        self.assertEqual(self.active(), [])

    def test_a_notice_no_attempt_delivers_is_dropped_after_its_attempts(self):
        job = self.finished(1)
        ran = self.run_plugin(['500'], done=self.is_settled(job), DELEGATE_NOTICE_ATTEMPTS='3')
        self.assertEqual(len(ran['calls']), 3, ran)
        self.assertEqual(self.notified(job), 'dropped: undelivered after 3 attempts (HTTP 500)')
        self.assertEqual(ran['logs'][-1], f'error: gave up notifying session fixture-owner about job {job} after 3 attempts '
                         '(HTTP 500); delegate_result still reads it')
        self.assertEqual(self.files(job), ['events.jsonl', 'exit', 'job.json', 'notified', 'result.md'])
        self.assertEqual(self.active(), [])

    def test_a_delivery_that_never_answers_does_not_stop_the_sweeper(self):
        first, second = self.finished(1), self.finished(2)
        ran = self.run_plugin(['hang', 'ok'], done=f'{self.is_settled(first)[:-1]} && fs.existsSync(file("{second}", "notified")))',
                              DELEGATE_NOTICE_TIMEOUT_MS='100')
        jobs = [call['text'].split()[2] for call in ran['calls']]
        self.assertEqual(jobs, [first, second, first], ran)
        self.assertIn(self.REPEAT, ran['calls'][2]['text'])
        self.assertIn(f'warn: could not notify session fixture-owner about job {first} (no answer within 100 ms); '
                      'attempt 1 of 300, next in 0s', ran['logs'])
        self.assertEqual((self.notified(first), self.notified(second)), ('delivered', 'delivered'))

    def test_a_cancelled_job_gets_no_notice(self):
        job = self.job(1, state='cancelled', active=True, markers={'cancelled': 'now'})
        ran = self.run_plugin(done=f"settled(!fs.existsSync(path.join(active, '{job}')))")
        self.assertEqual(ran['calls'], [])
        self.assertNotIn('notified', self.files(job))

    def test_a_sweep_reads_only_the_jobs_still_in_flight(self):
        """With the job store unlistable, a job is found only through the active set."""
        for number in range(3000):
            self.job(number, days_ago=1, markers={'notified': 'then delivered\n'})
        job = self.finished(3000)
        self.addCleanup(lambda: (self.state / 'jobs').chmod(0o700))
        ran = self.run_plugin(done=self.is_settled(job), body='fs.chmodSync(jobs, 0o300);', DELEGATE_MAX_JOBS='5000')
        self.assertEqual([call['text'].split()[2] for call in ran['calls']], [job], ran)
        self.assertEqual(ran['logs'], [])
        self.assertEqual(self.active(), [])
        self.assertEqual(len(self.stored()), 3001)

    def test_the_running_limit_counts_the_jobs_in_flight(self):
        for number in range(40):
            self.job(number, markers={'notified': 'then delivered\n'})
        running = [self.job(number, state=None, exited=False, pid=os.getpid(), active=True) for number in (40, 41)]
        start = ("try { await hooks.tool.delegate_start.execute({worker: 'claude', title: 'one more', task: 'task', "
                 "cwd: process.cwd()}, context); out = 'started'; } catch (error) { out = String(error); }")
        ran = self.run_plugin(body=start, DELEGATE_MAX_RUNNING='2', DELEGATE_CLAUDE_BIN='/usr/bin/true')
        self.assertEqual(ran['out'], f'Error: 2 jobs are already running (limit 2): {", ".join(running)}. '
                         'Wait for a [delegate] notice or cancel one.')
        self.assertEqual(len(self.stored()), 42)

    def test_status_lists_the_newest_jobs_in_the_order_they_started(self):
        for number in range(20):
            self.job(number, markers={'notified': 'then delivered\n'})
        ran = self.run_plugin(body='out = await hooks.tool.delegate_status.execute({}, context);')
        self.assertEqual([line.split()[0] for line in ran['out'].splitlines()], [self.job_id(number) for number in range(5, 20)])

    def test_settled_jobs_are_removed_by_age_and_count_and_a_job_in_flight_never(self):
        staged = self.path / 'staged'
        for when, into, env in (('at start', None, {'DELEGATE_PRUNE_MS': '3600000'}),
                                ('while the server runs', staged, {'DELEGATE_PRUNE_MS': '50'})):
            with self.subTest(when):
                shutil.rmtree(self.state, ignore_errors=True)
                # The oldest job of all, still running.
                running = self.job(0, state=None, exited=False, pid=os.getpid(), active=True)
                # A notice from before it recorded its time: the job's end counts.
                aged = self.job(1, days_ago=20, markers={'notified': ''}, into=into)
                kept = [self.job(number, days_ago=8 - number, markers={'notified': 'then delivered\n'}, into=into)
                        for number in range(2, 7)]
                body = '' if into is None else (
                    f"for (const job of fs.readdirSync('{staged}')) fs.renameSync(path.join('{staged}', job), path.join(jobs, job));")
                self.run_plugin(done=f"settled(!fs.existsSync(file('{aged}', 'job.json')) && !fs.existsSync(file('{kept[0]}', 'job.json')))",
                                body=body, DELEGATE_MAX_JOBS='4', **env)
                self.assertEqual(self.stored(), sorted([running, *kept[1:]]), 'the four that settled last, and the running one')
                self.assertEqual(self.active(), [running])

    def test_a_result_whose_notice_arrived_late_is_kept_from_the_notice(self):
        """Removed by its end, a job whose server was down for weeks would be gone before its owner read it."""
        owed = self.job(1, days_ago=30, active=True)
        newer = [self.job(number, days_ago=1, markers={'notified': 'then delivered\n'}) for number in (2, 3)]
        ran = self.run_plugin(done=self.is_settled(owed), DELEGATE_PRUNE_MS='20', DELEGATE_MAX_JOBS='2')
        self.assertEqual([call['text'].split()[2] for call in ran['calls']], [owed])
        self.assertEqual(self.stored(), sorted([owed, newer[1]]), 'it settled last, so the cap takes an older one')

    def test_a_job_that_lost_its_marker_gets_it_back_and_a_settled_one_does_not(self):
        """A server that died between writing a record and its marker, or a job from before the active set."""
        owed = self.job(1)
        unfinalized = self.job(2, state=None)
        settled = self.job(3, markers={'notified': 'then delivered\n'})
        cancelled = self.job(4, state='cancelled', markers={'cancelled': 'then'})
        ran = self.run_plugin(done=f"settled(fs.existsSync(file('{owed}', 'notified')) && fs.existsSync(file('{unfinalized}', 'notified')))")
        self.assertEqual(sorted(call['text'].split()[2] for call in ran['calls']), [owed, unfinalized])
        self.assertEqual(self.active(), [])
        self.assertEqual((self.state / 'jobs' / settled / 'notified').read_text(), 'then delivered\n')
        self.assertNotIn('notified', self.files(cancelled))
