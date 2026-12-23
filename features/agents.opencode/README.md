# opencode: a local coordinator for Claude Code and GPT Astra

## Overview

[OpenCode](https://opencode.ai) runs as an always-on server on this Mac, driven
from a terminal (`oc`) and a browser at the same time: both attach to the same
server and see the same sessions live.

The default **coordinator** agent uses Qwen4-35B-A3B behind a local
OpenAI-compatible gateway. It turns a request into briefs and runs them
as background jobs on stronger models
through their real CLIs and subscriptions:

| Worker | CLI | Models | Typical use |
| -------- | ----- | -------- | ------------- |
| `claude` | `claude -p` | `opus` (default, `claude-opus-5-6`), `fable` (`fable[1m]`), `sonnet` (`claude-sonnet-5-6`), `haiku` | Implementation, debugging, infrastructure work, fixing findings |
| `codex` | `codex exec` | `astra` (default, `gpt-6.3-astra`), `sol` (`gpt-6.2-sol`) | Independent review, audits, verification, second opinions |

Defaults mirror the interactive launchers (`claudemore`, `claudemax`, `gptmax`):
Claude at effort `xhigh`, Codex at `max`. The plugin keeps `max` for a delegated
`sol` job too; the interactive `gptmore` helper separately defaults to `xhigh`.

Jobs are asynchronous. The coordinator starts a job, reports what is running,
and ends its turn. When the worker exits, the `delegate` plugin posts a
`[delegate]` notice into the coordinator's session, which wakes it to read the
result and report or start the next step (for example, Claude implements, Astra
reviews, Claude fixes the confirmed findings in its original session).

The two checked-in aliases name the same resident model: `qwen4-35b-a3b` thinks and
is the default for the build and plan agents; `qwen4-35b-a3b-fast` turns thinking
off for the coordinator and for titles and summaries. Switching between them never
reloads the GPU. Gateway capacity, model
availability, and performance depend on the local deployment; this repository
does not provision the gateway or establish benchmark results.

## Config

The global config enables the read-only GitHub MCP on every host. The homelab
plugin enables local inference when the gateway URL and scoped key are present
under `~/.local/share/opencode/homelab/`.

### opencode.jsonc

| Key | Value | Why |
| ----- | ------- | ----- |
| `enabled_providers` | `["homelab"]` | Enable only the local provider in this config. Delegated worker CLIs contact their own configured providers. |
| `share` | `disabled` | Disable OpenCode's session-sharing feature. |
| `autoupdate` | `false` | Homebrew owns upgrades. |
| `shell` | `/opt/homebrew/bin/bash` | The shell tool runs `bash -c`, matching Claude Code's Bash tool; bash semantics for model-written commands. |
| `plugin` | `@devtheops/opencode-plugin-otel@1.5.1` with endpoint `http://127.0.0.1:4318`, `http/protobuf`, cumulative metrics, traces off | Token, cost, session and tool telemetry to the local collector (`bin/otel-agent`, [docs/AGENT-TELEMETRY.md](../../docs/AGENT-TELEMETRY.md)). The 1.x line targets OpenCode V1; OpenCode installs it on server start. |
| `default_agent` | `coordinator` | |
| `model` | `homelab/qwen4-35b-a3b` | Thinking on: the agents that write code. |
| `small_model` | `homelab/qwen4-35b-a3b-fast` | Titles and summaries without a reasoning trace. |
| `provider.homelab.options.baseURL` | `~/.local/share/opencode/homelab/base-url` | Gateway URL, kept out of this public repo. |
| `provider.homelab.options.apiKey` | `~/.local/share/opencode/homelab/litellm.key` | Scoped virtual key. |
| `provider.homelab.options.headerTimeout` | `1800000` (30 min) | Allow a long prompt to finish prefill before the server sends headers. |
| `provider.homelab.models.*` | Two local aliases | Both use the same upstream model ID. |

| Local alias | Context / output tokens | Capabilities configured |
| ------------- | ------------------------- | ------------------------- |
| `qwen4-35b-a3b` | 262,144 / 32,768 | Tool calls, images, reasoning (`interleaved: reasoning_content`); `chat_template_kwargs.enable_thinking: true` |
| `qwen4-35b-a3b-fast` (`id` `qwen4-35b-a3b`) | 262,144 / 32,768 | Tool calls, images; `enable_thinking: false`, temperature 0.7, top_p 0.8 |

Per-model `options` are sent as top-level request fields (verified against a stub
server), which is how `chat_template_kwargs` reaches the chat template.

These are client-side limits, not evidence of the gateway's deployed limits.
Keep them compatible with the server configuration.

### Coordinator agent (`agents/coordinator.md`)

| Field / permission | Setting | Why |
| ------------ | --------- | ----- |
| `mode`, `model`, `temperature` | primary, `homelab/qwen4-35b-a3b-fast`, 0.2 | No reasoning trace: the coordinator writes briefs, not code. |
| `edit` | deny | The coordinator delegates changes. |
| `task` | deny | OpenCode subagents would run on the local model; real work goes to workers. |
| everything else (`bash`, `webfetch`, `delegate_write`, …) | allow, from the global `permission` | No prompts: write-access jobs start without approval, like the fleet's bypassed sessions. |

### Local files (`~/.local/share/opencode/homelab/`, mode 0700)

| File | Contents |
| ------ | ---------- |
| `base-url` | Gateway base URL ending in `/v1` |
| `litellm.key` | LiteLLM virtual key; scope it on the gateway to the configured local alias |
| `server-password` | HTTP basic-auth password for the server (user `opencode`). Mode `0600`, and more than whitespace: the server does not start otherwise (exit 78), since OpenCode given no password serves without authentication |

### Environment

| Variable | Type | Default | Read by / effect |
| ---------- | ------ | --------- | ------------------ |
| `BASH_ENV` | File path | `~/.config/shell/env.sh` (LaunchAgent) | Every `bash -c` the shell tool runs sources the shared environment (feature `shell.env`); delegated Claude workers inherit it too |
| `OPENCODE_HOSTNAME` | Address string | 127.0.0.1 | Server wrapper bind address. Another address exposes the plain-HTTP server, and its password, to that network |
| `OPENCODE_PORT` | Port number | 4096 | Server wrapper, `oc`, `ocweb` |
| `OPENCODE_SERVER_PASSWORD` | Secret string | Loaded from server-password | Server wrapper replaces any inherited value from the local file |
| `XDG_STATE_HOME` | Directory path | `~/.local/state` | Plugin state parent when `DELEGATE_STATE_DIR` is unset |
| `DELEGATE_STATE_DIR` | Directory path | `$XDG_STATE_HOME/opencode-delegate` | Plugin job store |
| `DELEGATE_CLAUDE_BIN` | Executable path/name | claude on PATH | Claude worker executable |
| `DELEGATE_CODEX_BIN` | Executable path/name | codex on PATH | Codex worker executable |
| `DELEGATE_MAX_RUNNING` | Positive integer | 4 | Concurrent-job cap |
| `DELEGATE_POLL_MS` | Positive integer, milliseconds | 5000 | Completion polling interval |
| `DELEGATE_RESULT_CHARS` | Positive integer, characters | 12000 | Returned final-message limit; full output stays on disk |
| `DELEGATE_RETENTION_DAYS` | Positive integer, days | 14 | A job is removed this long after it was settled: its notice delivered or dropped, or the job cancelled |
| `DELEGATE_MAX_JOBS` | Positive integer | 200 | Settled jobs kept; the oldest beyond it are removed. A job that is running or whose notice is owed is never removed |
| `DELEGATE_PRUNE_MS` | Positive integer, milliseconds | 3600000 | How often a running server removes settled jobs; it also does so at start |
| `DELEGATE_NOTICE_TIMEOUT_MS` | Positive integer, milliseconds | 30000 | How long one delivery of a completion notice may take; another server takes a delivery over after twice this |
| `DELEGATE_NOTICE_ATTEMPTS` | Positive integer | 300 | Deliveries tried before a notice is dropped. The wait between two doubles from `DELEGATE_POLL_MS` to 5 minutes, so the default tries for about a day |

Settings parse as base-10 integers; nonnumeric or nonpositive results fall back
to their defaults. For a shared non-secret service default, edit the feature's
[LaunchAgent template](launchagents/com.ashtonian.opencode.plist) and run
`dotfiles apply`. Every Mac with the feature receives the change. A hand edit
to the installed plist leaves the job running that version and blocks later
template updates. Keep each Mac's gateway URL, API key and server password in
the local files listed above. A shell-only `OPENCODE_PORT` changes where `oc`
and `ocweb` connect. The running server uses the port it received at startup.

### Worker invocation

| Access | Claude | Codex |
| -------- | -------- | ------- |
| `read` | `--restricted --tools Read,Glob,Grep --allowedTools Read,Glob,Grep --permission-mode dontAsk --strict-mcp-config --mcp-config '{"mcpServers":{}}'` | `sandbox_mode="read-only"` |
| `write` | `--dangerously-skip-permissions --permission-mode bypassPermissions` (as `claudemore`; only `scout` and `reader` subagents, by the managed settings) | `sandbox_mode="workspace-write"`, network on (only `scout` and `reader` roles, by the managed config) |

Claude read jobs expose only file reading and search tools. Restricted mode
ignores user, project and local settings, and the empty strict MCP configuration
prevents inherited servers or shell permissions from granting writes. They cannot
run shell commands or tests. The Claude CLI must support `--restricted` and the
tool-selection flags; unsupported versions fail the job at startup.

Claude workers also run with `ENABLE_CLAUDEAI_MCP_SERVERS=false`, the same policy
as the `wg-*` fleet sessions: unattended agents get no claude.ai connector
content (mail, Drive).

## External Dependencies

| Dependency | Why | Failure effect |
| ------------ | ----- | ---------------- |
| OpenCode (validated with 1.19.x; `brew "anomalyco/tap/opencode"`) | The server, TUI and web UI | Nothing runs |
| LLM gateway (LiteLLM, LAN, internal domain) and its llama.cpp backend | The coordinator's model | The coordinator cannot answer; running jobs are unaffected |
| Claude Code (`~/.local/bin/claude`), signed in to claude.ai | `claude` worker | `claude` jobs fail at start; the error is in the job's `stderr.log` |
| Codex CLI (`cask "codex"`), signed in | `codex` worker | `codex` jobs fail at start |
| `@opencode-ai/plugin` (installed by OpenCode next to its config) | Plugin and tool API | The plugin does not load; no `delegate_*` tools |
| `bin/stable-exec` | Fixed binary path for privacy grants | The service wrapper cannot start without it |

## API / Interfaces

### Shell

| Command | Description |
| --------- | ------------- |
| `oc [attach options]` | Terminal UI on the running server, in `$PWD` |
| `ocweb` | Opens the web UI and copies the password to the clipboard |

The server listens on loopback only. To reach the web UI from another device,
add `OPENCODE_HOSTNAME`, an address on a network you trust, to the
`EnvironmentVariables` of `launchagents/com.ashtonian.opencode.plist` in this
feature; the next `dotfiles apply` installs it and reloads the server on every
Mac with the feature. An edit to the installed copy in `~/Library/LaunchAgents`
is reported by apply on every run and never overwritten. The UI is then at `http://<this Mac>:4096` (user
`opencode`). The service does not configure TLS, so the password crosses that
network unencrypted; see Security.

### Tools (registered by `plugins/delegate.ts`)

| Tool | Arguments | Behavior |
| ------ | ----------- | ---------- |
| `delegate_start` | `worker`, `title`, `task`, `cwd?`, `access?` (read), `model?`, `effort?` | Starts a detached worker and returns its job id immediately. Write access asks for `delegate_write` approval. |
| `delegate_status` | `job?` | Lists the 15 most recent jobs, or one job's state, worker session and last 8 actions |
| `delegate_result` | `job` | Outcome, exit code, duration, turns and cost (Claude), worker session id, and the final message |
| `delegate_reply` | `job`, `message`, `access?`, `effort?` | Continues a finished job's worker session (`claude --resume`, `codex exec resume`) as a new job |
| `delegate_cancel` | `job` | SIGTERM to the worker's process group, SIGKILL after 10 s |

Job states: `running`, `done`, `failed`, `cancelled`, `lost` (the process vanished
without recording an exit code, e.g. a reboot).

### Completion notices

When a job ends (except by cancellation), the plugin sends this to the session
that started it, as the agent that started it:

```text
[delegate] Job claude-20261014-225524-65fa finished: done. claude/opus, write access, "add retries".
This is an automated notice, not a message from the user.
Call delegate_result with job "claude-20261014-225524-65fa" to read the outcome before reporting it or planning the next step.
```

### Taking over a worker session

`delegate_result` prints the command. Claude sessions can be continued
interactively and steered from claude.ai with Remote Control:

```sh
cd /path/to/project
claude --resume SESSION_ID --remote-control
# Or continue a Codex session:
codex resume THREAD_ID
```

### HTTP

The server is OpenCode's standard API (`/session`, `/session/:id/prompt_async`,
`/permission`, `/event`, ...), all behind basic auth.

