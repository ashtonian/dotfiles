#!/usr/bin/env python3
"""Write a repository's open issues as a board, for the html-report skill to render.

    board.py OWNER/REPO [--group FIELD] > report.json

It reads the open issues through `gh` and prints an html-report source: where work stands in a few sentences, a
board with one card for each open issue, and the issues that lack a label a work item needs. Each label family of
the standard is a field the reader can group and filter the cards by: lane, status, priority, impact, size,
difficulty and type. So is any other `family:value` family the repository uses with more than one value, such as
`area`. The board opens grouped by lane, or by --group.

Labels are the only record it reads. A card shows what is set, right or wrong, and nothing is kept between runs:
run it again for the board as it is now.

Exit status: 0 written; 64 usage; 70 `gh` failed.
"""
import argparse
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import labels  # the module beside this file

# The fields in the order a reader most often wants them, ahead of any the repository adds.
FIRST = ('lane', 'status', 'priority', 'impact', 'size', 'difficulty', 'type')
MOST_LISTED = 60     # the most incomplete issues listed under the board; the audit command lists them all


def lane_order(value):
    """Lanes by their number, then the ones without, then the owner's."""
    number = re.match(r'(\d+)', value)
    return (value == 'owner', number is None, int(number.group(1)) if number else 0, value)


def fields_of(issues, standard):
    """Each field a card can be grouped by, with its values in order, and each issue's value for it."""
    held = []
    seen = {}
    for issue in issues:
        mine = {}
        for entry in issue.get('labels') or []:
            family, found, value = entry['name'].partition(':')
            if found and value and family not in mine:
                mine[family] = value
                seen.setdefault(family, set()).add(value)
        held.append(mine)
    fields = {}
    for family in FIRST:
        if family not in seen:
            continue
        if family == 'lane':
            fields[family] = sorted(seen[family], key=lane_order)
        else:
            order = list(standard['families'][family]['values'])
            fields[family] = [v for v in order if v in seen[family]] + sorted(seen[family] - set(order))
    for family in sorted(seen):
        # A family with one value tells a reader nothing when grouped or filtered by.
        if family not in fields and len(seen[family]) > 1 and re.fullmatch(r'[a-z][a-z0-9-]*', family):
            fields[family] = sorted(seen[family])
    return fields, [{name: value for name, value in mine.items() if name in fields} for mine in held]


KEEPS_NOTHING = 'The board shows what the labels say today. It keeps nothing: run it again for the board as it is then.'


def summary(repo, issues, fields, held, incomplete, today):
    count = len(issues)
    if not count:
        return f'`{repo}` has no open issue, as read from GitHub on {today}.\n\n{KEEPS_NOTHING}'
    text = f'`{repo}` has {count} open issue{"" if count == 1 else "s"}, as read from GitHub on {today}.'
    if 'status' in fields:
        by = {value: sum(1 for mine in held if mine.get('status') == value) for value in fields['status']}
        none = sum(1 for mine in held if 'status' not in mine)
        parts = [f'{number} {value}' for value, number in by.items()] + ([f'{none} with no status'] if none else [])
        text += f' By status: {", ".join(parts)}.'
    else:
        text += ' None carries a status label.'
    if incomplete:
        text += (f' {len(incomplete)} lack a label a work item needs (a priority, an impact, a size, a difficulty or a lane) '
                 'and are listed under the board.')
    else:
        text += ' Every one carries a priority, an impact, a size, a difficulty and a lane.'
    return f'{text}\n\n{KEEPS_NOTHING}'


def report(repo, issues, standard, today, group=None):
    """The html-report source for a repository's open issues."""
    fields, held = fields_of(issues, standard)
    incomplete = labels.audit(issues, standard)
    if not fields:
        fields = {'status': []}
    first = group if group in fields else next(iter(fields))
    cards = [{'title': issue['title'], 'ref': f'#{issue["number"]}', 'url': issue['url'], 'fields': mine}
             for issue, mine in zip(issues, held)]
    board = {'type': 'board', 'fields': fields, 'group_by': first, 'cards': cards}
    sections = [{'id': 'board', 'title': 'Open issues', 'blocks': [board if cards else {'type': 'text', 'text': 'No issue is open.'}]}]
    if incomplete:
        items = [{'lead': f'#{number} {title}', 'text': ', '.join(wrong).capitalize() + '.'}
                 for number, title, wrong in incomplete[:MOST_LISTED]]
        blocks = [{'type': 'list', 'items': items}]
        if len(incomplete) > MOST_LISTED:
            blocks.append({'type': 'note', 'text': f'The first {MOST_LISTED} of {len(incomplete)} are listed. '
                                                   f'`labels.py audit {repo}` lists them all.'})
        sections.append({'id': 'incomplete', 'title': 'Issues that lack a label', 'blocks': blocks})
    return {
        'title': f'{repo}: open issues', 'project': repo, 'date': today,
        'summary': summary(repo, issues, fields, held, incomplete, today),
        'sections': sections,
        'evidence': [{'claim': 'The issues and their labels', 'source': f'`gh issue list -R {repo} --state open`, read {today}',
                      'status': 'verified'}],
        'not_checked': ['Whether each label is right: the board shows what is set',
                        'Pull requests, and issues that are closed'],
    }


def main(argv):
    parser = argparse.ArgumentParser(description='Write a repository\'s open issues as a board for html-report.')
    parser.add_argument('repo', help='OWNER/REPO')
    parser.add_argument('--group', help='the field the board opens grouped by (default: lane)')
    try:
        args = parser.parse_args(argv[1:])
    except SystemExit as stopped:
        return 0 if stopped.code == 0 else 64
    try:
        issues = json.loads(labels.gh('issue', 'list', '-R', args.repo, '--state', 'open', '--limit', str(labels.MOST),
                                      '--json', 'number,title,url,labels'))
    except labels.Failure as failed:
        sys.stderr.write(f'{failed}\n')
        return 70
    source = report(args.repo, issues, labels.load_standard(), datetime.date.today().isoformat(), args.group)
    json.dump(source, sys.stdout, indent=1)
    sys.stdout.write('\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
