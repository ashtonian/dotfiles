# Claude Code launchers (feature agents.claude). `dotfiles apply` copies this
# fragment into ~/.config/dotfiles/generated/zshrc.zsh, which zshrc.zsh sources
# before ~/.zshrc.local, so a local definition replaces one here.

# Enable Claude Code agent teams
export CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1

# The versions the opus and sonnet aliases run, here and in subagents. Unpinned,
# one Claude Code build has resolved them to the previous version in some sessions
# and the current one in others. Set outright, so a value inherited from an older
# shell never outlives an update. README (AI CLI Helpers) lists what moves with them.
export ANTHROPIC_DEFAULT_OPUS_MODEL=claude-opus-5-6
export ANTHROPIC_DEFAULT_SONNET_MODEL=claude-sonnet-5-6

# _claude_drive_env VOLUMES: set reply to the environment that keeps a session
# working under VOLUMES/<drive> on that drive: its scratch (CLAUDE_CODE_TMPDIR)
# and its commands' caches (DOTFILES_CACHE_HOME, which env.sh turns into
# XDG_CACHE_HOME in the session's shells), where bin/disk-hygiene prunes them.
# REPLY is that scratch, or empty off the drives.
# ${PWD:A} resolves links such as ~/workgroups to the drive they live on.
_claude_drive_env() {
  reply=()
  REPLY=
  local here=${PWD:A} drive
  [[ $here == "$1"/?* ]] || return 0
  drive=${here#"$1"/}
  drive=$1/${drive%%/*}
  command mkdir -p "$drive/tmp" "$drive/cache/xdg" 2>/dev/null || return 0
  reply=(CLAUDE_CODE_TMPDIR="$drive/tmp" DOTFILES_CACHE_HOME="$drive/cache/xdg")
  REPLY=$drive/tmp
}

# _claude_scratch_dir BASE: set REPLY to Claude Code's per-user scratch under
# BASE, BASE/claude-<uid> resolved as Claude Code resolves the shell's
# directory, when a session may take it as a working directory, or to empty.
# Not BASE itself: Claude Code loads skills and subagents from an added
# directory's .claude, and anyone can write to /tmp. Made 0700 when missing,
# as Claude Code makes it.
_claude_scratch_dir() {
  REPLY=
  local scratch=${1:A}/claude-$UID
  [[ -e $scratch || -L $scratch ]] || command mkdir -m 0700 "$scratch" 2>/dev/null
  # A directory and not a link to one (/), owned by this user (U), with no
  # group or other write bit (f:go-w:).
  local -a usable=("$scratch"(N/Uf:go-w:))
  (( $#usable )) || return 0
  REPLY=$scratch
}

# _claude_resumed_id ARGS...: set REPLY to the session ID that ARGS resume.
# False when they resume none by ID: no --resume, its picker, or a name.
_claude_resumed_id() {
  REPLY=
  while (( $# )); do
    case $1 in
      --) return 1 ;;
      --resume=*) REPLY=${1#--resume=} ;;
      --resume|-r) REPLY=${2-} ;;
    esac
    [[ -z $REPLY ]] || break
    shift
  done
  [[ $REPLY =~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' ]]
}

# _claude_session_dir ID: set REPLY to the folder session ID was started in.
# Claude Code keeps the transcript in a folder named for that path with every
# character but letters and digits turned into "-", so the path itself comes
# from a cwd the transcript records at or below it.
_claude_session_dir() {
  REPLY=
  local -a transcripts=(${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/*/$1.jsonl(N))
  (( $#transcripts )) || return 1
  local project=${transcripts[1]:h:t} cwd dir
  while IFS= read -r cwd; do
    cwd=${${cwd#'"cwd":"'}%'"'}
    dir=${cwd[1,$#project]}
    if [[ ${dir//[^A-Za-z0-9]/-} == $project && ( $cwd == $dir || $cwd == $dir/* ) ]]; then
      REPLY=$dir
      return 0
    fi
  done < <(command grep -oE '"cwd":"[^"]*"' "$transcripts[1]" 2>/dev/null | command uniq)
  return 1
}

# claude --resume ID is the line Claude Code prints when a session ends. Typed
# in a gitstead workspace it goes through `gitstead ws run` too: it would
# otherwise run in the workspace's folder, without the session's replica.
# Everything else, a headless run included, is claude as it is.
claude() {
  local REPLY
  if (( ! ${@[(I)-p|--print]} )) && _claude_resumed_id "$@" &&
      (( $+functions[_gitstead_route_here] )) && _gitstead_route_here; then
    _gitstead_run claude "$@"
    return
  fi
  command claude "$@"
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
  # A shell under a session that did not opt in inherits its switch, so an
  # opt-in clears it.
  local -a session_unset=() session_env=()
  if [[ ${CLAUDE_CONNECTORS:-0} == 1 ]]; then
    session_unset+=(-u ENABLE_CLAUDEAI_MCP_SERVERS)
  else
    session_env+=(ENABLE_CLAUDEAI_MCP_SERVERS=false)
  fi
  # Artifacts (pages published to claude.ai) put about 8K tokens of tools and
  # instructions on every request of the session and of most of its subagents.
  # Off unless this launch opts in. Not `enableArtifact = false` in claude.toml:
  # once a settings file says that, no flag or later file turns them back on.
  # Not a permissions deny rule: with its MCP tools denied, Claude Code falls
  # back to a built-in Artifact tool twice their size.
  if [[ ${CLAUDE_ARTIFACTS:-0} == 1 ]]; then
    session_unset+=(-u CLAUDE_CODE_DISABLE_ARTIFACT)
  else
    session_env+=(CLAUDE_CODE_DISABLE_ARTIFACT=1)
  fi
  local REPLY
  local -a reply
  _claude_drive_env /Volumes
  session_env+=("${reply[@]}")
  # Claude Code's per-user scratch is a working directory of the session, so a
  # `cd` into the session's scratch persists instead of being reset after the
  # command. Workgroup, repository and other /tmp folders stay out: the reset
  # keeps a session out of a sibling replica. /tmp is Claude Code's base when
  # CLAUDE_CODE_TMPDIR is unset.
  local scratch_base=${REPLY:-${CLAUDE_CODE_TMPDIR:-/tmp}}
  _claude_scratch_dir "$scratch_base"
  local -a scratch=()
  [[ -z $REPLY ]] || scratch=(--add-dir "$REPLY")
  # Setting claude.remote_control, which env.sh carries on every machine, the
  # default included: on only when it reads true. A shell that never loaded it
  # cannot tell a machine whose policy disallows remote control from one that
  # allows it, so it starts without.
  local -a remote=()
  case ${DOTFILES_CLAUDE_REMOTE_CONTROL-} in
    true) remote=(--remote-control "$name") ;;
    false) ;;
    '') print -u2 -- "$launcher: starting without remote control: this shell has no setting claude.remote_control. ~/.config/dotfiles/generated/env.sh carries it once \`dotfiles apply\` has run, and a new shell loads it" ;;
    *) print -u2 -- "$launcher: starting without remote control: setting claude.remote_control reads '$DOTFILES_CLAUDE_REMOTE_CONTROL', which is neither true nor false" ;;
  esac
  # ScheduleWakeup only paces a /loop given no interval, and its description is
  # about 1.6K tokens on every request. A launch that will run one opts in.
  local -a denied=(--disallowedTools ScheduleWakeup)
  [[ ${CLAUDE_WAKEUPS:-0} != 1 ]] || denied=()
  # In a gitstead run, Claude Code's --worktree is a replica claimed from
  # gitstead: counted against the workspace's max_agents, and released when the
  # run ends. The managed settings refuse a subagent's isolation.
  local -a worktrees=()
  if [[ -n ${GITSTEAD_RUN-} ]]; then
    worktrees=(--settings '{"hooks":{"WorktreeCreate":[{"hooks":[{"type":"command","command":"gitstead ws claim --hook claude-worktree-create"}]}],"WorktreeRemove":[{"hooks":[{"type":"command","command":"gitstead ws release --hook claude-worktree-remove"}]}]}}')
  fi

  echo "Session: ${name}"
  # --disallowedTools and --add-dir each take a list, so a flag follows each.
  env "${session_unset[@]}" "${session_env[@]}" claude --model "$model" --effort xhigh --autocompact 335000 \
    --dangerously-skip-permissions --permission-mode bypassPermissions \
    "${denied[@]}" "${scratch[@]}" --name "$name" "${remote[@]}" "${worktrees[@]}" "$@"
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
