# Running a Gas City fleet

The orchestrator is Gas City (`gc`). Its bundled `gastown` template supplies roles and workflows. Use one Gas City city per execution host and one shared Beads board per group that may see the same work. A city owns local sessions, prompts and recovery. The shared board tells operators which issue is ready, who claimed it and which change unblocks the next repo. GitHub owns the issue, PR, CI and release. You supply one checkout per active agent, including reviewers.

## Install on each participating Mac

Add the feature to the existing enable list in `~/.config/dotfiles/machine.toml`:

```toml
[features]
enable = ["agents.gascity"]
```

```sh
dotfiles check
dotfiles apply --dry-run
dotfiles apply
~/.dotfiles/sync.sh brewfile
command gc version
bd version
dolt version
tmux -V
```

Homebrew's core `gascity` formula supplies Gas City and brings in Beads, Dolt, jq, tmux and flock. Each has its own version in Homebrew, and `brew upgrade gascity` can upgrade Beads and Dolt with it. The reference versions for this guide are Gas City **1.5.3**, Beads **1.4.2** and Dolt **2.9.0**. Record actual versions on each host before working against a shared board. Upgrade all board clients together when the schema changes, and Gas City before Beads: Beads 1.4 migrates a store that 1.3 made one way (`bd migrate schema`, after a backup made with the older bd), refuses a Dolt older than 2.6.0 on `PATH` or on a server it talks to, and needs Gas City 1.5.2 or later ([Gas City 1.5.2 upgrade guide](https://github.com/gastownhall/gascity/releases/tag/v1.5.2), [Beads 1.4.0 release notes](https://github.com/gastownhall/beads/releases/tag/v1.4.0)). Sign into the installed Claude and Codex CLIs in each intended OS account. Check `claude auth status` and `codex login status` in the shell that will launch sessions. Provider credentials stay in that account. Beads reports anonymous usage metrics (the commands run, its version and the OS) from each account until `bd metrics off` is run there.

## Stage one host

Run this in a shell for the intended trust boundary. Choose a fresh private city directory for each host. The example keeps each city's managed ledger local. The team board is a separate directory and database.

```sh
umask 077
CITY="$HOME/.local/share/cities/workbench-a"
command gc init "$CITY" --no-start --template gastown \
  --providers claude,codex --default-provider claude
```

Edit the existing provider tables in the generated `city.toml` before starting any session. The v1.5.3 built-ins default to unrestricted permissions. Set these explicitly, including for the coordinator and pack agents using those providers:

```toml
[providers.claude]
base = "builtin:claude"
option_defaults = { permission_mode = "auto-edit" }

[providers.codex]
base = "builtin:codex"
option_defaults = { permission_mode = "suggest", model = "gpt-6.3-astra" }
```

Use an implementation identity without branch-protection bypass, and require review on the target branch. Give the reviewer read access. Inspect the resolved configuration with `command gc --city "$CITY" config show`, including pack providers, permission modes, startup hooks, standing sessions and refinery/landing orders. Disable auto-landing and additional worker pools before pointing the city at real repos. Count coordinator, patrol and review sessions against the host budget. Start with a disposable copy and one named worker.

For a manual pilot using the stock v1.5.3 Gas Town pack, add these overrides to the stopped city's `city.toml`. Make Mayor available on demand, and reserve the other seats for explicit dispatch. A zero-agent start preview alone can miss a pool that scales up after the first reconciliation.

```toml
[[patches.named_session]]
template = "gastown.mayor"
mode = "on_demand"

[[patches.named_session]]
template = "gastown.deacon"
mode = "on_demand"

[[patches.named_session]]
template = "gastown.boot"
mode = "on_demand"

[[patches.agent]]
name = "bd.dog"
suspended = true

[[patches.agent]]
name = "gastown.dog"
suspended = true

[[patches.agent]]
name = "core.control-dispatcher"
suspended = true

[[patches.agent]]
name = "gastown.deacon"
suspended = true

[[patches.agent]]
name = "gastown.boot"
suspended = true
```

Validate the effective configuration and inspect `gc session list` after the supervisor's first reconciliation. If enabling automatic pack workflows later, explicitly restore their workers and budget those sessions.

