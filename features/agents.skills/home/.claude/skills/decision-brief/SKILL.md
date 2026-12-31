---
name: decision-brief
description: Write the decisions a user must make as one self-contained HTML report with full context, examples, before and after, trade-offs and a recommendation. Use for more than three decisions at once, or any complex one.
---

# Decision brief

Turn a set of decisions into one HTML report the user can decide from cold,
and decide in: as someone who has not looked at the project in a month and
remembers none of its names or issue numbers. The user chooses in the report
and sends the answers from it. The renderer refuses a decision that lacks its
context, so a brief cannot be a list of one-liners.

## When to use it

- More than three decisions are in front of the user at once.
- One decision is complex: it has more than two real options; it changes a
  contract, a schema, a security posture or a cost; it is hard to undo; or it
  crosses repositories.
- The user asks for a decision report.

For fewer and simpler decisions, ask in the conversation, each in full, as the
decision-prompt rule in the shared agent rules says. Either way no decision is
ever put to the user as a line or a label.

## Steps

1. **Establish each decision from its sources**, on the day you write it: the
   code, the tracker, the upstream project. Mark each fact `verified` (you
   read it), `reported` (someone else's read) or `inferred`. Say what was not
   checked. A recommendation that rests on a guess says so.
2. **Order them** by how much waits on each, the most blocking first. Keep
   independent decisions separate; put a decision that depends on another
   after it and say so in its text.
3. **Write the brief as JSON** in the session's scratch directory. The fields
   are below; `example.json` beside this file is a complete one.
4. **Check it:**

   ```bash
   python3 ~/.claude/skills/decision-brief/render.py --check brief.json
   ```

   Exit status 2 lists every gap. Fix the content: a field that is too short
   is missing its explanation, and padding it defeats the check.
5. **Serve it, in the background, and take the answers from it:**

   ```bash
   python3 ~/.claude/skills/decision-brief/serve.py brief.json --once
   ```

   It prints the report's URL and where the answers will be written. In the
   report the user picks an option in each decision, adds a note where they
   want one and presses one button. The server checks the answers against the
   brief and writes them to `brief.answers.json`. With `--once` it then exits,
   which is how a session that started it in the background learns the user
   has answered.
6. **Put it in front of the user.** Give the URL, and open it where there is
   a display (`open <url>` on macOS). For a user on another device, serve with
   `--bind <this machine's address on that network>`, never `0.0.0.0`.
7. **In the conversation, give an index only:** the URL, then each decision's
   id, its question and the recommended answer, most blocking first. The
   context is in the report: do not restate it or summarise the options. Never
   ask the user to type answers back that the report can take.
8. **When the answers arrive,** read the answers file. Say back what was
   received, one line each, with what was left unanswered. Record each answer
   where the project tracks decisions (its issue, its RFC, its decision log)
   with the user's note. A decision left unanswered stays open.

A copy to keep is `render.py brief.json brief.html`. Opened from disk it has
nowhere to send, so it offers the same answers as text to paste.

## Where it is served

- From this machine only, on loopback unless the user reads from another
  device or asks for the network.
- The URL carries a random token, and that is all that protects it: on a
  network, anyone given the link can read the brief and answer it. Stop the
  server once the answers are in.
- Never on a hosted page or an outside service unless the user asks: a brief
  holds private project detail.
- The brief, the answers file and any copy go in the session's scratch
  directory, unless the repository keeps decision records and the user asks
  for them there.

## The brief

Top level: `title`, `date` (the day the facts were read, `YYYY-MM-DD`),
`intro` (why these decisions are in front of the user now), optional
`project`, and `decisions`.

Each decision:

- **`id`, `title`:** a short handle and a plain title.
- **`tracker`** (optional): where it is tracked, as text.
- **`blocking`:** `high`, `medium` or `low`: how much work waits on it.
- **`question`:** the decision as one question, ending in `?`.
- **`what_it_is`:** what the thing is, in plain language. Define every term
  and name the user has not seen in a month.
- **`today`:** how it behaves now.
- **`example`:** one concrete case of today's behaviour, as `label` and
  `text` or `code`.
- **`problem`:** what is wrong with today, and for whom.
- **`why_yours`:** why the user, and not the agent, decides it.
- **`blocks`** (optional): what waits on the answer.
- **`options`:** two or more. Each has `key`, `name`, `what` (what it is),
  `after` (what is true once it is done), `benefits` and `drawbacks`. Where
  they apply it also has `user_visible`, `compatibility`, `risk`, `cost`
  (what it touches, not a duration), `reversible`, and an `example` of the
  result.
- **`if_nothing`:** what happens if nothing is decided.
- **`recommendation`:** `option`, `why`, and optionally `assumptions` and
  `would_change_if`.
- **`after_answer`:** what happens once it is answered, step by step.
- **`evidence`, `not_checked`** (optional): each fact with its `source` and
  `status`, and what was not checked.

Text fields take `` `code` ``, `**bold**` and `[text](https://…)` links. A
blank line starts a paragraph; a block of lines starting `- ` is a list.

## What makes a brief useful

- **Before and after are concrete.** Show the record, the screen, the command
  or the error as it is today and as it would be, not a description of them.
- **Every option is one the user could pick.** A straw option is a gap: drop
  it, or say honestly what would make it right.
- **Costs are what the work touches,** the files, the migrations, the other
  teams, not a number of days.
- **The recommendation can be argued with.** It names what it assumes and
  what would change it.
