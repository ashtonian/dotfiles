# Codex

The rules above are every agent's; Claude Code reads them as
`~/.claude/CLAUDE.md`. These are Codex's own.

- Delegate as `~/.config/agent-delegation/policy.md` says.
- Claude Code loads a repository's CLAUDE.md files, the files they import with `@path` lines, and `.claude/rules/*.md` by itself. Codex loads a directory's CLAUDE.md only where that directory has no AGENTS.md (`project_doc_fallback_filenames`, which `agents.codex.bash` sets in `/etc/codex/config.toml`), and never the other two. Before working in a repository, whether editing, reviewing or reporting on it, read each CLAUDE.md that is not among your project instructions, every file they import with `@`, and every `.claude/rules/*.md` that has no `paths` filter or whose `paths` match the files you will touch, and follow their review checklists. After resuming or compaction, read the ones that apply again before continuing.
- `~/.codex/skills` holds the skills Claude Code loads too. Read the matching skill before that work: `gate-lock` before any build, test, lint or benchmark.

## Full reviews and reports

- Reconcile the result to the requested source and time range by stable ID. Account for every record once, partitioned into proposed change, retain, excluded or unresolved with a reason. Report overlaps between kinds of change. A sample, an automated pass and a manual review are different claims. State which you performed and what remains unverified.
- Carry each user decision through the matching records, calculations, labels, examples and open questions. Remove superseded questions from the current report. Do not request a distinction that cannot change the result. Preserve original source text separately.
- Put the decision and its evidence together in the primary report. Show the underlying records inline with dates, amounts, before and after, reasons and uncertainties. Downloads are optional. Large sets can be searchable, but the requested details must be visible without opening files or expanding rows.
- Before delivery, open the actual report and verify the user's examples, totals, first and last periods, and corrections against the source. Fix discrepancies, replace stale entry points and recheck. Distinguish proposals from changes actually applied.