For the first pilot, leave product rigs unregistered so their refinery, witness and polecat templates are never activated. For a city-local worker, place this in `agents/parser-one/agent.toml` under the city. Substitute an absolute path on **that host**. Give the reviewer its own copy. Keep checkout-creation and checkout-reset hooks off the supplied copies.

```toml
scope = "city"
work_dir = "/work/slots/parser-one"
provider = "claude"
nudge = "Read the approved plan, prepare a draft PR and hand the root unit to the human owner for acceptance."
```

Link the feature's [architectural review brief](home/.config/gas-fleet/architecture-review.md) once per stopped city. Run as the account that owns that city. For an existing link, check that it resolves to the installed brief.

```sh
install -d -m 700 "$CITY/prompts"
ln -s "$HOME/.config/gas-fleet/architecture-review.md" "$CITY/prompts/fleet-architecture-review.md"
```

A reviewer's `agents/parser-review/agent.toml` selects the brief explicitly:

```toml
scope = "city"
work_dir = "/work/slots/parser-review"
provider = "codex"
option_defaults = { permission_mode = "suggest", model = "gpt-6.3-astra" }
prompt_template = "prompts/fleet-architecture-review.md"
nudge = "Review the assigned revision and return the evidence to the dispatcher."
```

Before dispatch, `command gc --city "$CITY" prime parser-review --strict` should print **Architecture and production readiness review**. When updating an existing city, add the link and reviewer setting while the slot is idle, then verify the rendered prompt before assigning its next PR.

Gas City v1.5.3 selects the runtime **city-wide**. Keep local tmux on each Mac and operate the other cities over an existing verified SSH connection. For a city whose *every* session should run on one remote host, the city setting is `[session] provider = "ssh:builder-a"`. SSH does not distribute a single city's agents across several Macs. [Upstream runtime and transport](https://github.com/gastownhall/gascity/blob/v1.5.3/docs/guides/configuring-an-agent.md)

## Connect the shared work board

Have the operator provision a dedicated Dolt database on Dolt 2.6.0 or newer, a SQL login with rights on that database and no other, and a certificate for the endpoint. Install its CA through your trusted workstation configuration. Initialize once, in an empty private board directory. Supply the password from the account's credential manager to the board commands. Keep board exports out of the city supervisor, global shell startup and other trust contexts.

```sh
BOARD="$HOME/.local/share/work-boards/example"
install -d -m 700 "$BOARD"
# Set BOARD_HOST, BOARD_PORT, BOARD_USER, BOARD_DB and BEADS_DOLT_PASSWORD privately.
export BEADS_DOLT_PASSWORD BEADS_DOLT_SERVER_TLS=1
(cd "$BOARD" && bd init --server --external --server-tls \
  --server-host "$BOARD_HOST" --server-port "$BOARD_PORT" --server-user "$BOARD_USER" \
  --database "$BOARD_DB" --prefix team --skip-hooks --skip-agents)
bd -C "$BOARD" dolt test
```

For subsequent hosts distribute the first board's non-secret `.beads/metadata.json` and `.beads/config.yaml` into the same private directory structure (`install -d -m 700 "$BOARD/.beads"`) after inspecting them. Supply credentials and TLS on each host. Beads sends the password only to a server the account itself has named. `bd init` named it on the first host; a host that learned the address from the copied files names it once, in the shell of its first board command, and Beads keeps it for that board in `~/.config/beads/trusted-endpoints.json`:

```sh
BEADS_DOLT_SERVER_HOST="$BOARD_HOST" bd -C "$BOARD" show ISSUE_ID
```

Without it that command stops at `dolt_server_host for this workspace is ..., which no private source has confirmed. Your dolt-server credential was not sent`. `bd dolt test` does not catch this: it reports a successful connection either way. Use `bd -C "$BOARD" show ISSUE_ID` on both hosts to check they see the same scratch issue before dispatch. Run board commands outside a Gas City worker environment that sets `BEADS_DIR` or other store overrides. Never copy runtime data, credential files or a running city's internal store between Macs.

### A Mac with a private database CA

