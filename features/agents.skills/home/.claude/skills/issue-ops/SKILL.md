---
name: issue-ops
description: Keep a repository's GitHub issues ready for agents to take - label them to one standard (priority, impact, size, difficulty, status, type, lane), write each so a weaker agent can do it, cut the work into lanes that do not collide, track a design in an issue, and triage what should close. Use when asked to tag, label, estimate, organise, line up, prune or review issues, or to set up lanes.
---

# Issue ops

One way of keeping issues across every repository the user owns, so that an
agent in any of them reads the same labels, finds the same sections in an
issue and takes work the same way. The scripts beside this file hold the parts
that can be checked.

Use it only in repositories the user owns. In anyone else's project, never
relabel, close or reorganise; writing there follows the shared rules for
projects the user does not own.

## The labels

Every open work item carries one label from each of four families and one
lane. `labels.json` beside this file is the standard: each value, its colour
and what it means.

| Family | Values | Says |
| --- | --- | --- |
| `priority:` | `P0` `P1` `P2` `P3` | The order issues are taken in |
| `impact:` | `critical` `high` `medium` `low` | What breaks if it is left |
| `size:` | `XS` `S` `M` `L` `XL` | How much the work touches |
| `difficulty:` | `low` `medium` `high` | How much judgement it needs, which decides who can take it |
| `status:` | `ready` `in-flight` `review` `verify` `blocked` `downstream` `needs-owner` `needs-design` `parked` | What an open issue waits on; at most one |
| `type:` | `bug` `feature` `design` `decision` `tracker` `docs` `ci` `deps` `test` `restructure` | What kind of issue it is; at most one |
| `lane:` | `lane:<number>-<name>`, `lane:owner` | The lane that owns its code |

- **Size is scope, never time.** Pick it from what the work touches: one
  place, one file, one package, several packages, or cross-cutting. An `XL` is
  split and its parts sized.
- **Difficulty is who can take it.** `low` means the issue names the files and
  the steps and leaves no design choice open.
- **Priority orders, impact explains.** A `P1` with `impact:low` is wrong in
  one of the two: fix it, do not leave the pair.
- **Trackers, designs and decisions** need no size or difficulty.

Hold a repository to the standard:

```bash
python3 ~/.claude/skills/issue-ops/labels.py plan OWNER/REPO     # lists every change; changes nothing
python3 ~/.claude/skills/issue-ops/labels.py apply OWNER/REPO    # makes them
python3 ~/.claude/skills/issue-ops/labels.py audit OWNER/REPO    # open issues that lack a label they need
```

A plan renames what the repository spells differently (`P1` becomes
`priority:P1`), which keeps the label on every issue that carries it, creates
what is missing and corrects colours and descriptions. It leaves alone a value
the standard does not have and a lane label without a name, and lists both.
Name a lane with `--lane lane:1=lane:1-foundation`; leave a label out of the
renames with `--skip NAME`.

Show the user the plan before the first `apply` in a repository. A rename
changes the label's name everywhere at once: search the repository's
documents, templates and workflows for the old names and change them in the
same piece of work.

Agents working a repository find their issues by label, so rename nothing
under them. `apply --additive` creates and corrects only and lists the renames
as held. Make the renames when the repository's documents change with them and
the agents in its lanes have been told.

## A work item

An issue is written for someone who has never worked in the repository.
`issue.py template` prints the body; `issue.py check` refuses one that is
only a title:

```bash
python3 ~/.claude/skills/issue-ops/issue.py template
python3 ~/.claude/skills/issue-ops/issue.py check OWNER/REPO 412
```

- **`## Why`:** the need, and what goes wrong or stays impossible without it.
- **`## Current state (checked YYYY-MM-DD)`:** what is true on that day, each
  claim with its file and line, command or link. Read the code on the day you
  write it; a note or an older issue describes the day it was written.
- **`## Do`:** numbered steps, each with a result that can be checked.
- **`## Acceptance criteria`:** boxes to tick with evidence. They state the
  behaviour, not the change, and name the check that proves it.
