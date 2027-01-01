"""issue-ops holds a repository's labels to one standard and refuses an issue that is only a title."""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import SKILLS, skill_module

SKILL = SKILLS / 'issue-ops'
labels = skill_module('issue-ops', 'labels')
issue = skill_module('issue-ops', 'issue')
board = skill_module('issue-ops', 'board')

# A stand-in for gh: answers a listing from a file of canned replies and records every call it is given.
GH_STUB = r'''#!/usr/bin/env python3
import json, os, sys
state = os.environ['GH_STUB']
with open(os.path.join(state, 'calls'), 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\n')
replies = json.load(open(os.path.join(state, 'replies.json')))
args = sys.argv[1:]
if args[:2] == ['label', 'list']:
    print(json.dumps(replies['labels']))
elif args[:2] == ['issue', 'list']:
    print(json.dumps(replies['issues']))
elif args[:2] == ['issue', 'view']:
    print(json.dumps({'body': replies['body']}))
elif args[0] == 'api' and 'GET' in args:
    print('\n'.join(str(n) for n in replies['carriers']))
'''


def label(name, color='ededed', description=''):
    return {'name': name, 'color': color, 'description': description}


class Standard(unittest.TestCase):
    def setUp(self):
        self.standard = labels.load_standard()
        self.want = labels.standard_labels(self.standard)

    def test_every_value_has_a_colour_and_says_what_it_means(self):
        self.assertEqual(sorted(self.standard['families']), ['difficulty', 'impact', 'priority', 'size', 'status', 'type'])
        for name, look in self.want.items():
            with self.subTest(label=name):
                self.assertRegex(look['color'], r'^[0-9a-f]{6}$')
                self.assertGreater(len(look['description']), 10)
                self.assertLessEqual(len(look['description']), 100, 'GitHub cuts a label description at 100 characters')

    def test_size_is_what_the_work_touches_and_never_a_duration(self):
        for value, look in self.standard['families']['size']['values'].items():
            with self.subTest(size=value):
                self.assertNotRegex(look['description'], r'(?i)\b(hour|day|week|month)s?\b')

    def test_every_rename_ends_at_a_label_of_the_standard(self):
        for old, new in self.standard['renames'].items():
            with self.subTest(old=old):
                self.assertIn(new, self.want)
                self.assertNotIn(old, self.want, 'a label of the standard is never renamed away')

    def test_a_lane_label_is_a_number_and_a_name_or_the_owners(self):
        form = re.compile(self.standard['lane']['pattern'])
        for good in ('lane:1-foundation', 'lane:2-device-path', 'lane:12-release-ci', 'lane:owner'):
            self.assertTrue(form.fullmatch(good), good)
        for bad in ('lane:1', 'lane:a', 'lane:accounts-auth', 'lane:2-Device', 'lane:2-', 'lane:'):
            self.assertFalse(form.fullmatch(bad), bad)


