"""Exercise the installed command's interface with separate local transcripts."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import tomllib

FEATURES = Path(__file__).resolve().parents[1] / 'features'
SPEND = FEATURES / 'agents.delegation/bin/agent-spend'
AT = '2026-01-01T00:00:00Z'


def codex(kind, **payload):
    return {'type': kind, 'timestamp': AT, 'payload': payload}


def usage(key, thread='parent', *, tokens=200_000):
    return codex('token_usage_record', response_id=key, thread_id=thread,
                 usage={'input_tokens': tokens, 'cached_input_tokens': 100_000, 'output_tokens': 50},
                 thread_token_usage={'input_tokens': 9_000_000})


def claude(key, output=100, *, at=AT, model='claude-opus-5-5', **tokens):
    return {'type': 'assistant', 'timestamp': at, 'requestId': key, 'effort': 'xhigh',
            'message': {'model': model, 'id': 'message-' + key,
                        'usage': dict(tokens or {'cache_read_input_tokens': 300_000}, output_tokens=output)}}


def written(tokens, *, hour=False):
    return {'cache_creation_input_tokens': tokens,
            'cache_creation': {'ephemeral_1h_input_tokens': tokens if hour else 0}}


class SpendFixture(unittest.TestCase):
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
                              capture_output=True, timeout=20, check=False)

    def report(self, provider):
        result = self.invoke(provider, '--root', str(self.logs), '--days', '100000', '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('private-string', result.stdout)
        self.assertNotIn(str(self.root), result.stdout)
        return json.loads(result.stdout)


class ModelVersions(SpendFixture):
    """The model versions the launchers, the OpenCode delegate and the Codex subagents name."""

    def setUp(self):
        super().setUp()
        claude_zsh = (FEATURES / 'agents.claude/zshrc.zsh').read_text()
        codex_zsh = (FEATURES / 'agents.codex/zshrc.zsh').read_text()
        self.claude = {family.lower(): model for family, model in
                       re.findall(r'^export ANTHROPIC_DEFAULT_(\w+)_MODEL=(\S+)$', claude_zsh, re.MULTILINE)}
        self.codex = {model.rsplit('-', 1)[1]: model for model in
                      re.findall(r'^  _gpt_session \w+ (gpt-\S+) ', codex_zsh, re.MULTILINE)}
        self.assertEqual((set(self.claude), set(self.codex)), ({'opus', 'sonnet'}, {'sol', 'astra'}))

    def test_the_opencode_delegate_runs_what_the_launchers_run(self):
        plugin = (FEATURES / 'agents.opencode/home/.config/opencode/plugins/delegate.ts').read_text()
        for worker, pins in (('claude', self.claude), ('codex', self.codex)):
            row = re.search(rf'^  {worker}: \{{ (\w+: "[^"]+"(?:, \w+: "[^"]+")+) \}},$', plugin, re.MULTILINE)
            self.assertIsNotNone(row, worker)
            models = dict(re.findall(r'(\w+): "([^"]+)"', row[1]))
            self.assertEqual({alias: models.get(alias) for alias in pins}, pins)

    def test_every_version_has_a_price(self):
        agents = (FEATURES / 'agents.delegation/home/.codex/agents').glob('*.toml')
        codex_models = {*self.codex.values(), *(tomllib.loads(path.read_text())['model'] for path in agents)}
        for model in self.claude.values():
            self.write(f'{model}.jsonl', claude(model, model=model))
        self.assertEqual(self.report('claude')['unpriced'], 0, sorted(self.claude.values()))
        for path in self.logs.iterdir():
            path.unlink()
        for model in codex_models:
            self.write(f'{model}.jsonl', codex('session_meta', id=model), codex('turn_context', model=model),
                       usage(model, model))
        report = self.report('codex')
        self.assertEqual(report['unpriced'], 0, sorted(codex_models))
        self.assertEqual(set(report['models']), codex_models)


class AgentSpend(SpendFixture):
    def test_codex_child_replays_parent_header_and_usage(self):
        header = codex('session_meta', id='parent', source='cli')
        context = codex('turn_context', model='gpt-6.3-astra', effort='xhigh')
        child = codex('session_meta', id='child', session_id='parent',
                      source={'subagent': {'thread_spawn': {'agent_role': 'reader'}}})
        self.write('a.jsonl', child, header, context, usage('copy'),
                   codex('compacted', compaction_response_id='copy'),
                   codex('turn_context', model='gpt-6.2-sol', effort='medium'), usage('child-1', 'child'),
                   usage('child-1', 'child'), codex('event_msg', type='token_count'),
                   codex('compacted', compaction_response_id='child-1'))
        self.write('z.jsonl', header, context, usage('copy'),
                   codex('compacted', compaction_response_id='copy'),
                   codex('response_item', type='function_call_output', call_id='a', output='é' * 2500),
                   codex('response_item', type='function_call_output', call_id='a', output='duplicate'),
                   codex('response_item', type='message', role='user',
                         content=[{'text': '# AGENTS.md instructions for private-string'},
                                  {'text': '# AGENTS.md instructions\n\n<INSTRUCTIONS>'}]))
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
        self.assertEqual(report['volume']['instruction_blocks'], 2, 'Codex writes either header')
        self.assertEqual({label: model['requests'] for label, model in report['models'].items()},
                         {'gpt-6.3-astra xhigh': 1, 'gpt-6.2-sol medium': 1})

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

    def test_expired_caches_follow_their_lifetime(self):
        # 400 s between the second and third requests: past a subagent's
        # 5-minute cache, inside the main session's 1-hour one.
        def run(prefix, hour):
            at = '2026-01-01T00:{}Z'.format
            return [claude(prefix + '1', 0, at=at('00:00'), **written(100_000, hour=hour)),
                    claude(prefix + '2', 1000, at=at('01:40'), cache_read_input_tokens=100_000),
                    claude(prefix + '3', 0, at=at('08:20'), **written(100_000, hour=hour))]
        self.write('session.jsonl', *run('m', True))
        self.write('session/subagents/agent-1.jsonl', *run('s', False), meta={'agentType': 'reader'})
        roles = self.report('claude')['roles']
        self.assertEqual(roles['main']['expired'], 0)
        self.assertAlmostEqual(roles['main']['added'], 1.6)
        self.assertAlmostEqual(roles['reader']['added'], 0.5)
        self.assertAlmostEqual(roles['reader']['expired'], 0.5)
        self.assertAlmostEqual(roles['reader']['output'], 0.02)
        self.assertEqual(roles['reader']['median_prompt_tokens'], 100_000)
        shown = self.invoke('claude', '--root', str(self.logs), '--days', '100000')
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertRegex(shown.stdout, r'reader +1 +3 +1\.040 +39% +2% +48% +48% +2% +100K')
        self.assertIn('claude-opus-5-5 xhigh: 6 requests, 2.680 USD', shown.stdout)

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
                   codex('turn_context', model='gpt-next'), usage('m'))
        self.assertEqual(self.report('codex')['unpriced'], 1)
        shown = self.invoke('codex', '--root', str(self.logs), '--days', '100000')
        self.assertIn('not priced: gpt-next (requests: 1)', shown.stdout)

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
            return {'report': name, 'accepted': ok, 'checks_passed': True, 'critical_misses': 0}

        # Neither side solves the last task, and both still pay for it.
        pairs = [{'baseline': result(f'b{i}', baseline, i < 4), 'trial': result(f't{i}', trial, i < 4)}
                 for i in range(5)]
        verdict = score()
        self.assertEqual(verdict.returncode, 0, verdict.stderr)
        self.assertIn('12.5000 credits per accepted task, on gpt-6.3-astra', verdict.stdout)
        self.assertIn('cost less in 5 of 5 pairs', verdict.stdout)
        self.assertNotIn('different models', verdict.stdout)

        dropped = pairs.pop()
        self.assertIn('accepting a change takes 5', score().stderr)
        pairs.append(dropped)
        pairs[4]['trial']['critical_misses'] = 1
        self.assertIn('quality regression', score().stderr)
        pairs[4]['trial'] = result('t4', dict(trial, unpriced=1))
        self.assertEqual(score().returncode, 2)
        pairs[4]['trial'] = result('t4', dict(trial, unit='USD'))
        self.assertEqual(score().returncode, 2)
        pairs[4]['trial'] = result('t4', dict(trial, models={'gpt-6.2-sol': {'requests': 1}}), False)
        self.assertIn('different models or efforts', score().stdout)
        pairs[0]['trial']['accepted'] = False
        self.assertIn('quality regression', score().stderr)

        # One large saving does not carry four tasks that cost more.
        pairs = [{'baseline': result(f'b{i}', dict(baseline, cost=1000 if i == 0 else 1)),
                  'trial': result(f't{i}', dict(trial, cost=2))} for i in range(5)]
        self.assertIn('too few pairs', score().stderr)