## Build / Run / Test

One-time setup on a new machine:

```sh
brew install anomalyco/tap/opencode   # or sync.sh brewfile
dotfiles apply                        # feature agents.opencode (profile desktop) links ~/.config/opencode/*

# Local files: base URL, a scoped LiteLLM virtual key, a server password.
umask 077
install -d -m 700 ~/.local/share/opencode/homelab
printf '%s' 'https://<gateway host>/v1' > ~/.local/share/opencode/homelab/base-url
# Create a key scoped to the configured model aliases in the gateway admin UI.
# Copy only that key, then save it without placing it in a shell argument:
(umask 077; pbpaste > ~/.local/share/opencode/homelab/litellm.key)
(umask 077; openssl rand -base64 32 | tr -d '\n=' | tr '+/' '-_' > ~/.local/share/opencode/homelab/server-password)

chmod 600 ~/.local/share/opencode/homelab/{base-url,litellm.key,server-password}
dotfiles apply                        # the server's LaunchAgent waits for opencode and server-password
```

Then grant **Full Disk Access** to `~/.local/libexec/opencode-stable/bin/opencode`
(System Settings → Privacy & Security → Full Disk Access → **+** → Cmd+Shift+G).
Grant access when the server or its workers need protected directories or
external volumes. If a worker stalls at a privacy prompt, check the server's
stable executable and Full Disk Access entry.

