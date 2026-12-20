# Claude Code launchers (feature agents.claude). `dotfiles apply` copies this
# fragment into ~/.config/dotfiles/generated/zshrc.zsh, which zshrc.zsh sources
# before ~/.zshrc.local, so a local definition replaces one here.

# Enable Claude Code agent teams
export CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1

# _claude_drive_env VOLUMES: set reply to the environment that keeps a session
# working under VOLUMES/<drive> on that drive: its scratch (CLAUDE_CODE_TMPDIR)
# and its commands' caches (DOTFILES_CACHE_HOME, which env.sh turns into
# XDG_CACHE_HOME in the session's shells), where bin/disk-hygiene prunes them.
# ${PWD:A} resolves links such as ~/workgroups to the drive they live on.
_claude_drive_env() {
  reply=()
  local here=${PWD:A} drive
  [[ $here == "$1"/?* ]] || return 0
  drive=${here#"$1"/}
  drive=$1/${drive%%/*}
  command mkdir -p "$drive/tmp" "$drive/cache/xdg" 2>/dev/null || return 0
  reply=(CLAUDE_CODE_TMPDIR="$drive/tmp" DOTFILES_CACHE_HOME="$drive/cache/xdg")
}

# _claude_named_session LAUNCHER MODEL ARGS...: claude under a session name of
# its own. In a gitstead workspace it starts through `gitstead ws run` as
# LAUNCHER ARGS instead (tool.gitstead), which gives it a replica.
_claude_named_session() {
  local launcher=$1 model=$2
  shift 2
  if (( $+functions[_gitstead_route_here] )) && _gitstead_route_here; then
    _gitstead_run "$launcher" "$@"
    return
  fi
  local base="${PWD##*/}"
  # A replica's folder is named for its agent alone (agent-3).
  if [[ -n ${GITSTEAD_WORKSPACE-} && -n ${GITSTEAD_AGENT-} ]]; then
    base="${GITSTEAD_WORKSPACE}-${GITSTEAD_AGENT}"
  fi
  local host="${HOST%%.*}"
  local prefix="${base}@${host}"
  local sessdir="$HOME/.claude/sessions"
  local resvdir="$sessdir/.claudemore-resv"
  local lockfile="$sessdir/.claudemore.lock"
  mkdir -p "$resvdir" 2>/dev/null
  : >>"$lockfile" 2>/dev/null

  # Allocate a unique "${prefix}-N" session name. Concurrent launches (a fleet of
  # panes started together) otherwise race: each scans the session files for the
  # current max suffix before any has written its own, so several land on the same
  # N. Serialise the scan+pick under an flock, and record the chosen name as a
  # reservation marker that sibling invocations also count -- that covers the
  # window between picking the name and claude writing its <pid>.json. Markers are
  # reaped after an hour (by then the json covers the name) and on session exit.
  local name="" lockfd max
  zmodload -i zsh/system 2>/dev/null
  if zsystem flock -t 10 -f lockfd "$lockfile" 2>/dev/null; then
    find "$resvdir" -type f -mmin +60 -delete 2>/dev/null
    max=$(python3 -c '
import sys, os, json, glob
prefix, sessdir, resvdir = sys.argv[1:4]
mx = 0
names = []
for f in glob.glob(os.path.join(sessdir, "*.json")):
    try: names.append(json.load(open(f)).get("name", ""))
    except Exception: pass
try: names += os.listdir(resvdir)
except Exception: pass
for nm in names:
    if nm and nm.startswith(prefix + "-"):
        s = nm[len(prefix) + 1:]
        if s.isdigit(): mx = max(mx, int(s))
print(mx)
' "$prefix" "$sessdir" "$resvdir" 2>/dev/null)
    max="${max//[^0-9]/}"
    [[ -n "$max" ]] || max=0
    name="${prefix}-$((max + 1))"
    command touch "$resvdir/$name" 2>/dev/null
    zsystem flock -u $lockfd 2>/dev/null
  else
    # Lock unavailable after the timeout; fall back to a collision-proof,
    # non-numeric suffix so we neither clash nor poison the counter.
    name="${prefix}-x$$-$RANDOM"
  fi

  # Every session started here runs with permissions bypassed, so claude.ai
  # connector content (mail, Drive, Docs) stays out unless this launch opts in.
  local -a session_env=()
  [[ ${CLAUDE_CONNECTORS:-0} == 1 ]] || session_env+=(ENABLE_CLAUDEAI_MCP_SERVERS=false)
  local -a reply
  _claude_drive_env /Volumes
  session_env+=("${reply[@]}")
  # Setting claude.remote_control (env.sh); a machine whose policy disallows it turns it off.
  local -a remote=(--remote-control "$name")
  [[ ${DOTFILES_CLAUDE_REMOTE_CONTROL:-true} != false ]] || remote=()
  # In a gitstead run, Claude Code's worktrees (a subagent's isolation,
  # --worktree) are replicas claimed from gitstead: counted against the
  # workspace's max_agents, and released when the run ends.
  local -a worktrees=()
  if [[ -n ${GITSTEAD_RUN-} ]]; then
    worktrees=(--settings '{"hooks":{"WorktreeCreate":[{"hooks":[{"type":"command","command":"gitstead ws claim --hook claude-worktree-create"}]}],"WorktreeRemove":[{"hooks":[{"type":"command","command":"gitstead ws release --hook claude-worktree-remove"}]}]}}')
  fi

  echo "Session: ${name}"
  env "${session_env[@]}" claude --model "$model" --effort xhigh --autocompact 335000 \
    --dangerously-skip-permissions --permission-mode bypassPermissions \
    --name "$name" "${remote[@]}" "${worktrees[@]}" "$@"
  local rc=$?
  command rm -f "$resvdir/$name" 2>/dev/null
  return $rc
}

claudemore() {
  _claude_named_session claudemore 'opus[1m]' "$@"
}

claudemax() {
  _claude_named_session claudemax 'fable[1m]' "$@"
}

claudeclean() {
  local removed=0
  for f in ~/.claude/sessions/*.json(N); do
    local pid="${f:t:r}"
    if ! kill -0 "$pid" 2>/dev/null; then
      rm -f "$f"
      ((removed++))
    fi
  done
  echo "Removed ${removed} dead session(s), $(ls ~/.claude/sessions/*.json(N) 2>/dev/null | wc -l | tr -d ' ') active remaining"
}

# Open the gitstead fleet `fleet` (its workspaces come from the overlays'
# gitstead config): one tab per workspace, one split per agent, claudemore in
# each, as tmux -CC panes inside iTerm. gitstead flags pass through:
# `claudefleet --agent astra`, `--launcher iterm`, `--launcher muxy`, `--fresh`.
# One workspace: `gitstead ws open <workspace>`.
claudefleet() {
  gitstead fleet open fleet "$@"
}