class Plan(unittest.TestCase):
    def setUp(self):
        self.standard = labels.load_standard()
        self.want = labels.standard_labels(self.standard)

    def at_standard(self):
        return [label(name, look['color'], look['description']) for name, look in self.want.items()]

    def test_a_repository_at_the_standard_needs_nothing(self):
        planned = labels.plan(self.at_standard() + [label('lane:1-foundation'), label('full-ci')], self.standard)
        self.assertEqual(labels.changes(planned), 0)
        self.assertEqual((planned['unknown'], planned['lanes']), ([], []))

    def test_a_different_spelling_is_renamed_and_the_rest_is_created(self):
        planned = labels.plan([label('P0'), label('P1'), label('tracking'), label('full-ci')], self.standard)
        self.assertEqual(planned['rename'], [('P0', 'priority:P0'), ('P1', 'priority:P1'), ('tracking', 'type:tracker')])
        self.assertEqual(planned['merge'], [])
        self.assertNotIn('priority:P0', planned['create'], 'a rename makes the label: it is not created as well')
        self.assertIn('priority:P2', planned['create'])
        self.assertEqual(len(planned['create']), len(self.want) - 3)

    def test_a_rename_onto_a_label_that_is_there_moves_its_issues(self):
        planned = labels.plan([label('bug'), label('type:bug'), label('needs-decision'), label('needs-owner')], self.standard)
        self.assertIn(('bug', 'type:bug'), planned['merge'], 'the standard label exists already')
        self.assertEqual([pair for pair in planned['rename'] if pair[1] == 'status:needs-owner'],
                         [('needs-decision', 'status:needs-owner')])
        self.assertIn(('needs-owner', 'status:needs-owner'), planned['merge'], 'the second spelling joins the first')

    def test_a_label_with_the_wrong_colour_or_meaning_is_updated(self):
        existing = self.at_standard()
        for entry in existing:
            if entry['name'] == 'size:M':
                entry['description'] = 'Estimated original scope roughly three to five engineering days'
            if entry['name'] == 'priority:P1':
                entry['color'] = 'FFFFFF'
        planned = labels.plan(existing, self.standard)
        self.assertEqual(planned['update'], ['priority:P1', 'size:M'])
        self.assertEqual(labels.changes(planned), 2)

    def test_what_the_standard_does_not_have_is_left_alone_and_listed(self):
        existing = self.at_standard() + [label('status:on-branch'), label('impact:severe'), label('area:storage'),
                                         label('lane:1'), label('lane:a'), label('lane:3-session-protocol')]
        planned = labels.plan(existing, self.standard)
        self.assertEqual(labels.changes(planned), 0)
        self.assertEqual(planned['unknown'], ['impact:severe', 'status:on-branch'], 'a family outside the standard is not its business')
        self.assertEqual(planned['lanes'], ['lane:1', 'lane:a'])

    def test_a_lane_is_renamed_once_it_is_given_a_name_and_a_label_can_be_left_out(self):
        existing = self.at_standard() + [label('lane:1'), label('lane:a'), label('bug')]
        planned = labels.plan(existing, self.standard, lanes={'lane:1': 'lane:1-foundation'}, skip=['bug'])
        self.assertEqual(planned['rename'], [('lane:1', 'lane:1-foundation')])
        self.assertEqual(planned['lanes'], ['lane:a'])
        self.assertEqual(planned['merge'], [], 'bug was left out')

    def test_held_renames_are_not_made_and_their_labels_are_not_created_instead(self):
        planned = labels.hold_renames(labels.plan([label('P1'), label('bug'), label('type:bug')], self.standard))
        self.assertEqual((planned['rename'], planned['merge']), ([], []))
        self.assertEqual(planned['held'], [('P1', 'priority:P1'), ('bug', 'type:bug')])
        self.assertNotIn('priority:P1', planned['create'], 'the rename will make it: a second label is not made now')
        self.assertIn('priority:P2', planned['create'])

    def test_a_lane_rename_is_refused_unless_it_names_a_lane(self):
        self.assertEqual(labels.lane_renames(['lane:1=lane:1-foundation'], self.standard), ({'lane:1': 'lane:1-foundation'}, None))
        for bad, reason in (('lane:1=lane:one', 'is not a lane label'), ('lane:1', 'OLD=NEW'), ('bug=lane:1-bugs', 'a lane label on the left')):
            with self.subTest(pair=bad):
                renames, refusal = labels.lane_renames([bad], self.standard)
                self.assertIsNone(renames)
                self.assertIn(reason, refusal)


class Audit(unittest.TestCase):
    def setUp(self):
        self.standard = labels.load_standard()

    def issue(self, number, *names):
        return {'number': number, 'title': f'Issue {number}', 'labels': [{'name': name} for name in names]}

    def test_a_work_item_with_one_of_each_and_a_lane_is_complete(self):
        whole = self.issue(1, 'priority:P1', 'impact:high', 'size:M', 'difficulty:low', 'lane:2-device-path', 'status:ready', 'full-ci')
        self.assertEqual(labels.audit([whole], self.standard), [])

    def test_each_missing_or_doubled_label_is_named(self):
        found = labels.audit([
            self.issue(2, 'priority:P1', 'size:M', 'lane:2-device-path'),
            self.issue(3, 'priority:P1', 'priority:P2', 'impact:low', 'size:S', 'difficulty:low', 'lane:1'),
            self.issue(4, 'priority:P2', 'impact:low', 'size:S', 'difficulty:low', 'lane:1-a', 'lane:2-b', 'status:ready', 'status:blocked'),
            self.issue(5),
        ], self.standard)
        self.assertEqual(found, [
            (2, 'Issue 2', ['no impact', 'no difficulty']),
            (3, 'Issue 3', ['more than one priority']),
            (4, 'Issue 4', ['more than one status', 'more than one lane']),
            (5, 'Issue 5', ['no priority', 'no impact', 'no size', 'no difficulty', 'no lane']),
        ])

    def test_a_lane_label_in_any_form_is_the_issues_lane(self):
        old_form = self.issue(8, 'priority:P1', 'impact:high', 'size:M', 'difficulty:low', 'lane:a')
        self.assertEqual(labels.audit([old_form], self.standard), [], 'the plan, not the audit, says a lane label needs a name')

    def test_a_tracker_a_design_and_a_decision_need_no_size_or_difficulty(self):
        for kind in ('tracker', 'design', 'decision'):
            with self.subTest(type=kind):
                item = self.issue(6, 'priority:P1', 'impact:high', 'lane:owner', f'type:{kind}')
                self.assertEqual(labels.audit([item], self.standard), [])
        bug = self.issue(7, 'priority:P1', 'impact:high', 'lane:owner', 'type:bug')
        self.assertEqual(labels.audit([bug], self.standard)[0][2], ['no size', 'no difficulty'])


