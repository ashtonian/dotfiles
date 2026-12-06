# Codex

The rules above are every agent's; Claude Code reads them as
`~/.claude/CLAUDE.md`. These are Codex's own.

- Delegate as `~/.config/agent-delegation/policy.md` says.
- Claude Code loads a repository's CLAUDE.md files, the files they import with `@path` lines, and `.claude/rules/*.md` by itself. Codex loads a directory's CLAUDE.md only where that directory has no AGENTS.md (`project_doc_fallback_filenames`, which `agents.codex.bash` sets in `/etc/codex/config.toml`), and never the other two. Before working in a repository, whether editing, reviewing or reporting on it, read each CLAUDE.md that is not among your project instructions, every file they import with `@`, and every `.claude/rules/*.md` that has no `paths` filter or whose `paths` match the files you will touch, and follow their review checklists. After resuming or compaction, read the ones that apply again before continuing.
- `~/.codex/skills` holds the skills Claude Code loads too. Read the matching skill before that work: `gate-lock` before any build, test, lint or benchmark.
