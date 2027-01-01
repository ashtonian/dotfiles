---
name: decision-brief
description: Write the decisions a user must make as one self-contained HTML report with full context, examples, before and after, trade-offs and a recommendation. Use for more than three decisions at once, or any complex one.
---

# Decision brief

Turn a set of decisions into one HTML report the user can decide from cold,
and decide in: as someone who has not looked at the project in a month and
remembers none of its names or issue numbers. The user answers in the report,
which keeps each answer as it is given. The renderer refuses a decision that
lacks its context, so a brief cannot be a list of one-liners.

## When to use it

- More than three decisions are in front of the user at once.
- One decision is complex: it has more than two real options; it changes a
  contract, a schema, a security posture or a cost; it is hard to undo; or it
  crosses repositories.
- The user asks for a decision report.

For fewer and simpler decisions, ask in the conversation, each in full, as the
decision-prompt rule in the shared agent rules says. Either way no decision is
ever put to the user as a line or a label. Findings, a status or an
explanation with nothing to decide go in an `html-report`.

## Steps

1. **Establish each decision from its sources**, on the day you write it: the
   code, the tracker, the upstream project. Mark each fact `verified` (you
   read it), `reported` (someone else's read) or `inferred`. Say what was not
   checked. A recommendation that rests on a guess says so.
   - "Today" is what the default branch does. Behaviour that exists only on
     a branch or in a design is named as that.
   - A design note or review comment describes the day it was written. Read
     the code it led to before you cite it.
   - Before you recommend, look for what the user has already decided or
     said about the subject. Never recommend against it without saying so.
2. **Order them** by how much waits on each, the most blocking first. Keep
   independent decisions separate; put a decision that depends on another
   after it and say so in its text. Past about a dozen, group them into
   `sections`, the most blocking section first.
3. **Write the brief as JSON in a directory of its own.** Make one inside
   the session's scratch directory and write `brief.json` there:

   ```bash
   mktemp -d <scratch directory>/decision-brief.XXXXXX
   ```

   Sessions can share a scratch directory, and the server reads the brief
   again whenever its file changes: a brief written over another session's is
   served at that session's link. Never write it to a path you did not just
   create. The fields are below; `example.json` beside this file is a
   complete one.
4. **Check it:**

   ```bash
   python3 ~/.claude/skills/decision-brief/render.py --check brief.json
   ```

   Exit status 2 lists every gap. Fix the content: a field that is too short
   is missing its explanation, and padding it defeats the check.
5. **Serve it on the LAN, in the background,** so the user can answer from
   any of their devices:

   ```bash
   python3 ~/.claude/skills/decision-brief/serve.py brief.json --once --bind <LAN address>
   ```

   The address is this machine's own: `ipconfig getifaddr <interface>` on
   macOS, with the interface `route -n get default` names (often `en0`), or
   the first one `hostname -I` prints on Linux. Look it up before you start
   the server. Never bind `0.0.0.0` or an empty address: both listen on every
   network the machine is on.

   It prints the report's URL and where the answers are kept. The report
   saves each answer as the user gives it, so you can read the answers file
   at any time and a closed tab loses nothing. With `--once` the server exits
   when the user presses **Send my answers**, which is how a session that
   started it in the background learns they are done. A server started again
   on the same brief carries on from the saved answers; give it the same
   `--port` and `--token` to keep the link.

   One server keeps a brief's answers. A second one on them exits with
   status 3 and names the process that holds them. When that process is not
   a server this session started, another session's brief is at this path:
   do not stop it. Tell the user, since that server may now be serving this
   brief, and write this one in a directory of its own.
6. **Put it in front of the user at once.** Give the URL as soon as the
   server prints it, before anything else you have to say, and repeat it in
   every status while they read. Open it where there is a display (`open
   <url>` on macOS).
7. **In the conversation, give an index only:** the URL, then each decision's
   id, its question and the recommended answer, most blocking first. The
   context is in the report: do not restate it or summarise the options. Never
   ask the user to type answers back that the report can take.
8. **While the user reads, keep the brief right.** Edit `brief.json` and the
   server serves the corrected one without a restart: an open page offers a
   reload and keeps its answers. Check every edit with `--check` first; a
   brief that fails is refused and the last good one stays up. Three rules:
   - An option's `key` is its identity. Never give an existing key to a
     different option. Replace an option under a new key and the page asks
     the user to choose again; change its wording under the same key and
     their answer stands.
   - Rewriting adds claims. Check each new sentence against the sources as
     you did the first ones.
   - When the user answers in the conversation, record it in the report too,
     so that the page and the answers file agree:

     ```bash
     curl -s -X POST <url>api/answers -H 'Content-Type: application/json' \
       -d '{"D3": {"choice": "B", "confirmed": true, "at": "2026-01-15T10:00:00.000Z"}}'
     ```

     `at` is when they answered, in UTC and in exactly this form (`date -u
     +%Y-%m-%dT%H:%M:%S.000Z` prints it); of two answers to a decision the
     later stays. Leave `note` out to keep a note they wrote in the page, or
     give their words as the note. A page that is open shows the answer
     within a minute.
9. **When the answers arrive,** read the answers file: `answers` holds what
   the user answered, `unanswered` what they left open, `open_notes` the
   notes they wrote on decisions they did not answer, and `sent` when they
   pressed send. Say back what was received, one line each, and answer each
   open note: it is usually the question that stopped them. Record each
   answer where the project tracks decisions (its issue, its RFC, its decision
   log) with the user's note, and take an answer that differs from the
   recommendation to the work it changes. An answer that needs something only
   the user can do, such as a setting, is recorded as decided and still to do.
   A decision left unanswered stays open: an option that was only preselected
   is not an answer.

A copy to keep is `render.py brief.json brief.html`. Opened from disk it has
nowhere to send, so it keeps the answers in that browser and offers them as
text to paste.

## What the user gets

Tell the user this much when you give the link; the page says the rest.

- **Every decision is open until it is answered.** The recommended option is
  preselected. A click on an option's name answers the decision, which
  collapses to its title and the answer, and the next decision moves up. A
  click on a title opens or collapses any decision.
- **The page keeps their place.** A list beside the text shows the section
  and decision they are on and jumps to any other; a bar at the bottom has
  **Confirm and next** and, where there is room, names the current decision.
  Answering and collapsing never move the page under them, a filter moves it
  only when it hides the decision they are on, and a reload returns to where
  they were.
- **Nothing is lost.** Answers are saved as they are given, in the browser
  and on the server. **Review and send** lists what differs from the
  recommendations and what is still open, can take the recommendation for the
  rest in one step, and sends.
- It works on a phone and with a keyboard alone (`?` lists the keys).

## Where it is served

- On the LAN, without waiting to be asked. Leave `--bind` out, which serves
  on loopback, only where the machine has no LAN address or is on a network
  that isn't the user's, such as a public or a client's one. Say so with the
  link.
- The URL carries a random token, and that is all that protects it: anyone
  given the link can read the brief and answer it. Stop the server once the
  answers are in.
- Never on a hosted page or an outside service unless the user asks: a brief
  holds private project detail.
- The brief, the answers file and any copy go in the brief's own directory
  inside the session's scratch directory, unless the repository keeps
  decision records and the user asks for them there. A brief the user will answer over days goes where a reboot
  does not clear it; started again on the same brief and answers file, the
  server carries on from the saved answers.

## The brief

Top level: `title`, `date` (the day the facts were read, `YYYY-MM-DD`),
`intro` (why these decisions are in front of the user now, and how sure the
facts are), optional `project`, optional `sections`, and `decisions`.

Each section, when the brief has them: `id`, `title`, and optionally `intro`
(one line under the title) and `background` (what every decision in it rests
on). The page shows a background once, above the section's first decision,
and offers it inside each later one.

Each decision:

- **`id`, `title`:** a short handle and a plain title. An id is letters,
  digits, `.`, `_` and `-`: it is the decision's link and its key in the
  answers.
- **`section`:** the id of its section, when the brief has sections.
- **`tracker`** (optional): where it is tracked, as text.
- **`blocking`:** `high`, `medium` or `low`: how much work waits on it.
- **`tags`** (optional): short lower-case words such as `user-visible`. In a
  brief of eight decisions or more, where the page has a filter, each is one
  of its choices.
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
  result. Two or three options are shown side by side on a wide screen, part
  against part.
- **`if_nothing`:** what happens if nothing is decided.
- **`recommendation`:** `option`, `why`, and optionally `assumptions` and
  `would_change_if`.
- **`after_answer`:** what happens once it is answered, step by step.
- **`evidence`, `not_checked`** (optional): each fact as `claim`, `source` and
  `status`, and what was not checked.

Text fields take `` `code` ``, `**bold**`, `*emphasis*` and
`[text](https://…)` links. A blank line starts a paragraph; a block of lines
starting `- ` is a list.

## What makes a brief useful

- **Before and after are concrete.** Show the record, the screen, the command
  or the error as it is today and as it would be, not a description of them.
- **Every option is one the user could pick.** A straw option is a gap: drop
  it, or say honestly what would make it right.
- **An option's name says what is done.** "As built", "Yes" and "Option 2"
  name nothing; the user reads the name alone in the collapsed line, the
  review and the answers file.
- **Each decision stands by itself.** A section's background is what its
  decisions share, never the only place a fact a decision needs is written:
  the user jumps to one decision and decides from it.
- **Costs are what the work touches,** the files, the migrations, the other
  teams, not a number of days.
- **The recommendation can be argued with.** It names what it assumes and
  what would change it.
- **The intro says how sure the brief is:** what was read and on which day,
  what was run, and what was not checked.
