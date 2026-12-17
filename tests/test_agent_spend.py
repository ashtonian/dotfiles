"""Exercise the installed commands' interfaces with separate local transcripts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

FEATURES = Path(__file__).resolve().parents[1] / 'features'
SPEND = FEATURES / 'agents.delegation/bin/agent-spend'
MCP = FEATURES / 'agents.agent-mcp/home/.local/bin/agent-mcp'
AT = '2026-01-01T00:00:00Z'


def codex(kind, **payload):
    return {'type': kind, 'timestamp': AT, 'payload': payload}


def usage(key, thread='parent', *, tokens=200_000):
    return codex('token_usage_record', response_id=key, thread_id=thread,
                 usage={'input_tokens': tokens, 'cached_input_tokens': 100_000, 'output_tokens': 50},
                 thread_token_usage={'input_tokens': 9_000_000})


def claude(key, output=100):
    return {'type': 'assistant', 'timestamp': AT, 'requestId': key,
            'message': {'model': 'claude-opus-5-5', 'id': 'message-' + key,
                        'usage': {'cache_read_input_tokens': 300_000, 'output_tokens': output}}}


class AgentSpend(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.logs = self.root / 'logs'
        self.logs.mkdir()

    def write(self, name, *events, meta=None):
        path = self.logs / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(''.join(json.dumps(ev) + '\n' for ev in events) + '{"incomplete":')
        if meta is not None:
            path.with_suffix('.meta.json').write_text(json.dumps(meta))
        return path

    def invoke(self, *args):
        return subprocess.run([sys.executable, '-I', str(SPEND), *args], cwd=self.root, text=True,
                              capture_output=True, timeout=20)

    def report(self, provider):
        result = self.invoke(provider, '--root', str(self.logs), '--days', '100000', '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('private-string', result.stdout)
        self.assertNotIn(str(self.root), result.stdout)
        return json.loads(result.stdout)

    def test_codex_child_replays_parent_header_and_usage(self):
        header = codex('session_meta', id='parent', source='cli')
        context = codex('turn_context', model='gpt-6.3-astra')
        child = codex('session_meta', id='child', session_id='parent',
                      source={'subagent': {'thread_spawn': {'agent_role': 'reader'}}})
        self.write('a.jsonl', child, header, context, usage('copy'),
                   codex('compacted', compaction_response_id='copy'),
                   codex('turn_context', model='gpt-6.2-sol'), usage('child-1', 'child'),
                   usage('child-1', 'child'), codex('event_msg', type='token_count'),
                   codex('compacted', compaction_response_id='child-1'))
        self.write('z.jsonl', header, context, usage('copy'),
                   codex('compacted', compaction_response_id='copy'),
                   codex('response_item', type='function_call_output', call_id='a', output='é' * 2500),
                   codex('response_item', type='function_call_output', call_id='a', output='duplicate'),
                   codex('response_item', type='message', role='user',
                         content=[{'text': '# AGENTS.md instructions for private-string'}]))
        report = self.report('codex')
        self.assertEqual(report['unit'], 'credits')
        self.assertEqual(report['unpriced'], 0)
        main, reader = report['roles']['main'], report['roles']['reader']
        self.assertEqual((main['requests'], reader['requests']), (1, 1))
        self.assertEqual(main['compactions'], 1)
        self.assertAlmostEqual(main['compaction_cost'], main['cost'])
        self.assertEqual(reader['compactions'], 1)
        self.assertEqual(reader['compaction_requests'], 1)
        self.assertAlmostEqual(main['cost'], 21.05)
        self.assertAlmostEqual(reader['compaction_cost'], 5.2625)
        self.assertAlmostEqual(report['cost'], 26.3125)
        self.assertEqual(report['volume']['excess_4k_bytes'], 904)
        self.assertEqual(report['volume']['instruction_blocks'], 1)

    def test_claude_teammate_owns_history_copied_to_an_earlier_sorting_fork(self):
        self.write('x/subagents/agent-a.jsonl', claude('shared'), claude('fork'),
                   meta={'agentType': 'fork'})
        self.write('x/subagents/agent-z.jsonl', claude('shared'), claude('shared', output=1),
                   *[claude(str(i)) for i in range(100)],
                   {'type': 'user', 'timestamp': AT, 'message': {'content': [
                       {'type': 'tool_result', 'tool_use_id': 'private-string',
                        'content': [{'type': 'text', 'text': 'hello'}, {'type': 'image', 'data': 'private-string'}]}]}},
                   meta={'taskKind': 'in_process_teammate', 'agentType': 'private-string'})
        self.write('x/subagents/agent-missing.jsonl', claude('unknown'))
        report = self.report('claude')
        self.assertEqual(report['unit'], 'USD')
        self.assertEqual(report['roles']['fork']['requests'], 1)
        self.assertEqual(report['roles']['unknown worker']['requests'], 1)
        team = report['roles']['teammate']
        self.assertEqual(team['requests'], 101)
        self.assertAlmostEqual(team['cost'], 101 * 0.062)
        self.assertAlmostEqual(team['after_100_cost'], 0.062)
        self.assertAlmostEqual(team['long_prompt_cost'], team['cost'])
        self.assertEqual(report['volume']['result_bytes'], 5)

    def test_invalid_counts_cannot_reduce_reported_cost(self):
        for key, value in [('output_tokens', -1), ('input_tokens', 10), ('cached_input_tokens', False)]:
            with self.subTest(key=key):
                invalid = usage('bad')
                invalid['payload']['usage'][key] = value
                self.write('codex.jsonl', codex('session_meta', id='parent', source='cli'),
                           codex('turn_context', model='gpt-6.3-astra'), usage('ok'), invalid)
                report = self.report('codex')
                self.assertEqual(report['unpriced'], 1)
                self.assertAlmostEqual(report['cost'], 21.05)
        invalid = claude('bad')
        invalid['message']['usage'].update(cache_creation_input_tokens=100,
                                          cache_creation={'ephemeral_1h_input_tokens': 101})
        self.write('claude.jsonl', claude('ok'), claude('negative', output=-1), invalid)
        report = self.report('claude')
        self.assertEqual(report['unpriced'], 2)
        self.assertAlmostEqual(report['cost'], 0.062)

    def test_unpriced_model_and_empty_logs(self):
        self.assertNotEqual(self.invoke('codex', '--root', str(self.logs)).returncode, 0)
        self.write('one.jsonl', codex('session_meta', id='parent', source='cli'),
                   codex('turn_context', model='private-string'), usage('m'))
        self.assertEqual(self.report('codex')['unpriced'], 1)

    def test_comparison_counts_failed_attempts_and_rejects_quality_loss(self):
        self.write('one.jsonl', codex('session_meta', id='parent', source='cli'),
                   codex('turn_context', model='gpt-6.3-astra'), usage('m'))
        baseline = self.report('codex')
        trial = dict(baseline, cost=10)
        def score():
            (self.root / 'pairs.json').write_text(json.dumps(pairs))
            return self.invoke('codex', '--compare', 'pairs.json')

        def result(name, report, ok=True):
            (self.root / name).write_text(json.dumps(report))
            return dict(report=name, accepted=ok, checks_passed=True, critical_misses=0)

        pairs = [{'baseline': result('b1', baseline), 'trial': result('t1', trial)},
                 {'baseline': result('b2', baseline, False), 'trial': result('t2', trial, False)}]
        verdict = score()
        self.assertEqual(verdict.returncode, 0, verdict.stderr)
        self.assertIn('20.0000 credits per accepted task', verdict.stdout)
        pairs[1]['trial']['critical_misses'] = 1
        self.assertIn('quality regression', score().stderr)
        pairs[1]['trial'] = result('t2', dict(trial, unpriced=1))
        self.assertNotEqual(score().returncode, 0)
        pairs[1]['trial'] = result('t2', dict(trial, unit='USD'))
        self.assertNotEqual(score().returncode, 0)
        pairs[1]['trial'] = result('t2', trial)
        pairs[0]['trial']['accepted'] = False
        self.assertNotEqual(score().returncode, 0)


class Retrieval(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.env = dict(os.environ, HOME=str(self.root), PATH=str(self.root) + os.pathsep + '/usr/bin:/bin',
                        AGENT_MCP_HOME=str(self.root / 'mcp'), CONTEXT_MODE_DATA_DIR='/unused')
        for name in ('node', 'gopls'):
            exe = self.root / name
            exe.write_text('#!/bin/sh\nprintf "%s\\n" "$@" "$CONTEXT_MODE_DATA_DIR" "$PWD"\n')
            exe.chmod(0o755)

    def run_mcp(self, *args, cwd=None):
        return subprocess.run(['/bin/sh', str(MCP), *args], env=self.env, cwd=cwd or self.root,
                              capture_output=True, text=True, timeout=15)

    def test_gopls_stdio_and_no_implicit_install(self):
        for client in ('claude', 'codex'):
            p = self.run_mcp('gopls', client)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines()[0], 'mcp')
        self.assertEqual(self.run_mcp('context-mode').returncode, 78)
        subprocess.run(['git', 'init', '-q'], cwd=self.root, env=self.env, check=True, timeout=15)
        self.assertEqual(self.run_mcp('context-mode').returncode, 69)

    def test_context_mode_uses_checkout_private_state_for_both_clients(self):
        cli = self.root / 'mcp/context-mode/2.2.21/node_modules/context-mode/cli.mjs'
        cli.parent.mkdir(parents=True)
        cli.touch()
        self.env['GIT_DIR'] = str(self.root / 'wrong')
        self.env['GIT_WORK_TREE'] = str(self.root)
        for directory in ('repo one', 'repo two'):
            repo = self.root / directory
            (repo / 'sub').mkdir(parents=True)
            subprocess.run(['git', 'init', '-q'], cwd=repo, check=True, timeout=15)
            for client, target in [('claude', 'claude-code'), ('codex', 'codex')]:
                proc = self.run_mcp('context-mode', client, cwd=repo / 'sub')
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.splitlines(), [str(cli), 'server', '--agent', target,
                                                           str(repo / '.git/agent-context'), str(repo)])
            (repo / '.git/agent-context').symlink_to(self.root)
            self.assertEqual(self.run_mcp('context-mode', cwd=repo).returncode, 78)