An OpenSSL probe using a CA file and a native Go client using the macOS trust store can get different verification results. For a Mac where the CA is already trusted, use the direct setup above. For an operator who wants trust scoped to this board, Beads 1.4.2 also offers an **experimental** local proxy for an external server. It accepts an explicit PEM CA and verifies the upstream endpoint. The remote Dolt service holds the issues and claims. The proxy runs locally and keeps connection metadata in the board directory.

Start with a fresh private board directory for this mode. Obtain the CA from the cluster operator over a trusted channel. Supply `BEADS_PROXIED_SERVER_EXTERNAL_PASSWORD` to the operator’s board commands through the approved credential manager. Keep it out of city startup and model sessions.

```sh
(cd "$BOARD" && bd init --proxied-server \
  --proxied-server-external-host "$BOARD_HOST" --proxied-server-external-port "$BOARD_PORT" \
  --proxied-server-external-user "$BOARD_USER" --proxied-server-external-tls \
  --proxied-server-external-tls-ca-cert-path "$BOARD_CA" \
  --database "$BOARD_DB" --prefix team --skip-hooks --skip-agents)
(cd "$BOARD" && bd ready)
```

Use an absolute path for `BOARD_CA`. Commission the connection with a disposable issue and two distinct claim actors. Query the remote database independently to confirm it holds the same issue ID, assignee and dependencies. An existing workspace needs its normal migration or adoption procedure before changing mode.

## Approve one issue or a chunk

Give the planner read access. Have the dispatcher post the proposal as a **standalone plan comment** on the issue with the scope, exclusions, affected repos and lanes, immutable source revisions, dependency/release gates, acceptance tests and decisions you are being asked to make. Use one comment for an entire small issue. On a large RFC, use one comment per independently reviewable chunk. A sign-off on chunk 1 leaves chunk 2 awaiting approval. Include downstream SHAs or version constraints when they affect the decision.

As the human owner, you decide whether this unit is worth starting and what success means. Have the planner include the **why now**, current behavior, proposed change and architectural rationale, source links, affected users or tenants, evidence needed for acceptance, and the consequence of deferring. Ask for a split, a revision, a named dependency or a hold when those would change the decision. The dispatcher keeps the implementation blocked until you approve a specific version.

Give every planner the installed brief at `~/.config/gas-fleet/work-plan.md`. The dispatcher checks the requested decision and the reasoning before posting. The approval digest binds the full text. The human judges whether the evidence is sufficient. [Planning brief and comment outline](home/.config/gas-fleet/work-plan.md)

For example, a routine request could say “Approve correcting the retry example in the CLI guide. The example retries four times while the existing test fixes the contract at three. Updating the example now removes ambiguity for callers and adds no runtime cost. Changing the implementation would break the published contract. Run the documented example and check it against the contract test. A revert restores the prior text.”

For a deep request, consider changing how multiple workers claim a tenant’s next job. Show the duplicate-claim evidence and expected traffic, compare a transactional claim with partitioning the queue and deferring, and explain who bears lock contention or migration cost. Separate first-deploy mixed-version behavior from steady-state throughput and maintenance. Ask for approval of a two-tenant concurrency experiment first if the ordering guarantee is unknown. Specify its fixture, success condition and owner. A production rollout gets its own decision once the measurements exist.

The operator selects the plan comment and the trusted owner's numeric GitHub ID. The ID comes from private dispatcher configuration. The number after `#issuecomment-` in the plan's URL is its comment ID. Run:

```sh
repo=example/parser
issue=42
plan=123456
fleet-plan show "$repo" "$issue" "$plan"
```

Review the quoted plan printed by the tool. To approve, paste its final command line as **a new comment of your own on the issue**. To request changes, reply with the feedback and leave approval pending. To put previously approved work on hold, post `/fleet hold 123456` in its own comment. The planner revises the plan and the owner approves its new digest.

Before assigning implementation, the intake operator runs:

```sh
fleet-plan check "$repo" "$issue" "$plan" --owner-id "$FLEET_OWNER_ID" &&
  fleet-slot-check "$slot" "$EXPECTED_ORIGIN" &&
  bd -C "$BOARD" --actor "$ACTOR" update "$IMPLEMENTATION" --claim
```