- **`## Context`, `## Read first`, `## Depends on`, `## Out of scope`** where
  they apply.

One issue is one piece of work that lands on its own. Status is kept in the
issue, in place: its labels, its assignee and a comment when something
changes. Designs and evidence stay in the repository's documents and are
linked.

## Lanes

A lane is a body of work one agent can do without editing what another lane
edits. Cut lanes when the user asks for work to be set up for several agents.

1. **Cut by what the code is, not by count.** Group issues by the packages or
   components they change. Two lanes that both change one package are one
   lane, or the shared part is done first, before the lanes split.
2. **Order inside a lane** by dependency, then priority. An issue that waits
   on another lane says so under `## Depends on`, carries `status:blocked`,
   and is named in the issue it waits on.
3. **Label** every issue with its lane. Work only the user can do goes in
   `lane:owner`.
4. **One tracker issue for each lane,** labelled `type:tracker` and the lane:
   what the lane owns, its queue in order as a task list, and what it waits
   on. The tracker is what changes as work moves; nothing else restates the
   queue.
5. **Stop there unless told to start.** Lining work up ends with the labels
   and the trackers. The user gives out the lanes: give them one prompt for
   each lane, naming its tracker, its first issue and the repository's rules.

Taking an issue:

1. Read it and its comments. It is free when it is open and no claim stands.
2. Comment `Claimed: lane 2, branch <branch>.`, assign yourself and set
   `status:in-flight`.
3. Read the comments again. An earlier claim wins: withdraw yours in a comment
   and take the next issue.
4. To hand it back, comment what is left, remove the assignee and set
   `status:ready`. A claim with no pull request, push or comment for a week
   may be taken over after a comment that says so.

## A design

A design is a numbered RFC file in the repository, reviewed as a change, where
the repository keeps them. It is tracked in one issue:

- **The file holds the design:** what is proposed, why, the alternatives, what
  is open and how it will be checked. Its status line names its stage (Draft,
  Accepted, Implemented, Superseded) and links the issue.
- **The issue holds the tracking:** labelled `type:design`, with enough of the
  context to act on (what is proposed, what is decided, what is open), a link
  to the file, and the issues that implement it as a task list.
- **An issue that implements it** says `Part of #N` and links the file. One
  that cannot start until the design is accepted carries
  `status:needs-design` and names the design's issue.
- An RFC whose work is finished needs no issue.

When the file's stage and the issue disagree, the file is wrong or the issue
is: read the code, fix whichever it is, and say which in the issue.

## Triage

Go through a repository's open issues when the user asks for a review, a
prune or a clean-up. Look for the issue that is done, duplicated, superseded,
stale, too thin to take (`issue.py check`) or unlabelled (`labels.py audit`).

Close without asking only what can be checked:

- **Done.** The check the issue names passes on the default branch, or the
  pull request that says it closes the issue has merged. Comment with the
  check and its result, or the pull request, then close. `status:verify`
  marks an issue someone believes is done: run its check.
- **An exact duplicate.** The same problem with the same acceptance criteria.
  Move anything only it says into the one kept, comment with the link, then
  close.

Everything else is the user's to decide: superseded, no longer wanted, stale,
or done in a way the issue did not ask for. Put those to them as decisions,
each with its evidence and a recommendation, and close what they choose.

The first triage of a repository closes nothing: list what it would close and
why, and what it would put to the user.

## A board

A board is a page made from a repository's open issues, for the user to see
where work stands:

```bash
python3 ~/.claude/skills/issue-ops/board.py OWNER/REPO > report.json
```

It prints an `html-report` source: where work stands in a few sentences, one
card for each open issue, and the issues that lack a label. Check it and serve
it as the `html-report` skill says. The reader groups the cards by lane,
status, priority, size or any other label family, filters on each and
searches. `--group status` opens it grouped another way.

Labels are the only record the board reads, so it is as right as they are: it
keeps nothing between runs and is made again whenever the user wants it
current. Open decisions go to `decision-brief`, not on a board.