Checks:

```sh
opencode models homelab        # verify the configured local model aliases
oc                             # TUI; ask: "call delegate_status"
```

End-to-end: ask the coordinator to start a read-only `claude` job with model
`haiku`, effort `low`, and a `codex` job with effort `low`, each listing the
files in a scratch directory. Completion checks run at the configured polling
interval; notices also depend on successful delivery. Worker latency is
provider-dependent. These checks use live model accounts and can incur usage.
For the local mock-based regression suite, run from the dotfiles repository root:

```sh
python3 -B -m unittest discover -s tests -v
```

The plugin tests (`Delegate`, `DelegateJobs`, `OpencodeHomelab`) require Bun
and the plugin dependencies installed by OpenCode, and skip without them. They
use a fake worker and a stand-in OpenCode client without calling a model
provider.

The plugin is TypeScript run by OpenCode's Bun runtime; there is no build step.
After editing it or the config, restart the server (below).

## Operations

| What | How |
| ------ | ----- |
| Process / auth boundary | `launchctl list com.ashtonian.opencode` should have a PID. An unauthenticated request returning `401` checks reachability/auth only; use the health request below to check the server. |
| Server logs | `~/Library/Logs/opencode/server.{stdout,stderr}.log` (startup); `~/.local/share/opencode/log/opencode.log` (runtime, including the plugin's job start, cancel and notice-delivery messages: grep for the job id) |
| Restart (after editing config or plugin, or upgrading) | `launchctl kickstart -k gui/$(id -u)/com.ashtonian.opencode`. Running jobs keep going and are picked up again. |
| Job files | `~/.local/state/opencode-delegate/jobs/<id>/`: `prompt.md`, `events.jsonl`, `stderr.log`, `result.md`, `exit`; `notifying` while a notice is being delivered, `notice.json` (attempts so far and when the next is due) while it is undelivered, `notified` (when, and `delivered` or `dropped: <why>`) once it is settled |
| Jobs in flight | `ls ~/.local/state/opencode-delegate/active/`: one empty file per job that is running or whose notice is owed. Each sweep reads only these jobs, so its cost does not grow with the jobs kept |
| Job store size | At most `DELEGATE_MAX_JOBS` settled jobs, none settled longer ago than `DELEGATE_RETENTION_DAYS`, plus the jobs in flight (`DELEGATE_MAX_RUNNING` running). Removal runs at server start and every `DELEGATE_PRUNE_MS` |
| Live worker output | `tail -f ~/.local/state/opencode-delegate/jobs/<id>/events.jsonl` |
| Usage / metrics | Gateway admin UI for the scoped key; job results expose Claude cost/turns when present. This plugin adds no metrics endpoint. |

Authenticated health check (reads the password into memory; does not put it in
command arguments or print it):

```sh
python3 - <<'PY'
import base64
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

password = (Path.home() / '.local/share/opencode/homelab/server-password').read_text().strip()
token = base64.b64encode(('opencode:' + password).encode()).decode()
port = os.environ.get('OPENCODE_PORT', '4096')
request = Request(f'http://127.0.0.1:{port}/global/health',
                  headers={'Authorization': 'Basic ' + token})
with urlopen(request, timeout=5) as response:
    print(json.dumps(json.load(response)))
PY
```

Expect `healthy: true` and the running version. This does not check the gateway
or worker authentication. Restarting interrupts active coordinator responses
and attached sessions; detached workers survive and are recovered by the plugin.
Service logs have no rotation configured by these scripts.

### Failure modes and troubleshooting

- **The coordinator does not answer or errors on every message.** Check the
  server log and the gateway's health/model list in its admin UI. Confirm the
  base URL ends in /v1 and the configured model aliases exist. A 401 means the
  gateway key is rejected; rotate or correct it. A timeout requires checking
  gateway/backend availability. Avoid pasting the key into command arguments or
  logs when testing.
- **A job fails at once.** Read `stderr.log` in its job directory. `command not
  found` means `DELEGATE_*_BIN` or the LaunchAgent's `PATH` is wrong. An auth
  error means the CLI's login expired: run `claude` or `codex` interactively once.
- **A job stays `running` with no new events for a long time.** `tail` its
  `events.jsonl`. If a worker is stuck on a path under `/Volumes`, the Full Disk
  Access grant is missing or off: check that the server runs the stable copy
  (`ps -axo command | grep opencode-stable`) and that the grant is on.
- **A job shows `lost`.** The worker died without the wrapper recording an exit
  code (reboot, or a kill outside `delegate_cancel`). The job's session can
  still be continued with `delegate_reply` if a worker session id was recorded.
- **No `[delegate]` notice arrived.** The plugin checks every 5 s and delivers
  a notice until the server accepts it. If the job directory has `exit` but no
  `notified`, delivery is failing: `notice.json` holds the attempts so far and
  when the next is due, and `~/.local/share/opencode/log/opencode.log` has a
  `could not notify` line per attempt with the reason (grep for the job id).
  The job stays in `active/` and is retried, across server restarts, until
  `DELEGATE_NOTICE_ATTEMPTS`. A `notified` file reading `dropped: ...` means
  the owning session was deleted or every attempt failed; `delegate_result`
  still reads the job.
- **A `[delegate]` notice arrived twice.** The second one says an earlier
  delivery may have reached the session. It is sent when an attempt ended
  without an answer (a timeout, a dropped connection, a server restart
  mid-delivery), since the server may or may not have taken the first.
- **The server does not start, and `server.stderr.log` says `not starting`.**
  Exit 78: `server-password` is missing, open to group or others
  (`chmod 600`), unreadable or empty. Fix the file; launchd starts the server
  again.
- **`delegate_start` refuses with "jobs are already running".** The cap
  (`DELEGATE_MAX_RUNNING`) is reached. Wait or cancel one.
- **The provider rejects a job.** Preserve the reported error and follow the
  provider's guidance. Retrying does not establish that a task succeeded; inspect
  the job's exit status and final result.

## Security

- **The server is a shell on this Mac.** Anyone who can authenticate can run
  agents with bypassed permissions. It binds to loopback unless
  `OPENCODE_HOSTNAME` names another address for the LAN or VPN. It uses plain
  HTTP, so the basic-auth
  password crosses the network unencrypted when `OPENCODE_HOSTNAME` is set to
  anything but loopback. Keep it off any public network.
- **Write access is not approved per job.** The global `permission` block
  allows `delegate_write`, so write-access jobs start without asking; set it to
  `ask` in `coordinator.md` to restore approval per directory (`always`) or per
  job (`once`). Claude read jobs expose only Read/Glob/Grep,
  with inherited settings and MCP tools restricted; Codex read jobs use its
  read-only filesystem sandbox. Read access still permits reading accessible
  private files and is not a confidentiality boundary.
- **Worker environment is inherited with specific removals.** The plugin removes
  `OPENCODE_SERVER_PASSWORD`, `OPENCODE_SERVER_USERNAME`, and CLAUDECODE. Other
  environment variables and the user's CLI authentication remain available.
  CLI sandbox/tool controls do not establish isolation from every inherited
  setting or external integration.
- **Secrets stay out of this repo.** It is public and auto-pushed. The gateway
  URL, key and password live in `~/.local/share/opencode/homelab/` (0700). Job
  directories are 0700 and their files 0600, because briefs and worker output can
  contain sensitive material.
- **Scope the gateway key on the gateway.** Restrict it to the configured model
  aliases and revoke it independently when needed. The public config does not
  enforce server-side key policy.
- **Job ids are validated** before they are used as paths.

## Code Map

| Path | Purpose |
| ------ | --------- |
| `feature.toml` | What `dotfiles apply` installs: a link per file under `home/`, and on macOS the server's LaunchAgent once opencode and its password exist |
| `home/.config/opencode/opencode.jsonc` | Providers, models, default agent |
| `home/.config/opencode/agents/coordinator.md` | Coordinator prompt and permissions |
| `home/.config/opencode/plugins/homelab.ts` | Loads the local gateway credentials for the homelab provider |
| `home/.config/opencode/plugins/delegate.ts` | Job store, worker commands, completion notices, the five `delegate_*` tools. Linked; Bun resolves its imports from the link's location, `~/.config/opencode/node_modules`, where OpenCode installs them |
| `../../bin/opencode-server` | LaunchAgent entry point: loads the password, runs `opencode serve` from the stable path |
| `../../bin/stable-exec` | Runs a Homebrew CLI from a fixed path so privacy grants survive upgrades |
| `launchagents/com.ashtonian.opencode.plist` | The always-on server |
| `../../lib_sh/opencode.sh` | `oc`, `ocweb` |
