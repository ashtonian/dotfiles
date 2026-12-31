"""The decision brief renders a complete brief, refuses one a reader could not decide from, and takes the answers."""
import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / 'features/agents.skills/home/.claude/skills/decision-brief'
SPEC = importlib.util.spec_from_file_location('decision_brief_render', SKILL / 'render.py')
render = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(render)

VOID = {'meta', 'br', 'hr', 'img', 'input', 'link'}


class Balance(HTMLParser):
    """Collects text and fails on a tag closed out of order."""

    def __init__(self):
        super().__init__()
        self.open, self.text, self.errors = [], [], []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            self.errors.append(tag)

    def handle_data(self, data):
        self.text.append(data)


class Brief(unittest.TestCase):
    def setUp(self):
        self.brief = json.loads((SKILL / 'example.json').read_text())
        self.decision = self.brief['decisions'][0]

    def test_the_example_is_a_brief_a_reader_can_decide_from(self):
        self.assertEqual(render.gaps(self.brief), [])

    def test_the_report_is_well_formed_and_carries_every_part_of_the_decision(self):
        page = render.render(self.brief)
        parser = Balance()
        parser.feed(page)
        self.assertEqual(parser.errors, [], 'a tag closed out of order')
        self.assertEqual(parser.open, [], 'a tag left open')
        text = ' '.join(parser.text)
        for heading in ('What this is', 'How it works today', 'The problem', 'Why it is yours to decide',
                        'The options', 'If nothing is decided', 'Recommendation: B', 'After you answer', 'Your answer',
                        'Review and send'):
            self.assertIn(heading, text)
        for option in self.decision['options']:
            self.assertIn(option['name'], text)
        for fetched in ('<link', 'src=', '@import'):
            self.assertNotIn(fetched, page, 'the report is one file: nothing is fetched')

    def test_every_option_can_be_chosen_and_every_decision_takes_a_note(self):
        page = render.render(self.brief)
        for option in self.decision['options']:
            self.assertIn(f'<input type="radio" name="d0" value="{option["key"]}">', page)
        self.assertIn('data-note="0"', page)
        self.assertIn('id="send"', page)
        self.assertIn('<p id="status" class="outcome" role="status"', page, 'the result of sending is its own block, styled apart from an evidence tag')
        self.assertIn('<td data-label="Recommended"><strong>B</strong></td>', page, 'on a narrow screen each index cell names itself')
        data = page.split('id="brief-data">', 1)[1].split('</script>', 1)[0]
        self.assertEqual(json.loads(data)['decisions'],
                         [{'id': 'D1', 'recommended': 'B', 'names': {'A': 'Keep 90 days', 'B': 'Keep one year'}}])

    def test_a_brief_cannot_close_the_pages_data_element(self):
        self.decision['options'][0]['name'] = 'Keep </script><b>90</b> days'
        page = render.render(self.brief)
        self.assertEqual(page.count('</script>'), 2, 'the data element and the script, and no third')
        parser = Balance()
        parser.feed(page)
        self.assertEqual((parser.errors, parser.open), ([], []))

    def test_text_from_the_brief_is_escaped(self):
        self.decision['title'] = 'Keep <script>alert(1)</script> & co'
        page = render.render(self.brief)
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertIn('Keep &lt;script&gt;alert(1)&lt;/script&gt; &amp; co', page)
        self.assertEqual(page.count('</script>'), 2, 'the data element and the script, and no third')

    def test_a_decision_without_its_context_is_refused_by_name(self):
        cases = {
            'what_it_is': lambda d: d.update(what_it_is='The audit table.'),
            'today': lambda d: d.update(today='It grows.'),
            'problem': lambda d: d.pop('problem'),
            'why_yours': lambda d: d.update(why_yours=''),
            'if_nothing': lambda d: d.pop('if_nothing'),
            'example': lambda d: d.pop('example'),
            'question': lambda d: d.update(question='Retention'),
            'at least two options': lambda d: d.update(options=d['options'][:1]),
            'after': lambda d: d['options'][0].update(after='Smaller.'),
            'drawbacks': lambda d: d['options'][0].update(drawbacks=[]),
            'recommendation.why': lambda d: d['recommendation'].update(why='It is better.'),
            'recommendation.option': lambda d: d['recommendation'].update(option='Z'),
            'after_answer': lambda d: d.update(after_answer=[]),
            'evidence': lambda d: d['evidence'].append({'claim': 'c', 'source': 's', 'status': 'certain'}),
        }
        for name, strip in cases.items():
            with self.subTest(missing=name):
                brief = copy.deepcopy(self.brief)
                strip(brief['decisions'][0])
                found = render.gaps(brief)
                self.assertTrue(any(name in line for line in found), found)
                self.assertTrue(all('D1' in line for line in found), 'each gap names its decision')

    def test_the_command_writes_nothing_and_lists_every_gap_for_a_thin_brief(self):
        thin = {'title': 'Ten decisions', 'date': '2026-01-15', 'intro': 'Pick.',
                'decisions': [{'id': f'D{n}', 'title': 'x', 'question': 'yes or no'} for n in range(1, 4)]}
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'brief.json', Path(directory) / 'brief.html'
            source.write_text(json.dumps(thin))
            run = subprocess.run([sys.executable, str(SKILL / 'render.py'), str(source), str(target)],
                                 capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertFalse(target.exists(), 'a brief with gaps renders nothing')
            for decision in ('D1', 'D2', 'D3'):
                self.assertIn(f'decision {decision}', run.stderr)

    def test_the_command_writes_the_report_for_a_complete_brief(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'brief.html'
            run = subprocess.run([sys.executable, str(SKILL / 'render.py'), str(SKILL / 'example.json'), str(target)],
                                 capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(target.read_text().startswith('<!DOCTYPE html>'))


class Served(unittest.TestCase):
    """serve.py gives the report to whoever holds the link and takes checked answers from it."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.answers = Path(directory.name) / 'answers.json'
        self.server = subprocess.Popen(
            [sys.executable, str(SKILL / 'serve.py'), str(SKILL / 'example.json'), '--port', '0', '--token', 'link',
             '--answers', str(self.answers), '--once'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(self.stop)
        first = self.server.stdout.readline()
        self.assertIn('serving', first, 'the server says where it listens before anything else')
        self.url = first.split(' at ', 1)[1].strip()

    def stop(self):
        if self.server.poll() is None:
            self.server.terminate()
        self.server.wait(timeout=10)
        self.server.stdout.close()

    def post(self, answers):
        request = urllib.request.Request(self.url + 'answers', data=json.dumps({'answers': answers}).encode(),
                                         headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as refused:
            with refused:
                return refused.code, json.load(refused)

    def test_the_report_is_at_the_link_and_nowhere_else(self):
        self.assertTrue(self.url.startswith('http://127.0.0.1:'), 'loopback unless told otherwise')
        with urllib.request.urlopen(self.url, timeout=10) as reply:
            self.assertIn('Review and send', reply.read().decode())
        for elsewhere in (self.url.replace('/link/', '/'), self.url.replace('/link/', '/guess/')):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(elsewhere, timeout=10)
            self.assertEqual(refused.exception.code, 404)
            refused.exception.close()

    def test_answers_the_brief_does_not_offer_are_refused_and_write_nothing(self):
        for answers, reason in (([{'id': 'D1', 'option': 'Z'}], 'no option'), ([{'id': 'D9', 'option': 'A'}], 'no decision'),
                                ([], 'no decision is answered'),
                                ([{'id': 'D1', 'option': 'A'}, {'id': 'D1', 'option': 'B'}], 'answered twice'),
                                ([{'id': 'D1', 'option': 'A', 'note': 'x' * 2001}], 'at most')):
            with self.subTest(answers=str(answers)[:40]):
                status, body = self.post(answers)
                self.assertEqual(status, 400)
                self.assertIn(reason, body['error'])
        self.assertFalse(self.answers.exists())
        self.assertIsNone(self.server.poll(), 'a refused submission does not end --once')

    def test_an_accepted_answer_is_written_and_ends_a_server_started_with_once(self):
        status, body = self.post([{'id': 'D1', 'option': 'A', 'note': ' ninety days is enough '}])
        self.assertEqual((status, body), (200, {'ok': True, 'answered': 1, 'unanswered': 0}))
        self.assertEqual(self.server.wait(timeout=10), 0)
        record = json.loads(self.answers.read_text())
        self.assertEqual(record['answers'], [{'id': 'D1', 'title': 'How long order audit records are kept', 'option': 'A',
                                              'option_name': 'Keep 90 days', 'recommended': 'B',
                                              'note': 'ninety days is enough'}])
        self.assertEqual(record['unanswered'], [])
        self.assertIn('D1: A  (ninety days is enough)', self.server.stdout.read())


if __name__ == '__main__':
    unittest.main()