The check reads all issue-comment pages. It requires an open issue and the latest owner decision for this plan to be an unedited approval matching its current content. It returns the approval URL for the bead. Recheck immediately before launch, at scope changes and before accepting a handoff. A failed check parks the work; a running process needs an explicit pause. Preserve the original plan ID on the bead. A replacement comment requires explicitly rebinding that chunk.

Keep the approval account's write credential outside worker sessions. A bot or CLI posting with the owner's own GitHub credential appears as that owner. With a shared GitHub identity, use manual dispatch from an operator-only session until worker write credentials are separated. The CLI verifies evidence; permission to start sessions and edit the trusted owner ID belongs to the dispatcher. A plain board edit cannot attest to human approval.

For your morning inbox, apply a shared triage label such as `needs-plan-approval` to the source issue and save a GitHub search for open issues with that label in eligible repos. Put the plan permalink and requested decision at the top of each issue. After your decision, the dispatcher records the approval URL and removes the inbox label. Keep a second view for scope changes and reviews that need a human choice. Labels organize the inbox; only the verified owner decision releases work.

## Break an approved plan into concurrent work

A large approved plan needs splitting before several implementers can work it at once. Give one seat the planning role, its own read copy of the repository and the installed brief at `~/.config/gas-fleet/work-breakdown.md`. Link the brief once per stopped city:

```sh
ln -s "$HOME/.config/gas-fleet/work-breakdown.md" "$CITY/prompts/fleet-work-breakdown.md"
```

The planning seat's `agent.toml` selects it:

```toml
scope = "city"
work_dir = "/work/slots/parser-plan"
provider = "claude"
option_defaults = { permission_mode = "auto-edit" }
prompt_template = "prompts/fleet-work-breakdown.md"
nudge = "Break the assigned owner-approved plan into concurrently claimable units. Return the breakdown and its graph plan to the dispatcher."
```

Assign it the approved plan at a full SHA, the approval comment, the target branch and the number of implementation seats. It commits a `breakdown.md` and a `breakdown.graph.json` beside the plan. Each unit has one owner and one PR, a declared write set, the handoffs it consumes and produces, its acceptance evidence and its validation lane. Units whose write sets overlap are never ready together. The planner holds no board credential. The dispatcher reads the breakdown, opens its PR and applies the graph in one atomic write:

```sh
bd -C "$BOARD" create --graph breakdown.graph.json --dry-run
bd -C "$BOARD" create --graph breakdown.graph.json
bd -C "$BOARD" ready
```

A graph never overwrites an existing issue. Beads refuses one of more than 1,000 items, counting its issues, edges and assignments together, and only when it applies it: the dry run passes a larger one. Split a larger breakdown into several graphs, each applied as its own atomic write. Before applying, check that no open bead already carries one of the graph's `external_ref` values. As handoffs land, give the planner the current board state; it proposes only new nodes and changed descriptions that reference existing bead IDs. A change to scope, acceptance or a product decision returns to the owner as a new plan approval. Count the planning seat in the host's session budget; it runs on demand and stays reserved while idle, like the reviewer.

## Feed the work board

Use one intake writer per board. Link each source with a stable key and keep its revision separately. Import a second time by updating the existing bead. Reconcile closed items as well as open items. A partial page scan or API failure must leave the cursor unchanged; overlap scans on retry and periodically reconcile the full set. A newly discovered source starts in triage.

| Input | Stable key | What the operator imports |
| --- | --- | --- |
| RFC or lane in Git | Repo and durable RFC/lane ID | Link to the path at a commit. Keep accepted scope, status and ownership rules. An historical plan is evidence. |
| GitHub issue | Repository and issue number | Owner, lane, dependencies, acceptance criteria and existing PR. Reuse the issue's bead when several documents point to it. |
| Draft or open PR | Repository and PR number | Original implementation owner, base and head SHAs, linked issues, CI and overall review state. Each changed head needs a fresh review decision. |
| Review finding | PR and GitHub review-thread ID | Resolution state, outdated state, path and URL. An outdated unresolved thread still needs triage. Route feedback to the original worker. |

For repeatable intake, use the paginated endpoints. The issue endpoint includes PRs, so filter them out before creating issue records. Inspect every open PR, even when the linked issue is already assigned:

