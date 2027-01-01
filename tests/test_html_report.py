"""The HTML report renders a complete report, refuses one that is only its headings, and is served at a link."""
import contextlib
import copy
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from tests.support import SKILLS, Balance, skill_module

SKILL = SKILLS / 'html-report'
render = skill_module('html-report', 'render')
serve = skill_module('html-report', 'serve')
brief = skill_module('decision-brief', 'render')


class Report(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((SKILL / 'example.json').read_text())

    def page(self):
        page = render.render(self.report)
        parser = Balance()
        parser.feed(page)
        self.assertEqual(parser.errors, [], 'a tag closed out of order')
        self.assertEqual(parser.open, [], 'a tag left open')
        return page, ' '.join(parser.text)

    def test_the_example_is_a_report_a_reader_can_read_from(self):
        self.assertEqual(render.gaps(self.report), [])

    def test_the_page_opens_with_the_answer_and_carries_every_block(self):
        page, text = self.page()
        self.assertLess(page.index('takes about four seconds to open'), page.index('<section class="sec"'),
                        'the summary comes before the first section')
        for shown in ('What happens today', 'Opening order 88121', 'Today', 'After', 'LIMIT 50 OFFSET $2',
                      'This does not bound the table', 'The History tab loads every row an order has.',
                      'needs a decision', 'Audit rows', '55 ms', 'Evidence and limits', 'What this rests on',
                      'Not checked', 'Production timings: only staging was measured'):
            self.assertIn(shown, text)
        self.assertIn('<ol class="items">', page, 'an ordered list of findings is numbered')
        self.assertIn('<aside class="note warning">', page)
        self.assertIn('<span class="status reported">reported</span>', page)
        for fetched in ('<link', 'src=', '@import'):
            self.assertNotIn(fetched, page, 'the report is one file: nothing is fetched')

    def test_the_list_beside_the_text_names_every_section_and_a_short_report_has_none(self):
        page, _ = self.page()
        self.assertIn('<body class="">', page)
        for ident in ('what-happens', 'the-fix', 'findings', 'timings', 'limits'):
            self.assertIn(f'<li><a href="#{ident}">', page)
            self.assertIn(f'<section class="sec" id="{ident}">', page, 'each link has its section')
        self.report['sections'] = self.report['sections'][:2]
        self.assertIn('<body class="nonav">', render.render(self.report), 'two sections need no list')

    def test_a_report_with_nothing_to_rest_on_has_no_limits_section(self):
        del self.report['evidence'], self.report['not_checked']
        page, _ = self.page()
        self.assertNotIn('id="limits"', page)
        self.assertNotIn('href="#limits"', page)

    def test_the_page_carries_its_own_script_and_style_after_the_shared_stylesheet(self):
        page, _ = self.page()
        base = (SKILL / 'reportkit/base.css').read_text()
        self.assertIn(base + (SKILL / 'page.css').read_text(), page)
        self.assertIn((SKILL / 'page.js').read_text(), page)
        data = json.loads(page.split('id="report-data">', 1)[1].split('</script>', 1)[0])
        self.assertEqual(data, {'build': render.build(self.report)}, 'the page knows which rendering it is')
        decisions = json.loads((SKILLS / 'decision-brief/example.json').read_text())
        self.assertIn(base + (SKILLS / 'decision-brief/page.css').read_text(), brief.render(decisions),
                      'every report starts from the one stylesheet')

    def test_a_report_that_is_only_its_headings_is_refused_by_name(self):
        def fix(report):
            """The blocks of the example's second section: a comparison, a text and a note."""
            return report['sections'][1]['blocks']

        cases = {
            '`title` is required': lambda r: r.pop('title'),
            '`date` is the day': lambda r: r.update(date='January'),
            '`summary` has 9 characters': lambda r: r.update(summary='It works.'),
            '`sections` lists at least one': lambda r: r.update(sections=[]),
            'section ids repeat': lambda r: r['sections'][1].update(id='what-happens'),
            'a name the page uses': lambda r: r['sections'][0].update(id='limits'),
            'letters, digits': lambda r: r['sections'][0].update(id='what happens'),
            'section the-fix: `title` is required': lambda r: r['sections'][1].pop('title'),
            'a section with none is a heading': lambda r: r['sections'][1].update(blocks=[]),
            'section the-fix block 1: `type` is one of': lambda r: fix(r)[0].update(type='chart'),
            'section the-fix block 1: `after` needs': lambda r: fix(r)[0].pop('after'),
            'section the-fix block 2: `text` is required': lambda r: fix(r)[1].update(text=' '),
            'section the-fix block 3: `kind` is one of': lambda r: fix(r)[2].update(kind='danger'),
            'section what-happens block 2: `example` needs a `text` or `code`': lambda r: r['sections'][0]['blocks'][1].pop('code'),
            'section findings block 1 item 2: an item needs a `lead`': lambda r: r['sections'][2]['blocks'][0]['items'][1].pop('text'),
            'section timings block 1 row 3: a row is one text for each of the 4 columns': lambda r: r['sections'][3]['blocks'][0]['rows'][2].pop(),
            'section timings block 1: `columns` names': lambda r: r['sections'][3]['blocks'][0].update(columns=[]),
            'report: evidence `status` is one of': lambda r: r['evidence'][0].update(status='certain'),
            'report: `not_checked` is a list of text': lambda r: r.update(not_checked='nothing'),
        }
        for name, spoil in cases.items():
            with self.subTest(wrong=name):
                report = copy.deepcopy(self.report)
                spoil(report)
                found = render.gaps(report)
                self.assertTrue(any(name in line for line in found), found)

    def test_text_from_the_report_is_escaped_and_cannot_close_the_pages_elements(self):
        self.report['title'] = 'Slow </script><script>alert(1)</script> & co'
        self.report['sections'][3]['blocks'][0]['rows'][0][0] = '<b>88121</b>'
        page, _ = self.page()
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertIn('Slow &lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt; &amp; co', page)
        self.assertIn('<td>&lt;b&gt;88121&lt;/b&gt;</td>', page)
        self.assertEqual(page.count('</script>'), 2, 'the data element and the script, and no third')

    def test_the_command_writes_nothing_and_lists_every_gap_for_a_thin_report(self):
        thin = {'title': 'Status', 'date': '2026-01-15', 'summary': 'Fine.',
                'sections': [{'id': f's{n}', 'title': 'x', 'blocks': []} for n in range(1, 4)]}
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'report.json', Path(directory) / 'report.html'
            source.write_text(json.dumps(thin))
            run = subprocess.run([sys.executable, str(SKILL / 'render.py'), str(source), str(target)],
                                 capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertFalse(target.exists(), 'a report with gaps renders nothing')
            self.assertIn('4 gap(s); the report is not complete as written', run.stderr)
            for section in ('s1', 's2', 's3'):
                self.assertIn(f'section {section}', run.stderr)

    def test_the_command_writes_the_report_for_a_complete_one(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'report.html'
            run = subprocess.run([sys.executable, str(SKILL / 'render.py'), str(SKILL / 'example.json'), str(target)],
                                 capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(target.read_text().startswith('<!DOCTYPE html>'))


class Board(unittest.TestCase):
    """A board block shows many items of one kind as cards, in groups the reader can change."""

    def setUp(self):
        self.report = json.loads((SKILL / 'example.json').read_text())
        self.board = {'type': 'board', 'group_by': 'status',
                      'fields': {'status': ['ready', 'blocked'], 'lane': ['1-api', '2-store']},
                      'cards': [
                          {'title': 'Page the History query', 'ref': '#412', 'url': 'https://example.com/i/412',
                           'fields': {'status': 'blocked', 'lane': '2-store'}, 'text': 'Waits on #409.'},
                          {'title': 'Load older rows on scroll', 'ref': '#413', 'fields': {'status': 'ready', 'lane': '1-api'}},
                          {'title': 'Retire the <old> export', 'fields': {'status': 'parked'}},
                          {'title': 'Write the runbook'},
                      ]}
        self.report['sections'].append({'id': 'work', 'title': 'Open work', 'blocks': [self.board]})

    def page(self):
        self.assertEqual(render.gaps(self.report), [])
        page = render.render(self.report)
        parser = Balance()
        parser.feed(page)
        self.assertEqual((parser.errors, parser.open), ([], []))
        return page

    def test_cards_are_grouped_in_the_fields_order_then_other_values_then_none(self):
        page = self.page()
        groups = [(value, int(count)) for value, count in
                  re.findall(r'<section class="col" data-value="([^"]*)"><h3>[^<]* <span class="n">(\d+)</span>', page)]
        self.assertEqual(groups, [('ready', 1), ('blocked', 1), ('parked', 1), ('', 1)])
        self.assertIn('<h3>None <span class="n">1</span></h3>', page, 'cards with no value for the field come last')
        self.assertIn('<body class="wide">', page, 'a page with a board is not held to the width of text')

    def test_a_card_carries_its_fields_its_link_and_its_text(self):
        page = self.page()
        self.assertIn('<article class="bcard" data-n="0" data-f-status="blocked" data-f-lane="2-store">', page)
        self.assertIn('<a href="https://example.com/i/412" target="_blank" rel="noopener noreferrer">#412</a> '
                      '<strong>Page the History query</strong>', page)
        self.assertIn('<span class="mark" data-chip="lane"><span class="of">lane</span> 2-store</span>', page, 'a chip names its field')
        self.assertIn('<p>Waits on #409.</p>', page)
        self.assertIn('Retire the &lt;old&gt; export', page)
        self.assertIn('<article class="bcard" data-n="3" data-f-status="" data-f-lane="">', page, 'a card may have no fields at all')

    def test_the_reader_can_group_by_any_field_and_filter_by_the_values_in_use(self):
        page = self.page()
        self.assertIn('<select class="bgroup"><option value="status" selected>Status</option><option value="lane">Lane</option></select>', page)
        self.assertIn('<select class="bfilter" data-field="status"><option value="">All</option><option value="ready">ready</option>'
                      '<option value="blocked">blocked</option><option value="parked">parked</option></select>', page)
        order = page.split('data-fields="', 1)[1].split('"', 1)[0]
        self.assertEqual(json.loads(html.unescape(order)), self.board['fields'], 'the script regroups in the same order')

    def test_a_board_that_does_not_hold_together_is_refused_by_name(self):
        cases = {
            '`group_by` names one of the fields': lambda b: b.update(group_by='priority'),
            '`fields` maps each field': lambda b: b.update(fields={'Status': ['ready']}),
            '`cards` lists at least one card': lambda b: b.update(cards=[]),
            'card 2: a card needs a `title`': lambda b: b['cards'][1].pop('title'),
            'card 1: `fields` gives a text value for fields the board names': lambda b: b['cards'][0]['fields'].update(size='M'),
            'card 1: `url` is an http or https address': lambda b: b['cards'][0].update(url='javascript:alert(1)'),
        }
        for name, spoil in cases.items():
            with self.subTest(wrong=name):
                report = copy.deepcopy(self.report)
                spoil(report['sections'][-1]['blocks'][0])
                found = render.gaps(report)
                self.assertTrue(any(name in line and 'section work block 1' in line for line in found), found)


class Served(unittest.TestCase):
    """serve.py gives the report to whoever holds the link, until it is told to stop."""

    def setUp(self):
        self.server = subprocess.Popen(
            [sys.executable, str(SKILL / 'serve.py'), str(SKILL / 'example.json'), '--port', '0', '--token', 'link'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(self.stop)
        first = self.server.stdout.readline()
        self.assertIn('serving "Orders service: why the History tab slowed down" at ', first)
        self.url = first.split(' at ', 1)[1].strip()

    def stop(self):
        if self.server.poll() is None:
            self.server.terminate()
        self.server.wait(timeout=10)
        self.server.stdout.close()

    def read(self, url):
        with urllib.request.urlopen(url, timeout=10) as reply:
            return reply.status, reply.read().decode()

    def test_the_report_is_at_the_link_and_nowhere_else(self):
        self.assertTrue(self.url.startswith('http://127.0.0.1:'), 'loopback unless told otherwise')
        status, page = self.read(self.url)
        self.assertEqual(status, 200)
        self.assertIn('Findings, most important first', page)
        example = json.loads((SKILL / 'example.json').read_text())
        self.assertEqual(self.read(self.url + 'api/build'), (200, render.build(example)))
        self.assertEqual(self.read(self.url[:-1])[0], 200, 'the link without its last slash leads to the report')
        for elsewhere in (self.url.replace('/link/', '/'), self.url.replace('/link/', '/guess/'), self.url + 'api/answers'):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(elsewhere, timeout=10)
            self.assertEqual(refused.exception.code, 404)
            refused.exception.close()

    def test_it_takes_nothing_from_a_reader(self):
        request = urllib.request.Request(self.url + 'api/build', data=b'{}', method='POST')
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(refused.exception.code, 501)
        refused.exception.close()

    def test_it_runs_until_it_is_told_to_stop(self):
        self.assertIsNone(self.server.poll())
        self.server.terminate()
        self.assertEqual(self.server.wait(timeout=10), 0)


class Corrected(unittest.TestCase):
    """A report corrected while it is served is taken up without a restart, and a broken correction is not."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'report.json'
        self.report = json.loads((SKILL / 'example.json').read_text())
        self.path.write_text(json.dumps(self.report))
        self.now = 100.0
        self.served = serve.server.Source(str(self.path), render, 'report', clock=lambda: self.now)

    def rewrite(self, report):
        """Write the report and move both clocks on, as an edit a moment later would."""
        changed = self.path.stat().st_mtime_ns + 1_000_000_000
        self.path.write_text(json.dumps(report))
        os.utime(self.path, ns=(changed, changed))
        self.now += 5

    def refresh(self):
        """Let the server look at the file, and return whether it took it and what it said."""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            taken = self.served.refresh()
        return taken, said.getvalue()

    def test_a_corrected_report_is_served_under_a_new_build(self):
        first = self.served.build
        self.report['sections'][0]['title'] = 'What a support agent sees'
        self.rewrite(self.report)
        taken, said = self.refresh()
        self.assertTrue(taken)
        self.assertIn('serving it as build', said)
        self.assertNotEqual(self.served.build, first, 'an open page learns from the build that it is out of date')
        self.assertIn(b'What a support agent sees', self.served.page)

    def test_a_correction_that_fails_the_checks_leaves_the_last_good_report_in_place(self):
        first, page = self.served.build, self.served.page
        self.report['summary'] = 'Slow.'
        self.rewrite(self.report)
        taken, said = self.refresh()
        self.assertFalse(taken)
        self.assertEqual((self.served.build, self.served.page), (first, page))
        self.assertIn('still serving the last good report', said)
        self.path.write_text('{"title": ')
        self.now += 5
        self.assertIn('cannot be read', self.refresh()[1], 'a file caught half written is left for the next look')
        self.assertEqual(self.served.build, first)
