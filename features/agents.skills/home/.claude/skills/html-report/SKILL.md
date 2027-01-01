---
name: html-report
description: Write what the user asked to read (findings, where work stands, an explanation) as one self-contained HTML report served on the LAN, the answer first, with today beside after, evidence and what was not checked. Use when the user asks for an HTML or web report, or to serve a report over the LAN. Decisions go to decision-brief.
---

# HTML report

Turn findings, a status or an explanation into one HTML page the user reads
on any of their devices. It opens with the answer and goes on section by
section. The renderer refuses a report that is only its headings.

## When to use it

- The user asks for an HTML report, a web report, a document to read, or to
  have something served over the LAN.
- What you have to tell them is longer than a screen of the conversation:
  a review's findings, where a body of work stands, how something works and
  why.

When the user has to choose between options, use `decision-brief`: its report
takes their answers. A report may name a decision that is open; it never asks
one. A short answer stays in the conversation.

## Steps

1. **Establish what you will say from its sources,** on the day you write it.
   Mark each fact `verified` (you read or ran it), `reported` (someone else's
   read) or `inferred`, and list what was not checked.
2. **Write the report as JSON in a directory of its own.** Make one inside
   the session's scratch directory and write `report.json` there:

   ```bash
   mktemp -d <scratch directory>/html-report.XXXXXX
   ```

   Sessions can share a scratch directory, and the server reads the report
   again whenever its file changes: a report written over another session's
   is served at that session's link. Never write it to a path you did not
   just create. The fields are below; `example.json` beside this file is a
   complete one.
3. **Check it:**

   ```bash
   python3 ~/.claude/skills/html-report/render.py --check report.json
   ```

   Exit status 2 lists every gap. Fix the content, never pad it.
4. **Serve it on the LAN, in the background,** so the user can read it from
   any of their devices:

   ```bash
   python3 ~/.claude/skills/html-report/serve.py report.json --bind <LAN address>
   ```

   The address is this machine's own: `ipconfig getifaddr <interface>` on
   macOS, with the interface `route -n get default` names (often `en0`), or
   the first one `hostname -I` prints on Linux. Look it up before you start
   the server. Never bind `0.0.0.0` or an empty address: both listen on every
   network the machine is on.
5. **Give the URL at once,** before anything else you have to say, with the
   answer in a sentence or two. Do not repeat the report in the conversation.
6. **Keep it right while the user reads.** Edit `report.json` and the server
   serves the corrected one without a restart: an open page offers a reload.
   Check every edit with `--check` first; a report that fails is refused and
   the last good one stays up. Rewriting adds claims: check each new sentence
   against the sources as you did the first ones.
7. **Stop the server when the user is done with it,** and before the session
   ends. It does not stop by itself.

A copy to keep is `render.py report.json report.html`: one file that opens
from disk. Where the repository keeps its reports, the copy and its
`report.json` go there when the user asks for the report to be kept.

## Where it is served

- On the LAN, without waiting to be asked. Leave `--bind` out, which serves
  on loopback, only where the machine has no LAN address or is on a network
  that isn't the user's, such as a public or a client's one. Say so with the
  link.
- The URL carries a random token, and that is all that protects it: anyone
  given the link can read the report.
- Never on a hosted page or an outside service unless the user asks: a report
  holds private project detail.

## The report

Top level: `title`, `date` (the day the facts were read, `YYYY-MM-DD`),
optional `project`, `summary`, `sections`, and optionally `evidence` and
`not_checked`.

- **`summary`:** the answer, as the user would want it if they read nothing
  else: what you found or where things stand, and what they can do with it.
- **`sections`:** one or more, each with an `id` (letters, digits, `.`, `_`
  and `-`: it is the section's link), a `title`, optionally an `intro` (one
  line under the title), and `blocks`. From three sections the page lists
  them beside the text.
- **`evidence`:** each fact the report rests on, as `claim`, `source` and
  `status`.
- **`not_checked`:** what you did not read or run.

Each block has a `type`:

| `type` | Fields | Shows |
| --- | --- | --- |
| `text` | `text` | Paragraphs and lists |
| `example` | `label`, and `text` or `code` | One concrete case: the record, the command, the error |
| `compare` | `before` and `after`, each with `text` or `code` and optionally a `label`; optionally a `label` for the pair | Today beside after |
| `list` | `items`, each with a `lead` and a `text`, optionally a `mark`; `ordered` | Findings or actions, each led by its point in bold; numbered when `ordered` is true |
| `table` | `columns`, `rows`, optionally `caption` | Values side by side |
| `note` | `text`, optionally `title` and `kind` (`note` or `warning`) | What the reader must not miss |
| `board` | `fields`, `group_by`, `cards` | Many items of one kind as cards in groups, which the reader regroups, filters and searches |

A `board` is for many items of one kind, such as a repository's open issues.
`fields` maps each field a reader can group and filter by to its values in
order (`{"status": ["ready", "blocked"], "lane": [...]}`), and `group_by` is
the field it opens grouped by. Each card has a `title`, and may have a `ref`
such as `#412`, a `url` the ref links to, `fields` (its value for each field)
and a line of `text`. A card with no value for the grouping field goes in a
last group.

Text fields take `` `code` ``, `**bold**`, `*emphasis*` and
`[text](https://…)` links. A blank line starts a paragraph; a block of lines
starting `- ` is a list.

## What makes a report useful

- **It says why.** Each finding carries its cause and what it means for the
  user, not the fact alone.
- **Before and after are concrete.** Show the code, the record, the screen or
  the command as it is today and as it would be, in a `compare`, not a
  description of them.
- **Findings, statuses and actions are a `list`,** most important first, each
  led by the finding or the action. A `table` is for values that are compared
  across a row: sizes, timings, versions.
- **It stands alone.** Define every name and number the user has not seen in
  a month. Never send them to the conversation, a tracker or another document
  for something the report needs.
- **Nothing is there to fill space.** A section earns its place by changing
  what the user knows or does.
