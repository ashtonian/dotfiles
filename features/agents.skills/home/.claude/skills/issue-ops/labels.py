#!/usr/bin/env python3
"""Hold a repository's issue labels to the standard in labels.json, beside this file.

    labels.py plan  OWNER/REPO [--lane OLD=NEW]... [--skip NAME]...   what would change; changes nothing
    labels.py apply OWNER/REPO [--lane OLD=NEW]... [--skip NAME]...   make those changes
    labels.py apply OWNER/REPO --additive                             only create and update; rename nothing
    labels.py audit OWNER/REPO                                        open issues that lack a label they need

The standard is families of labels written `family:value` (priority, impact, size, difficulty, status, type) and
one lane label per lane, written `lane:<number>-<name>`. A plan lists, for one repository:

    rename   a label the standard spells differently; it stays on every issue that carries it
    merge    the same, where the standard's label already exists: its issues are moved, then it is deleted
    create   a label of the standard the repository lacks
    update   a label whose colour or description differs from the standard's
    unknown  a value in one of the standard's families that the standard does not have; left alone
    lanes    a lane label that is not `lane:<number>-<name>`; left alone until --lane names it

--lane OLD=NEW renames one lane label, since only the repository knows its lanes' names. --skip NAME leaves one
label out of the renames. Both may be given more than once.

--additive holds every rename and merge back and lists them as held. Agents that are working a repository find
their issues by label, so a rename under them breaks their queries: add first, and rename when the repository's
documents change with the labels and its agents have been told.

An audit lists each open issue that lacks a label a work item needs, or carries two of one family.

It reads and writes through `gh`, as whoever `gh` is signed in as.

Exit status: 0 done, or nothing to report; 1 the audit found issues to fix; 64 usage; 70 `gh` failed.
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
GH_SECONDS = 120     # one call to gh; a listing of a large repository is the slowest
MOST = 5000          # the most labels or open issues read from one repository


class Failure(Exception):
    """gh refused or failed; the message is what it said."""


def load_standard(path=None):
    with open(path or os.path.join(HERE, 'labels.json'), encoding='utf-8') as handle:
        return json.load(handle)


def standard_labels(standard):
    """Every label of the families, by name, with its colour and description."""
    out = {}
    for family, defined in standard['families'].items():
        for value, look in defined['values'].items():
            out[f'{family}:{value}'] = look
    return out


def family_of(name, standard):
    """The family a label belongs to, or None for a label outside the families."""
    family = name.split(':', 1)[0] if ':' in name else None
    return family if family in standard['families'] else None


def is_lane(name):
    return name.startswith('lane:')


def plan(existing, standard, lanes=None, skip=()):
    """What holding `existing` to the standard takes. `existing` is the repository's labels as gh lists them."""
    found = {label['name']: label for label in existing}
    want = standard_labels(standard)
    form = re.compile(standard['lane']['pattern'])
    renames = dict(standard['renames'])
    renames.update(lanes or {})
    # The names the repository has once the renames are done. A rename onto a name that is already there,
    # whether it existed or an earlier rename made it, is a merge.
    after = set(found)
    rename, merge = [], []
    for old in sorted(found):
        new = renames.get(old)
        if new is None or new == old or old in skip:
            continue
        if new in after:
            merge.append((old, new))
        else:
            rename.append((old, new))
            after.add(new)
        after.discard(old)
    kept = after & set(found)
    create = sorted(name for name in want if name not in after)
    update = sorted(name for name in kept if name in want and differs(found[name], want[name]))
    unknown = sorted(name for name in kept if family_of(name, standard) and name not in want)
    unnamed = sorted(name for name in kept if is_lane(name) and not form.fullmatch(name))
    return {'rename': rename, 'merge': merge, 'create': create, 'update': update, 'unknown': unknown, 'lanes': unnamed}


def hold_renames(planned):
    """The plan with its renames and merges set aside. The labels they would make are not created in their place."""
    held = dict(planned, rename=[], merge=[])
    held['held'] = planned['rename'] + planned['merge']
    return held


def differs(label, look):
    return (label.get('color') or '').lower() != look['color'].lower() or (label.get('description') or '') != look['description']


def changes(planned):
    return sum(len(planned[kind]) for kind in ('rename', 'merge', 'create', 'update'))


def lane_renames(pairs, standard):
    """--lane OLD=NEW arguments as a mapping, or the reason one of them is refused."""
    form = re.compile(standard['lane']['pattern'])
    out = {}
    for pair in pairs or []:
        old, found, new = pair.partition('=')
        if not found or not is_lane(old):
            return None, f'--lane takes OLD=NEW with a lane label on the left, not {pair!r}'
        if not form.fullmatch(new):
            return None, f'{new!r} is not a lane label: write lane:<number>-<name>, such as lane:2-device-path'
        out[old] = new
    return out, None


def audit(issues, standard):
    """Each open issue that lacks a label a work item needs, as (number, title, what is wrong)."""
    rules = standard['work_item']
    out = []
    for issue in issues:
        names = [label['name'] for label in issue.get('labels') or []]
        held = {}
        for name in names:
            family = family_of(name, standard)
            if family:
                held.setdefault(family, []).append(name.split(':', 1)[1])
        kinds = held.get('type', [])
        unsized = any(kind in rules['not_sized'] for kind in kinds)
        wrong = []
        for family in rules['exactly_one']:
            count = len(held.get(family, []))
            if count == 0 and not (unsized and family in ('size', 'difficulty')):
                wrong.append(f'no {family}')
            elif count > 1:
                wrong.append(f'more than one {family}')
        for family in rules['at_most_one']:
            if len(held.get(family, [])) > 1:
                wrong.append(f'more than one {family}')
        if rules['lane']:
            # A lane label in any form is the issue's lane. Whether its form is the standard's is the plan's to say.
            lanes = [name for name in names if is_lane(name)]
            if not lanes:
                wrong.append('no lane')
            elif len(lanes) > 1:
                wrong.append('more than one lane')
        if wrong:
            out.append((issue['number'], issue.get('title', ''), wrong))
    return out


