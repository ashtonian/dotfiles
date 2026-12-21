# Claude Code

These rules are Claude Code's own. `~/.claude/CLAUDE.md` holds the rules every
agent follows, and Codex reads the same file as the start of its
`~/.codex/AGENTS.md`.

## The Bash tool

- `grep` there is a shell function that runs Claude Code's built-in ugrep with `--ignore-files -I`: it silently skips gitignored and binary files. Searching ignored, vendored or generated paths (`node_modules`, build output, `.gitignore`d configs) needs `rg -uuu` or `ggrep`. Its regex compiler rejects bounded wildcards such as `.{0,40}x.{0,40}` (`exceeds complexity limits`); use `rg -o` for those.
- A command starting with a long `sleep` is refused; wait with Monitor or `run_in_background`.
- A call's status is its last command's: a trailing no-match `grep` or missing-path `ls` shows `Exit code 1` as an answer, and an earlier `;` step's failure is hidden. Read each step's output.
- A `cd` outside the session's directories and scratch is undone after the call; use absolute paths or `git -C`.