```sh
gh api --paginate "repos/$repo/issues?state=open&per_page=100" \
  --jq '.[] | select(has("pull_request") | not) | [.number, .html_url, .updated_at] | @tsv'
gh api --paginate "repos/$repo/pulls?state=open&per_page=100" \
  --jq '.[] | [.number, .base.sha, .head.sha, .html_url] | @tsv'
```

Read the repo's current RFC index or assignments file at a known commit, then follow its links to the current issue. For actual review threads, fetch their GraphQL IDs and resolution state (the PR's overall review decision is a separate input):

```sh
gh api graphql --paginate -F o="${repo%/*}" -F r="${repo#*/}" -F n="$PR_NUMBER" -f query='
query($o:String!, $r:String!, $n:Int!, $endCursor:String) {
  repository(owner:$o, name:$r) { pullRequest(number:$n) {
    headRefOid reviewThreads(first:100, after:$endCursor) {
      nodes { id isResolved isOutdated path } pageInfo { hasNextPage endCursor }
    }
  } }
}' --jq '.data.repository.pullRequest'
```

A useful issue expands into plan, owner approval, implementation and exact-head review beads. Link implementation to the approval bead with `bd dep add "$IMPLEMENTATION" --blocked-by "$APPROVAL"`. The dispatcher closes that blocker after verifying the human decision and records its URL. A reviewer can start from an already open PR. Persist the same PR number and issue owner across pushes. This pilot uses an operator to reconcile these records; the commands above only read GitHub.

## Start the morning's three queues

Suppose the parser, gateway and shared library each have outstanding GitHub issues. Inspect open PRs first. Have **one intake operator** create a bead per issue URL. Check existing beads (including closed ones) on re-intake. An external reference is a lookup key; the read and create below are separate operations.

```sh
repo=example/parser
gh issue list --repo "$repo" --state open
gh pr list --repo "$repo" --state open
url=$(gh issue view 42 --repo "$repo" --json url --jq .url)
bd -C "$BOARD" list --all --limit 0 --external-ref "$url"
# Only if there is no bead for this issue:
bd -C "$BOARD" create "Parser: reject a truncated record" --type task --external-ref "$url"
bd -C "$BOARD" ready
```

Before assigning a *fresh* slot, compare its exact fetch URL and check its working tree. Gitstead is optional. If it manages this repo, run the lookup on the machine that owns the copy.

```sh
slot=$(gitstead path parser 1)       # or set slot to an existing path
fleet-plan check "$repo" "$issue" "$plan" --owner-id "$FLEET_OWNER_ID" &&
  fleet-slot-check "$slot" https://github.com/example/parser.git &&
  bd -C "$BOARD" --actor builder-a-parser-one update "$ISSUE_ID" --claim
```

A successful preflight prints the checkout's HEAD. The board claim reserves the issue. Use a unique actor per slot and one session per copy. After the claim succeeds, run these in the city shell:

```sh
command gc start "$CITY"
command gc --city "$CITY" session new parser-one --no-attach
command gc --city "$CITY" session list
```

Give the returned session the claimed issue, branch and acceptance criteria. Attach with `command gc --city "$CITY" session attach "$SESSION_ID"`. Record the slot, session ID, branch, bead and draft PR on the board. To speak to the city coordinator, attach to `mayor`.

On another host use a different actor and claim a different ready item. Keep a live claim current with `bd -C "$BOARD" --actor builder-a-parser-one heartbeat "$ISSUE_ID"` at intervals shorter than its lease. Stop on loss of ownership. If a claim fails, inspect its owner before launching. For parallel work within one repo, split independent acceptance criteria across beads and assign each its own copy.

Across three four-slot hosts, reserve one Astra reviewer per host. The other nine slots can give nine different project queues one implementer each. An idle reviewer stays available for review. Idle implementation capacity can take a second, independent chunk of a busy project after project coverage is satisfied. Subtract any standing agents, manual sessions and unavailable hosts from the budget first. Give smaller hosts bounded edits and send heavy Go race tests or generation to CI. Increase to five or six sessions only where measured memory, disk, review throughput and account limits permit.

## Choose a host and control local load

