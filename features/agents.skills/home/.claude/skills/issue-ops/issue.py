#!/usr/bin/env python3
"""Check that an issue says enough for someone who has never worked in the repository to do it.

    issue.py template                     print the body of a work item, to fill in
    issue.py check FILE                   check a body in a file ("-" reads it from standard input)
    issue.py check OWNER/REPO NUMBER      check an issue on GitHub, read through `gh`

A work item has four sections a reader cannot do without:

    ## Why                                the need, and what goes wrong or stays impossible without it
    ## Current state (checked YYYY-MM-DD) what is true on that day, each claim with its file, command or link
    ## Do                                 numbered steps, each with a result that can be checked
    ## Acceptance criteria                boxes to tick with evidence; they state the behaviour, not the change

and may have `## Context`, `## Read first`, `## Depends on` and `## Out of scope`. The check lists every gap and
exits with status 2; an issue with gaps is a title, and whoever takes it has to rediscover the rest.

Exit status: 0 complete; 2 gaps; 64 usage; 70 `gh` failed.
"""
import json
import re
import subprocess
import sys

GH_SECONDS = 60
# The least a section can hold and still explain something.
MIN_CHARS = {'Why': 80, 'Current state': 80}
CHECKED = re.compile(r'\(checked \d{4}-\d{2}-\d{2}\)')
STEP = re.compile(r'^\s*\d+[.)]\s+\S', re.MULTILINE)
BOX = re.compile(r'^\s*[-*]\s+\[[ xX]\]\s+\S', re.MULTILINE)
COMMENT = re.compile(r'<!--.*?-->', re.DOTALL)

TEMPLATE = '''## Context

<!-- What the product is, what to read first and where the rules are, for a reader who has never worked here. -->

## Why

<!-- The need in the product's terms, and what goes wrong or stays impossible without it. -->

## Current state (checked YYYY-MM-DD)

<!-- What is true on that date, each claim with its file and line, command or link. Quote the design it rests on. -->

## Read first

<!-- The files and sections to read before writing anything. -->

## Do

<!-- Numbered steps in order, each with a result that can be checked. -->

1.

## Depends on

<!-- Issues that must close first, and anything outside the repository it waits on. Delete when there is nothing. -->

## Out of scope

<!-- What belongs to another issue, and which. Delete when nothing needs excluding. -->

## Acceptance criteria

<!-- Boxes that are ticked with evidence. State the behaviour, not the change. Name the check that proves it. -->

- [ ]
'''


def sections(body):
    """The body's second-level sections: heading text to what is under it, comments removed."""
    out, name, lines = {}, None, []
    for line in COMMENT.sub('', body or '').splitlines():
        heading = re.match(r'^##\s+(.+?)\s*$', line)
        if heading:
            if name is not None:
                out[name] = '\n'.join(lines).strip()
            name, lines = heading.group(1), []
        elif name is not None:
            lines.append(line)
    if name is not None:
        out[name] = '\n'.join(lines).strip()
    return out


def gaps(body):
    """Every reason the issue cannot be done from its own text; empty when it can."""
    found = sections(body)
    out = []

    def section(title):
        """The section whose heading starts with `title`, as (heading, text), or (None, '')."""
        for heading, text in found.items():
            if heading == title or heading.startswith(title + ' '):
                return heading, text
        return None, ''

    for title, floor in MIN_CHARS.items():
        heading, text = section(title)
        if heading is None:
            out.append(f'`## {title}` is missing')
        elif len(text) < floor:
            out.append(f'`## {title}` has {len(text)} characters; it needs at least {floor} to explain itself')
    heading, _ = section('Current state')
    if heading is not None and not CHECKED.search(heading):
        out.append('`## Current state` says when it was checked: `## Current state (checked YYYY-MM-DD)`')
    heading, text = section('Do')
    if heading is None:
        out.append('`## Do` is missing')
    elif not STEP.search(text):
        out.append('`## Do` lists numbered steps, each with a result that can be checked')
    heading, text = section('Acceptance criteria')
    if heading is None:
        out.append('`## Acceptance criteria` is missing')
    elif not BOX.search(text):
        out.append('`## Acceptance criteria` has at least one box to tick: `- [ ] what is true when it is done`')
    return out


def read_issue(repo, number):
    try:
        done = subprocess.run(['gh', 'issue', 'view', number, '-R', repo, '--json', 'body'], capture_output=True,
                              text=True, timeout=GH_SECONDS, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as problem:
        return None, f'gh issue view: {problem}'
    if done.returncode != 0:
        return None, f'gh issue view: {done.stderr.strip()}'
    return json.loads(done.stdout).get('body') or '', None


def main(argv):
    if argv[1:] == ['template']:
        sys.stdout.write(TEMPLATE)
        return 0
    if len(argv) == 3 and argv[1] == 'check':
        name = argv[2]
        if name == '-':
            body = sys.stdin.read()
        else:
            with open(name, encoding='utf-8') as handle:
                body = handle.read()
    elif len(argv) == 4 and argv[1] == 'check':
        name = f'{argv[2]}#{argv[3]}'
        body, failure = read_issue(argv[2], argv[3])
        if failure:
            sys.stderr.write(failure + '\n')
            return 70
    else:
        sys.stderr.write(__doc__)
        return 64
    missing = gaps(body)
    if missing:
        sys.stderr.write(f'{name}: {len(missing)} gap(s); the issue cannot be done from its own text\n')
        for line in missing:
            sys.stderr.write(f'  - {line}\n')
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