class Commands(unittest.TestCase):
    """labels.py and issue.py through a stand-in for gh that records what it was asked."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        stub = self.state / 'gh'
        stub.write_text(GH_STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        self.replies = {'labels': [label('P1'), label('bug'), label('type:bug'), label('lane:1')], 'issues': [], 'carriers': [7, 9],
                        'body': ''}

    def run_script(self, script, *args, stdin=None):
        (self.state / 'replies.json').write_text(json.dumps(self.replies))
        env = dict(os.environ, GH_STUB=str(self.state), PATH=f'{self.state}{os.pathsep}{os.environ["PATH"]}')
        return subprocess.run([sys.executable, str(SKILL / script), *args], capture_output=True, text=True, timeout=60,
                              check=False, env=env, input=stdin)

    def calls(self):
        log = self.state / 'calls'
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def test_a_plan_lists_every_change_and_makes_none(self):
        run = self.run_script('labels.py', 'plan', 'example-org/orders')
        self.assertEqual(run.returncode, 0, run.stderr)
        for line in ('rename   P1 -> priority:P1', 'merge    bug -> type:bug', 'create   size:M',
                     'lane     lane:1   (name it: --lane lane:1=lane:<number>-<name>)'):
            self.assertIn(line, run.stdout)
        self.assertIn('unnamed lane labels left alone', run.stdout.splitlines()[-1])
        self.assertEqual([call[:2] for call in self.calls()], [['label', 'list']], 'a plan only reads')

    def test_apply_renames_moves_creates_and_deletes_in_that_order(self):
        run = self.run_script('labels.py', 'apply', 'example-org/orders', '--lane', 'lane:1=lane:1-foundation')
        self.assertEqual(run.returncode, 0, run.stderr)
        calls = self.calls()
        self.assertIn(['label', 'edit', 'P1', '-R', 'example-org/orders', '--name', 'priority:P1', '--color', 'd93f0b', '--description',
                       'Next: correctness, data integrity, security, a release blocker or a critical path'], calls)
        self.assertIn(['label', 'edit', 'lane:1', '-R', 'example-org/orders', '--name', 'lane:1-foundation', '--color', '1d76db'], calls,
                      'a lane keeps its own description')
        added = [call for call in calls if call[0] == 'api' and 'POST' in call]
        self.assertEqual([call[3] for call in added], ['repos/example-org/orders/issues/7/labels', 'repos/example-org/orders/issues/9/labels'])
        self.assertTrue(all('labels[]=type:bug' in call for call in added))
        deleted = calls.index(['label', 'delete', 'bug', '-R', 'example-org/orders', '--yes'])
        self.assertGreater(deleted, calls.index(added[-1]), 'the old label goes only after its issues have the new one')
        self.assertIn('merged   bug -> type:bug (2 issues and pull requests)', run.stdout)

    def test_an_additive_apply_creates_and_updates_and_renames_nothing(self):
        run = self.run_script('labels.py', 'apply', 'example-org/orders', '--additive')
        self.assertEqual(run.returncode, 0, run.stderr)
        calls = self.calls()
        self.assertFalse([call for call in calls if '--name' in call or call[:2] == ['label', 'delete'] or call[0] == 'api'],
                         'nothing is renamed, moved or deleted')
        self.assertIn(['label', 'create', 'size:M', '-R', 'example-org/orders', '--color', '80ccff', '--description',
                       'One package or component, with its tests'], calls)
        self.assertNotIn('priority:P1', [call[2] for call in calls if call[:2] == ['label', 'create']])
        self.assertIn('held     P1 -> priority:P1', self.run_script('labels.py', 'plan', 'example-org/orders', '--additive').stdout)

    def test_a_lane_name_that_is_not_one_is_refused_before_anything_is_read(self):
        run = self.run_script('labels.py', 'apply', 'example-org/orders', '--lane', 'lane:1=lane:one')
        self.assertEqual(run.returncode, 64)
        self.assertIn('is not a lane label', run.stderr)
        self.assertEqual(self.calls(), [])

    def test_an_audit_names_each_incomplete_issue_and_fails(self):
        self.replies['issues'] = [{'number': 12, 'title': 'Delete old audit rows', 'labels': [{'name': 'priority:P1'}]}]
        run = self.run_script('labels.py', 'audit', 'example-org/orders')
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn('#12  no impact, no size, no difficulty, no lane  |  Delete old audit rows', run.stdout)
        self.assertIn('1 of 1 open issues lack a label they need', run.stdout)

    def test_an_issue_on_github_is_checked_through_gh(self):
        self.replies['body'] = 'Fix it.'
        run = self.run_script('issue.py', 'check', 'example-org/orders', '412')
        self.assertEqual(run.returncode, 2)
        self.assertIn('example-org/orders#412: 4 gap(s); the issue cannot be done from its own text', run.stderr)
        self.assertEqual(self.calls(), [['issue', 'view', '412', '-R', 'example-org/orders', '--json', 'body']])


class Board(unittest.TestCase):
    """board.py turns a repository's open issues into a report the html-report skill renders."""

    def setUp(self):
        self.standard = labels.load_standard()
        self.issues = [
            {'number': 412, 'title': 'Page the History query', 'url': 'https://github.com/example-org/orders/issues/412',
             'labels': [{'name': name} for name in ('priority:P1', 'impact:high', 'size:M', 'difficulty:low', 'lane:2-store',
                                                    'status:ready', 'area:history', 'full-ci')]},
            {'number': 413, 'title': 'Load older rows on scroll', 'url': 'https://github.com/example-org/orders/issues/413',
             'labels': [{'name': name} for name in ('priority:P0', 'size:S', 'lane:10-web', 'status:blocked', 'area:web')]},
            {'number': 414, 'title': 'Decide how long rows are kept', 'url': 'https://github.com/example-org/orders/issues/414',
             'labels': [{'name': name} for name in ('priority:P1', 'impact:high', 'lane:owner', 'type:decision')]},
        ]

    def test_every_label_family_in_use_is_a_field_in_the_standards_order(self):
        source = board.report('example-org/orders', self.issues, self.standard, '2026-01-15')
        block = source['sections'][0]['blocks'][0]
        self.assertEqual(block['fields'], {
            'lane': ['2-store', '10-web', 'owner'], 'status': ['ready', 'blocked'], 'priority': ['P0', 'P1'], 'impact': ['high'],
            'size': ['S', 'M'], 'difficulty': ['low'], 'type': ['decision'], 'area': ['history', 'web']})
        self.assertEqual(block['group_by'], 'lane')
        self.assertEqual(block['cards'][0], {'title': 'Page the History query', 'ref': '#412',
                                             'url': 'https://github.com/example-org/orders/issues/412',
                                             'fields': {'priority': 'P1', 'impact': 'high', 'size': 'M', 'difficulty': 'low',
                                                        'lane': '2-store', 'status': 'ready', 'area': 'history'}})
        self.assertEqual(board.report('example-org/orders', self.issues, self.standard, '2026-01-15', 'status')
                         ['sections'][0]['blocks'][0]['group_by'], 'status')

    def test_it_says_where_work_stands_and_lists_the_issues_that_lack_a_label(self):
        source = board.report('example-org/orders', self.issues, self.standard, '2026-01-15')
        self.assertIn('`example-org/orders` has 3 open issues, as read from GitHub on 2026-01-15. '
                      'By status: 1 ready, 1 blocked, 1 with no status. 1 lack a label', source['summary'])
        self.assertEqual([section['id'] for section in source['sections']], ['board', 'incomplete'])
        self.assertEqual(source['sections'][1]['blocks'][0]['items'],
                         [{'lead': '#413 Load older rows on scroll', 'text': 'No impact, no difficulty.'}])

    def test_the_html_report_skill_renders_what_it_writes(self):
        renderer = skill_module('html-report', 'render')
        for issues in (self.issues, self.issues[:1], []):
            with self.subTest(issues=len(issues)):
                source = board.report('example-org/orders', issues, self.standard, '2026-01-15')
                self.assertEqual(renderer.gaps(source), [])
                self.assertIn('example-org/orders: open issues', renderer.render(source))
        self.assertIn('has no open issue', board.report('example-org/orders', [], self.standard, '2026-01-15')['summary'])

    def test_a_repository_labelled_before_the_standard_still_gets_a_board(self):
        issues = [{'number': 7, 'title': 'Fix the reader', 'url': 'https://github.com/example-org/orders/issues/7',
                   'labels': [{'name': 'lane:a'}, {'name': 'workflow:review'}, {'name': 'bug'}]},
                  {'number': 8, 'title': 'Fix the writer', 'url': 'https://github.com/example-org/orders/issues/8',
                   'labels': [{'name': 'lane:b'}, {'name': 'workflow:in-flight'}]},
                  {'number': 9, 'title': 'Untagged', 'url': 'https://github.com/example-org/orders/issues/9', 'labels': []}]
        block = board.report('example-org/orders', issues, self.standard, '2026-01-15')['sections'][0]['blocks'][0]
        self.assertEqual(block['fields'], {'lane': ['a', 'b'], 'workflow': ['in-flight', 'review']})
        self.assertEqual(block['cards'][2]['fields'], {})