A bead is claimed in the shared database; a Gas City session starts on one host. One dispatcher selects the host before claiming. Keep a small private inventory of each slot's role, permitted repos and account, supplied copies, active attempt and last-seen time. Snapshot local city sessions, manual sessions, disk headroom and the host build queue. Exclude unreachable hosts, reserved review slots, incompatible copies or identities, and hosts with stale observations.

First serve ready projects with no active implementer. For a particular job, prefer its existing branch/session for follow-up, then its home host if it fits. For overflow pick the eligible host with the most free implementation capacity relative to its limit. Break ties by the oldest waiting work and rotate hosts on equal fit. A free terminal on a memory-pressured machine cannot accept a heavy build. For example, if the laptop is full and the workstation has a free worker and the right checkout, claim as the workstation slot and start there. If both are idle, leave the job on the home host.

Serialize assignments per slot and inspect the local session immediately before starting. An issue claim reserves an issue; independent claims for different issues can still target the same slot. Use a single dispatcher for this pilot. If launch fails after claiming, record the attempt and check for a surviving session before releasing the claim. A future automatic dispatcher needs a durable slot reservation as well as the issue claim.

Keep two budgets on each Mac: live sessions and admitted build/test work. Leave a reviewer seat available and count manual and support agents in the session budget. Route focused checks through existing repo wrappers, heavy validation to the host's build gate or CI, and benchmark runs to the reserved runner. On a laptop also consider sleep and loss of LAN connectivity. Re-evaluate pending jobs when a slot, build gate or subscription window opens; preserve in-flight work on its existing branch.

## Unblock a downstream consumer

Create one producer bead for the module change and one consumer bead for adoption. If the consumer requires a published tag, give publication its own bead and record that tag before closing it. Set the dependency direction explicitly:

```sh
bd -C "$BOARD" dep add "$RELEASE" --blocked-by "$LIB_CHANGE"
bd -C "$BOARD" dep add "$ADOPTION" --blocked-by "$RELEASE"
bd -C "$BOARD" ready
```

For a consumer with relative Go replacements, keep its pinned sibling copy in the expected layout. Test the base pin, then the candidate producer SHA in a disposable paired workspace. Record both SHAs and the test command. Release the implementation slot while CI or an owner-held tag is pending.

## Have Astra review a Claude draft

Hand Astra the approved plan link and revision, repository and PR, target branch, full base and head SHAs, checks for that head, prior findings and relevant RFC or consumer evidence. The dispatcher can collect the GitHub evidence while the reviewer reads its own checkout:

```sh
gh pr view "$PR" --repo "$repo" --json baseRefName,baseRefOid,headRefOid,url
gh pr diff "$PR" --repo "$repo"
gh pr checks "$PR" --repo "$repo"
```

