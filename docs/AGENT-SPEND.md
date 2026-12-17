# Worker spend and quality

## Overview

`agent-spend` reads local transcripts on demand. Use it to check whether
a change reduced the cost of correct work. The command reports aggregates
and writes no index. It does not start, stop, wake or monitor a worker.
The lead owns the work and decides whether the evidence is sufficient.

## Config

| Option | Type | Default | Purpose |
| --- | --- | --- | --- |
| Provider | `claude` or `codex` | Required | Select one transcript format and price unit. |
| `--root` | path | Provider session directory | Limit the sample to a transcript tree. |
| `CLAUDE_CONFIG_DIR` | path | `~/.claude` | Claude Code root, with transcripts in `projects/`. |
| `CODEX_HOME` | path | `~/.codex` | Codex root, with transcripts in `sessions/`. |
| `--days` | positive integer | 30 | Rolling window in 24-hour days. |
| `--json` | flag | Off | Emit machine-readable aggregates. |
| `--compare` | path | Unset | Score paired reports for this provider. Mutually exclusive with the other flags. |

## External dependencies

Python 3 and the standard library. The commands use no network or credentials.
[Claude standard API rates](https://platform.claude.com/docs/en/about-claude/pricing)
give USD equivalents. [Codex standard rates](https://learn.chatgpt.com/docs/pricing)
give credits. Rates are dated in the code. Neither represents a subscription
invoice. Keep these units separate.

## API and interfaces

```sh
agent-spend claude --days 7
agent-spend codex --days 7
agent-spend codex --root "$run/sessions" --json > "$run/cost.json"
agent-spend codex --compare pairs.json
```

The rows group files by role. Claude teammate metadata takes precedence over
the worker name. Parent requests count before copied fork history. Codex
uses the first session header even when a child replays the parent's.
Only per-response usage records contribute to Codex cost. Cached input
is already included in total input. Compaction cost is a subset of the
owner's cost, identified by matching a compaction response ID.

- **Re-read** is the cost of reading cached context again, **added** that of
  new context, and **expired** that of writing context again after its cache
  ran out. A Claude request counts as expired when it comes after the cache's
  lifetime, reads less than half of the previous prompt and writes the rest.
  Codex has no write price, so its expired share is always zero.
- **Context** is the median prompt of a request, in tokens.
- **Models** lists requests and cost by model and effort, and names a model
  that has no rate here. Its requests are missing from the cost.
- **Long** counts the full cost of requests with at least 256,000 prompt
  tokens for Claude or 128,000 for Codex. **After 100** counts requests
  beyond the first 100 observed in each file. These categories overlap.
  They are diagnostic thresholds. A request count is not a turn limit.
- **Max min** is the longest observed span between a file's first and last
  requests in the window, including waits. This cannot price idle time.
- **Volume** counts text result bytes, the number of results over 4 KiB
  and their excess bytes. For Codex it also counts recorded user blocks
  starting with the AGENTS.md instruction header, including project rules
  and refreshes. Byte counts do not measure tokens charged or savings.

### Compare matched work

Run the same task on the same revision with the same checks. Change one
variable, such as the model, the effort, or using symbol lookup before opening
a file, and hold the others still. Keep a separate transcript tree per arm and task, including retries,
children and the verification work. Use `--root` and a window covering the
entire run to write one JSON report per tree. Keep files inside the owning
context. Include failures in the sample.

Create a private JSON list with one pair per task. Paths are relative to
the list. The lead supplies the acceptance verdict after reviewing the
evidence, checks and expected critical findings.

```json
[
  {
    "baseline": {"report":"before.json","accepted":true,"checks_passed":true,"critical_misses":0},
    "trial": {"report":"after.json","accepted":true,"checks_passed":true,"critical_misses":0}
  }
]
```

The comparison divides total spend, including failed attempts, by accepted
tasks. It fails on a lost acceptance, a trial with a failed required check
or a missed critical finding, an empty denominator or no cost improvement.
It also fails on fewer than five pairs, or when the trial was not the cheaper
side in most of them, since one large task can carry a total. It rejects
reused report paths, unknown prices and mismatched units, and prints the
models and efforts each side ran on. This checks the supplied judgments. It
cannot establish that two tasks match or that the reviewer found every
defect. Include known failures among the tasks before changing defaults.

## Build, run and test

`agents.delegation` links the command on the next apply. There is no build.
From the repository root, run the focused checks with
`cd tests && python3 -B -m unittest test_agent_spend test_dotfiles.SubagentEconomics`.

## Operations

Exit 0 prints a report or a favorable comparison. Exit 1 indicates a read
failure, no supported requests or a comparison that did not pass. Exit 2
indicates invalid arguments or comparison data. Check the root, window and
transcript version first. Codex logs with only cumulative token-count
events cannot be priced. Missing or expired transcripts limit coverage.

Each invocation enumerates the chosen tree and streams recently modified
JSONL files once, ignoring incomplete JSON lines. Memory scales with unique
request and result IDs in the window and the largest file's request set.
The report retains no prompt or result bodies. Run it at task boundaries,
outside the model request path.

## Security

Use `--root` to isolate an experiment from unrelated work. The default
includes all projects under the selected local root. Keep aggregate reports
and score files private and remove them after review. The command sends
nothing to either provider.

## Code map

- [agent-spend](../features/agents.delegation/bin/agent-spend) owns role attribution, Codex accounting, output volume and comparison.
- [agent_cost.py](../features/agents.delegation/lib/agent_cost.py) owns the API rates, also read by `claude-subagent-economics`, and Claude usage normalization.
- [Tests](../tests/test_agent_spend.py) exercise the command with local fixtures.