def gh(*args):
    try:
        done = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=GH_SECONDS, check=False)
    except FileNotFoundError as missing:
        raise Failure('gh is not installed') from missing
    except subprocess.TimeoutExpired as slow:
        raise Failure(f'gh {" ".join(args[:3])} did not answer in {GH_SECONDS} seconds') from slow
    if done.returncode != 0:
        raise Failure(f'gh {" ".join(args[:3])}: {done.stderr.strip() or done.stdout.strip()}')
    return done.stdout


def read_labels(repo):
    return json.loads(gh('label', 'list', '-R', repo, '--limit', str(MOST), '--json', 'name,color,description'))


def carriers(repo, label):
    """The numbers of every issue and pull request, open or closed, that carries a label."""
    listed = gh('api', '--paginate', '-X', 'GET', f'repos/{repo}/issues', '-f', f'labels={label}', '-f', 'state=all',
                '-f', 'per_page=100', '--jq', '.[].number')
    return [int(line) for line in listed.split()]


def apply(repo, planned, standard, say):
    want = standard_labels(standard)
    for old, new in planned['rename']:
        if new in want:
            gh('label', 'edit', old, '-R', repo, '--name', new, '--color', want[new]['color'],
               '--description', want[new]['description'])
        else:
            gh('label', 'edit', old, '-R', repo, '--name', new, '--color', standard['lane']['color'])
        say(f'renamed  {old} -> {new}')
    for old, new in planned['merge']:
        moved = carriers(repo, old)
        for number in moved:
            gh('api', '-X', 'POST', f'repos/{repo}/issues/{number}/labels', '-f', f'labels[]={new}', '--silent')
        # The label goes only once every issue that carried it has the other: deleting it takes it off them all.
        gh('label', 'delete', old, '-R', repo, '--yes')
        say(f'merged   {old} -> {new} ({len(moved)} issues and pull requests)')
    for name in planned['create']:
        gh('label', 'create', name, '-R', repo, '--color', want[name]['color'], '--description', want[name]['description'])
        say(f'created  {name}')
    for name in planned['update']:
        gh('label', 'edit', name, '-R', repo, '--color', want[name]['color'], '--description', want[name]['description'])
        say(f'updated  {name}')


def show(planned, say):
    for old, new in planned['rename']:
        say(f'rename   {old} -> {new}')
    for old, new in planned['merge']:
        say(f'merge    {old} -> {new}')
    for name in planned['create']:
        say(f'create   {name}')
    for name in planned['update']:
        say(f'update   {name}')
    for old, new in planned.get('held', []):
        say(f'held     {old} -> {new}   (a rename; not made with --additive)')
    for name in planned['unknown']:
        say(f'unknown  {name}   (not in the standard; left alone)')
    for name in planned['lanes']:
        say(f'lane     {name}   (name it: --lane {name}=lane:<number>-<name>)')


def main(argv):
    parser = argparse.ArgumentParser(description='Hold a repository\'s issue labels to the standard.')
    parser.add_argument('command', choices=('plan', 'apply', 'audit'))
    parser.add_argument('repo', help='OWNER/REPO')
    parser.add_argument('--lane', action='append', metavar='OLD=NEW', help='rename one lane label')
    parser.add_argument('--skip', action='append', default=[], metavar='NAME', help='leave one label out of the renames')
    parser.add_argument('--additive', action='store_true', help='only create and update; hold every rename and merge')
    try:
        args = parser.parse_args(argv[1:])
    except SystemExit as stopped:
        return 0 if stopped.code == 0 else 64
    standard = load_standard()

    def say(line):
        print(line, flush=True)

    try:
        if args.command == 'audit':
            issues = json.loads(gh('issue', 'list', '-R', args.repo, '--state', 'open', '--limit', str(MOST),
                                   '--json', 'number,title,labels'))
            wrong = audit(issues, standard)
            for number, title, problems in wrong:
                say(f'#{number}  {", ".join(problems)}  |  {title[:80]}')
            say(f'{args.repo}: {len(wrong)} of {len(issues)} open issues lack a label they need')
            return 1 if wrong else 0
        lanes, refusal = lane_renames(args.lane, standard)
        if refusal:
            sys.stderr.write(refusal + '\n')
            return 64
        planned = plan(read_labels(args.repo), standard, lanes, args.skip)
        if args.additive:
            planned = hold_renames(planned)
        if args.command == 'plan':
            show(planned, say)
            say(f'{args.repo}: {changes(planned)} changes; {len(planned["unknown"])} unknown and '
                f'{len(planned["lanes"])} unnamed lane labels left alone')
            return 0
        apply(args.repo, planned, standard, say)
        say(f'{args.repo}: {changes(planned)} changes made')
        return 0
    except Failure as failed:
        sys.stderr.write(f'{failed}\n')
        return 70


if __name__ == '__main__':
    sys.exit(main(sys.argv))