Read the branch and both SHAs again after collecting evidence. If any moved, refresh the packet. Astra reads the changed path end to end, including unchanged callers and downstream effects. It returns an architectural verdict, concrete findings, readiness evidence, rollout and recovery implications, and a decision for the owner. The [reviewer's actual instructions](home/.config/gas-fleet/architecture-review.md) cover failure behavior, tenant and permission checks, concurrency, telemetry, SQL and index choices, and opportunities to simplify the design.

The dispatcher copies Astra's report verbatim into a **top-level PR conversation comment** and records its URL on the bead. Use the report from the assigned read-only session. `fleet-plan` checks the owner's decision and the reviewed revisions; the dispatcher supplies the report's provenance. Material defects go to the implementation owner recorded on the bead. Missing evidence goes to whoever can supply the relevant fixture, query plan, CI or operational check. After a fix, Astra reconciles the findings against the new revision.

## Decide when a unit is finished

Maintain two owner inboxes in the appropriate trust context. Open issues labeled `needs-plan-approval` are proposals. Open PRs labeled `needs-owner-acceptance` have a readiness packet. Each finishing packet links the approved plan, its acceptance criteria and evidence, Astra's report, CI, outstanding threads, rollout/rollback steps and any follow-up with an owner. The root unit stays open while the decision is pending.

Astra starts its report with `/fleet review TARGET_BRANCH BASE_SHA HEAD_SHA ready`, using full commit IDs. For example, a change that lists records for one tenant might pass an isolation test but still need a representative query plan. Astra reports `evidence`, identifies the missing plan and asks the implementer to return it. If the implementation leaks a record across tenant boundaries, the verdict is `changes`. Only `ready` presents the owner with an acceptance action.

```sh
# PR is the number, REPORT_COMMENT the numeric ID of the selected top-level report.
fleet-plan show-finish "$repo" "$PR" "$REPORT_COMMENT"
```

For example, consider a PR that lists a tenant’s open orders newest first. A useful human handoff could read:

> **Evidence needed.** The service uses the existing tenant-scoped query path. The two-tenant integration test linked in CI covers the list and its next page. The query filters by tenant and status, sorts by creation time and ID, and limits the page. The fixture contains only a few rows per tenant. Before rollout, compare the existing index with a candidate on `(tenant_id, status, created_at, id)` using representative tenant sizes and the actual engine. Record rows examined, sort cost and insert overhead. Return the plan comparison to the implementation owner. The broader repository refactor can wait.

This is an illustrative report. A real handoff names the exact revisions and links the specific code, test result and query-plan artifact.

Read the quoted report. Accept that exact version by posting the printed `/fleet accept …` line in a new PR conversation comment. To request changes, give the implementation owner the specific findings and post `/fleet hold-finish` as a standalone comment if an earlier acceptance exists. You can also defer, split a follow-up or require a staged release. If the change expands the approved scope, return the affected chunk to plan review.

```sh
fleet-plan check-finish "$repo" "$PR" "$REPORT_COMMENT" --owner-id "$FLEET_OWNER_ID"
```

The check requires an open PR, a ready report for its current target branch, base and head, and the configured owner's unedited acceptance of that exact report. An edited report, newer hold or changed revision requires renewed acceptance. The acceptance is a fleet handoff. The operator separately checks required GitHub reviews, CI and unresolved threads and uses the repository's ordinary landing process, matching the reviewed head. Keep automatic landing disabled until this handoff. Mark the implementation landed only when the PR merges. If the plan includes rollout or consumer validation, keep those steps open until the agreed evidence arrives.

## Resume after sleep or an account limit

Inspect `command gc --city "$CITY" session list`, the bead's owner, the existing branch and the current PR. Reattach to the matching session. A dirty copy with matching ownership belongs to that attempt. Keep an unreachable host's work reserved until the original session and branch are reconciled. On a subscription limit, save progress and park that profile until its reset. Other eligible slots can take independent ready issues.

### Choose an implementation provider per attempt

Let an idle implementation seat use the approved signed-in account with available allowance. For a fresh Astra implementation change only that worker’s definition and validate the resolved configuration before launch. Keep the city-wide Codex default and the separate reviewer in `suggest` mode.

```toml
scope = "city"
work_dir = "/work/slots/parser-one"
provider = "codex"
option_defaults = { permission_mode = "auto-edit", model = "gpt-6.3-astra" }
nudge = "Use the claimed issue and approved plan. Return scope changes to the owner and hand the draft to the independent reviewer."
```

When switching an existing attempt, record the issue, approval permalink, owner, branch, last commit, test results and unfinished changes. Park the old session and verify it is stopped. Preserve uncommitted work before transfer. Verify the checkpoint in the receiving copy, recheck the human approval and update the claim and attempt together under the single dispatcher before resuming. A provider change within the same approved scope can reuse the plan. If both accounts are exhausted, park the unit. If only the reviewer is exhausted, queue the PR for independent Astra review. Reserve enough capacity for waiting reviews before spending the same account on another implementation.

## Keep a client engagement separate

Use a separate OS account or machine, city directory, board **service and storage**, SQL/GitHub identities and approved provider login for client work. A second checkout or database name on the personal server does not establish that boundary. Transfer only an approved, sanitized upstream report. Keep inventory, private issue numbers, host addresses, prompts and credentials out of this repository.

[Upstream installation](https://github.com/gastownhall/gascity/blob/v1.5.3/docs/getting-started/installation.md) · [Gas Town configuration recipes](https://github.com/gastownhall/gascity/blob/v1.5.3/docs/guides/gastown-config-recipes.md) · [Beads server configuration](https://github.com/gastownhall/beads/blob/v1.4.2/docs/architecture/dolt.md)
