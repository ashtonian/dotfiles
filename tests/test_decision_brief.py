"""The decision brief renders a complete brief, refuses one a reader could not decide from, and keeps the answers."""
import contextlib
import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / 'features/agents.skills/home/.claude/skills/decision-brief'


def load(name):
    spec = importlib.util.spec_from_file_location(f'decision_brief_{name}', SKILL / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


render = load('render')
serve = load('serve')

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

    def sectioned(self, count=9):
        """The example's decision, `count` times over three sections."""
        brief = copy.deepcopy(self.brief)
        brief['sections'] = [{'id': 's1', 'title': 'Retention', 'background': 'Every table grows without bound today.'},
                             {'id': 's2', 'title': 'Exports', 'intro': 'What customers can take out.'},
                             {'id': 's3', 'title': 'Smaller items'}]
        brief['decisions'] = []
        for n in range(count):
            decision = copy.deepcopy(self.decision)
            decision.update(id=f'D{n + 1}', section=f's{n % 3 + 1}', tags=['user-visible'] if n == 0 else [])
            brief['decisions'].append(decision)
        return brief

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
        self.assertIn('Recommended: <strong>B</strong>, Keep one year', page, 'the index names each recommendation')
        self.assertEqual(page.count('<span class="tag rec">Recommended</span>'), 1, 'one option is marked as the recommendation')
        data = json.loads(page.split('id="brief-data">', 1)[1].split('</script>', 1)[0])
        self.assertEqual(data['decisions'], [{'id': 'D1', 'section': 'all', 'title': 'How long order audit records are kept',
                                              'recommended': 'B', 'names': {'A': 'Keep 90 days', 'B': 'Keep one year'}}])
        self.assertEqual(data['build'], render.build(self.brief), 'the page knows which rendering it is')

    def test_a_title_collapses_its_decision_and_the_page_carries_its_own_script_and_style(self):
        page = render.render(self.brief)
        self.assertIn('<h3 class="head" title="Click to collapse or open this decision"><button type="button" class="tw" aria-expanded="true" aria-label="Collapse or open D1"></button>',
                      page, 'every decision starts open, under a title that collapses it and a button that says so')
        self.assertIn((SKILL / 'page.js').read_text(), page)
        self.assertIn((SKILL / 'page.css').read_text(), page)

    def test_a_short_brief_drops_what_only_a_long_one_needs(self):
        self.assertIn('<body class="few nonav">', render.render(self.brief), 'one decision needs no list, filter or search')
        long = self.sectioned(9)
        page = render.render(long)
        self.assertIn('<body class="">', page)
        self.assertEqual(page.count('<span class="ci">'), 9, 'the list beside the text names every decision')
        self.assertIn('<option value="tag:user-visible">Tagged: user-visible</option>', page, 'a tag in the brief is a filter in the page')

    def test_sections_group_the_decisions_and_give_their_background_once(self):
        brief = self.sectioned(9)
        self.assertEqual(render.gaps(brief), [])
        page = render.render(brief)
        parser = Balance()
        parser.feed(page)
        self.assertEqual((parser.errors, parser.open), ([], []))
        self.assertEqual(page.count('Every table grows without bound today.'), 1, 'a long brief does not carry a background once per decision')
        self.assertEqual(page.count('data-from="bg-s1"'), 2, 'each later decision of the section offers it in place')
        order = [d['id'] for d in json.loads(page.split('id="brief-data">', 1)[1].split('</script>', 1)[0])['decisions']]
        self.assertEqual(order, ['D1', 'D4', 'D7', 'D2', 'D5', 'D8', 'D3', 'D6', 'D9'], 'section by section, in the order given')

    def test_a_brief_whose_sections_do_not_hold_together_is_refused(self):
        cases = {
            'section': lambda b: b['decisions'][0].update(section='s9'),
            'no decision is in it': lambda b: b['sections'].append({'id': 's4', 'title': 'Empty'}),
            'section ids repeat': lambda b: b['sections'].append({'id': 's1', 'title': 'Again'}),
            '`title` is required': lambda b: b['sections'][0].pop('title'),
        }
        for name, spoil in cases.items():
            with self.subTest(wrong=name):
                brief = self.sectioned(9)
                spoil(brief)
                self.assertTrue(any(name in line for line in render.gaps(brief)), render.gaps(brief))

    def test_an_id_the_page_could_not_link_to_is_refused(self):
        for bad, reason in (('send', 'the page uses'), ('sec-1', 'the page uses'), ('D 1', 'letters, digits'), ('#1', 'letters, digits')):
            with self.subTest(id=bad):
                brief = copy.deepcopy(self.brief)
                brief['decisions'][0]['id'] = bad
                self.assertTrue(any(reason in line for line in render.gaps(brief)), render.gaps(brief))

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

    def test_text_marks_code_bold_emphasis_and_links_and_leaves_the_rest_as_written(self):
        cases = {
            'one *publication*; (*producers*) state it': 'one <em>publication</em>; (<em>producers</em>) state it',
            'a `x*y*z` and 2 * 3 * 4': 'a <code>x*y*z</code> and 2 * 3 * 4',
            '**bold** and *two words*': '<strong>bold</strong> and <em>two words</em>',
            '**After (commit `abc`).** Then': '<strong>After (commit <code>abc</code>).</strong> Then',
            'file_*.go and *.md': 'file_*.go and *.md',
            '`a` then ` b and *c*': '<code>a</code> then ` b and <em>c</em>',
            '[the issue](https://example.com/i/1) and <b>': '<a href="https://example.com/i/1" target="_blank" rel="noopener noreferrer">the issue</a> and &lt;b&gt;',
            '[not a link](javascript:alert(1))': '[not a link](javascript:alert(1))',
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(render.inline(text), expected)
        self.assertEqual(render.bare('The `gate` of *one* [queue](https://example.com/q)'), 'The gate of one queue')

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
            'what': lambda d: d['options'][0].update(what='A job.'),
            'after': lambda d: d['options'][0].update(after='Smaller.'),
            'drawbacks': lambda d: d['options'][0].update(drawbacks=[]),
            'recommendation.why': lambda d: d['recommendation'].update(why='It is better.'),
            'recommendation.option': lambda d: d['recommendation'].update(option='Z'),
            'after_answer': lambda d: d.update(after_answer=[]),
            'evidence': lambda d: d['evidence'].append({'claim': 'c', 'source': 's', 'status': 'certain'}),
            'tags': lambda d: d.update(tags=['User Visible']),
            '`blocks` is a list': lambda d: d.update(blocks=1),
            '`evidence` is a list': lambda d: d.update(evidence=None),
            '`recommendation.assumptions` is a list': lambda d: d['recommendation'].update(assumptions='none'),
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


def answer(choice, at, note='', confirmed=True):
    return {'choice': choice, 'note': note, 'confirmed': confirmed, 'at': f'2026-01-15T10:{at:02d}:00.000Z'}


READ = object()   # call() with no payload reads; any other payload, None included, is sent


class Served(unittest.TestCase):
    """serve.py gives the report to whoever holds the link and keeps the answers as they are given."""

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

    def call(self, path, payload=READ):
        data = None if payload is READ else json.dumps(payload).encode()
        request = urllib.request.Request(self.url + path, data=data, headers={'Content-Type': 'application/json'},
                                         method='GET' if payload is READ else 'POST')
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, reply.read().decode()
        except urllib.error.HTTPError as refused:
            with refused:
                return refused.code, refused.read().decode()

    def test_the_report_is_at_the_link_and_nowhere_else(self):
        self.assertTrue(self.url.startswith('http://127.0.0.1:'), 'loopback unless told otherwise')
        status, page = self.call('')
        self.assertEqual(status, 200)
        self.assertIn('Review and send', page)
        self.assertEqual(self.call('api/build'), (200, render.build(json.loads((SKILL / 'example.json').read_text()))))
        self.assertEqual(self.call('api/answers'), (200, '{}'), 'nothing is answered yet')
        for elsewhere in (self.url.replace('/link/', '/'), self.url.replace('/link/', '/guess/'), self.url + 'api/other'):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(elsewhere, timeout=10)
            self.assertEqual(refused.exception.code, 404)
            refused.exception.close()

    def test_each_answer_is_saved_as_it_is_given_and_the_last_one_given_wins(self):
        status, body = self.call('api/answers', {'D1': answer('A', 5, ' ninety days is enough ')})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['D1']['choice'], 'A')
        record = json.loads(self.answers.read_text())
        self.assertEqual(record['answers'], [{'id': 'D1', 'title': 'How long order audit records are kept', 'option': 'A',
                                              'option_name': 'Keep 90 days', 'recommended': 'B',
                                              'note': 'ninety days is enough'}])
        self.assertEqual((record['unanswered'], record['sent']), ([], None), 'saved, and not yet sent')
        # Another tab that still holds an older answer does not undo it; a newer one replaces it.
        self.assertEqual(json.loads(self.call('api/answers', {'D1': answer('B', 2)})[1])['D1']['choice'], 'A')
        self.assertEqual(json.loads(self.call('api/answers', {'D1': answer('B', 9)})[1])['D1']['choice'], 'B')
        self.assertEqual(json.loads(self.call('api/answers')[1])['D1']['choice'], 'B', 'what a page that opens later is given')
        self.assertIsNone(self.server.poll(), 'saving does not end --once: only sending does')

    def test_an_option_that_is_selected_but_not_confirmed_is_not_an_answer(self):
        self.call('api/answers', {'D1': answer('A', 5, 'thinking about it', confirmed=False)})
        record = json.loads(self.answers.read_text())
        self.assertEqual((record['answers'], record['unanswered']), ([], ['D1']))
        self.assertEqual(record['open_notes'], [{'id': 'D1', 'title': 'How long order audit records are kept',
                                                 'note': 'thinking about it'}], 'a note on an open decision reaches the agent')
        self.assertEqual(record['state']['D1']['note'], 'thinking about it', 'the note is kept for the page to show again')

    def test_an_answer_recorded_without_a_note_keeps_the_note_the_reader_wrote(self):
        self.call('api/answers', {'D1': answer('A', 5, 'only if support agrees', confirmed=False)})
        recorded = {'choice': 'B', 'confirmed': True, 'at': '2026-01-15T10:30:00.000Z'}
        self.assertEqual(json.loads(self.call('api/answers', {'D1': recorded})[1])['D1'],
                         {'choice': 'B', 'note': 'only if support agrees', 'confirmed': True, 'at': '2026-01-15T10:30:00.000Z'})

    def test_answers_that_fit_no_decision_are_left_out_and_malformed_ones_are_refused(self):
        # A page opened before the brief was corrected may still hold a decision or an option the brief no longer has.
        status, body = self.call('api/answers', {'D9': answer('A', 5), 'D1': answer('Z', 5)})
        self.assertEqual((status, sorted(json.loads(body))), (200, ['D1']))
        record = json.loads(self.answers.read_text())
        self.assertEqual((record['answers'], record['unanswered']), ([], ['D1']), 'an option the brief does not offer answers nothing')
        local_time = dict(answer('A', 6), at='2026-01-15T12:06:00+02:00')
        for payload, reason in (([], 'object of answers'), (None, 'object of answers'), ({'D1': 'A'}, 'is an object'),
                                ({'D1': answer('A', 6, 'x' * 2001)}, 'at most'), ({'D1': {'choice': 7}}, 'option key'),
                                ({'D1': local_time}, 'is UTC')):
            with self.subTest(payload=str(payload)[:40]):
                status, body = self.call('api/answers', payload)
                self.assertEqual(status, 400)
                self.assertIn(reason, json.loads(body)['error'])
        self.assertEqual(json.loads(self.answers.read_text())['state']['D1']['choice'], 'Z', 'a refused save changes nothing')

    def test_sending_with_nothing_answered_is_refused_and_does_not_end_the_server(self):
        status, body = self.call('api/send', {})
        self.assertEqual(status, 400)
        self.assertIn('no decision is answered', json.loads(body)['error'])
        self.assertFalse(self.answers.exists())
        self.assertIsNone(self.server.poll(), 'a refused send does not end --once')

    def start_another(self):
        return subprocess.Popen(
            [sys.executable, str(SKILL / 'serve.py'), str(SKILL / 'example.json'), '--port', '0',
             '--answers', str(self.answers)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_a_second_server_on_the_same_answers_is_refused_and_names_the_first(self):
        second = self.start_another()
        said, refusal = second.communicate(timeout=30)
        self.assertEqual(second.returncode, 3)
        self.assertIn(f'process {self.server.pid}:', refusal)
        self.assertEqual(said, '', 'it never listened')
        self.call('api/answers', {'D1': answer('A', 5)})
        self.assertEqual(json.loads(self.answers.read_text())['answers'][0]['option'], 'A', 'the first server carries on')

    def test_a_server_that_ended_or_was_killed_leaves_the_answers_to_the_next(self):
        held = Path(f'{self.answers}.lock')
        self.assertEqual(held.read_text().strip(), str(self.server.pid))
        self.stop()
        self.assertFalse(held.exists(), 'a server that ends takes its lock file with it')
        for ending in ('kill', 'terminate'):
            with self.subTest(ending=ending):
                server = self.start_another()
                self.assertIn('serving', server.stdout.readline(), server.stderr)
                getattr(server, ending)()
                server.communicate(timeout=10)

    def test_sending_ends_a_server_started_with_once_and_tells_what_was_answered(self):
        self.call('api/answers', {'D1': answer('A', 5, ' ninety days is enough ')})
        status, body = self.call('api/send', {})
        self.assertEqual((status, json.loads(body)), (200, {'ok': True, 'answered': 1, 'unanswered': 0}))
        self.assertEqual(self.server.wait(timeout=10), 0)
        record = json.loads(self.answers.read_text())
        self.assertIsNotNone(record['sent'])
        self.assertIn('D1: A  (ninety days is enough)', self.server.stdout.read())


class Corrected(unittest.TestCase):
    """A brief corrected while it is served is taken up without a restart, and a broken correction is not."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'brief.json'
        self.answers = Path(directory.name) / 'brief.answers.json'
        self.brief = json.loads((SKILL / 'example.json').read_text())
        self.path.write_text(json.dumps(self.brief))
        self.now = 100.0
        self.served = serve.Brief(str(self.path), str(self.answers), clock=lambda: self.now)

    def rewrite(self, brief):
        """Write the brief and move both clocks on, as an edit a moment later would."""
        changed = self.path.stat().st_mtime_ns + 1_000_000_000
        self.path.write_text(json.dumps(brief))
        os.utime(self.path, ns=(changed, changed))
        self.now += 5

    def refresh(self):
        """Let the server look at the file, and return what it said about it."""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.served.refresh()
        return said.getvalue()

    def test_a_corrected_brief_is_served_under_a_new_build_and_keeps_the_answers_that_still_fit(self):
        first = self.served.build
        self.served.merge({'D1': answer('A', 5)}, 'here')
        self.brief['decisions'][0]['title'] = 'How long audit records are kept'
        self.rewrite(self.brief)
        self.assertIn('serving it as build', self.refresh())
        self.assertNotEqual(self.served.build, first, 'an open page learns from the build that it is out of date')
        self.assertIn(b'How long audit records are kept', self.served.page)
        self.assertEqual([a['option'] for a in self.served.answered()], ['A'])
        # The option that was chosen is withdrawn: the answer no longer counts, and the reader is asked again.
        self.brief['decisions'][0]['options'][0]['key'] = 'C'
        self.rewrite(self.brief)
        self.refresh()
        self.assertEqual(self.served.answered(), [])
        self.assertEqual(self.served.state['D1']['choice'], 'A', 'kept, so that the page can say the options changed')

    def test_a_correction_that_fails_the_checks_leaves_the_last_good_brief_in_place(self):
        first, page = self.served.build, self.served.page
        self.brief['decisions'][0]['today'] = 'It grows.'
        self.rewrite(self.brief)
        said = self.refresh()
        self.assertEqual((self.served.build, self.served.page), (first, page))
        self.assertIn('still serving the last good brief', said)

    def test_the_file_is_not_read_again_within_the_same_moment(self):
        first = self.served.build
        self.brief['decisions'][0]['title'] = 'Another title'
        self.rewrite(self.brief)
        self.now -= 5
        self.assertEqual(self.refresh(), '')
        self.assertEqual(self.served.build, first, 'requests that arrive together cost one look at the file')

    def test_a_server_started_again_carries_on_from_the_saved_answers(self):
        self.served.merge({'D1': answer('A', 5, 'so far')}, 'here')
        again = serve.Brief(str(self.path), str(self.answers), clock=lambda: self.now)
        self.assertEqual(again.state['D1']['note'], 'so far')
        self.assertEqual([a['option'] for a in again.answered()], ['A'])