COMPLETE = '''## Why

Support cannot answer a dispute about an order older than a year, because the History tab times out on it.

## Current state (checked 2026-01-15)

`GET /orders/88121/history` returns 3,904 rows in 4.1 s (`internal/history/handler.go:41`); nothing pages the query.

## Do

1. Add `LIMIT` and `OFFSET` to the query in `internal/history/store.go`; the store test shows 50 rows a page.
2. Load the next page as the tab scrolls.

## Acceptance criteria

- [ ] Opening an order with 3,904 audit rows takes under 200 ms on staging (`make bench-history`).
'''


class WorkItem(unittest.TestCase):
    def test_a_complete_issue_passes_and_the_empty_template_does_not(self):
        self.assertEqual(issue.gaps(COMPLETE), [])
        empty = issue.gaps(issue.TEMPLATE)
        self.assertEqual(len(empty), 5, empty)
        self.assertTrue(any('`## Why` has 0 characters' in line for line in empty), 'a comment is not content')

    def test_each_missing_part_is_named(self):
        cases = {
            '`## Why` is missing': lambda body: body.replace('## Why', '## Reason'),
            '`## Why` has': lambda body: body.replace(body[body.index('Support'):body.index('## Current')], 'Slow.\n\n'),
            'says when it was checked': lambda body: body.replace(' (checked 2026-01-15)', ''),
            '`## Do` lists numbered steps': lambda body: body.replace('1. Add', 'Add').replace('2. Load', 'Load'),
            '`## Do` is missing': lambda body: body.replace('## Do', '## Steps'),
            'at least one box to tick': lambda body: body.replace('- [ ] ', '- '),
            '`## Acceptance criteria` is missing': lambda body: body.replace('## Acceptance criteria', '## Done when'),
        }
        for name, spoil in cases.items():
            with self.subTest(missing=name):
                found = issue.gaps(spoil(COMPLETE))
                self.assertTrue(any(name in line for line in found), found)

    def test_the_command_checks_a_file_and_prints_the_template(self):
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / 'issue.md'
            body.write_text(COMPLETE)
            script = [sys.executable, str(SKILL / 'issue.py')]
            self.assertEqual(subprocess.run([*script, 'check', str(body)], capture_output=True, timeout=30, check=False).returncode, 0)
            thin = subprocess.run([*script, 'check', '-'], input='Fix it.', capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(thin.returncode, 2)
            self.assertIn('-: 4 gap(s)', thin.stderr)
            printed = subprocess.run([*script, 'template'], capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual((printed.returncode, printed.stdout), (0, issue.TEMPLATE))
            self.assertEqual(subprocess.run([*script], capture_output=True, timeout=30, check=False).returncode, 64)
