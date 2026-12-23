# gitstead agent routing (feature tool.gitstead). `dotfiles apply` copies this
# fragment into ~/.config/dotfiles/generated/zshrc.zsh. The agent launchers
# (claudemore and claudemax in agents.claude, gptmore and gptmax in
# agents.codex) call these, so an agent started in a gitstead workspace works
# in a replica of its own, under its lease, never in a folder another agent is
# working in.

# _gitstead_route_here: an agent started in this folder should go through
# `gitstead ws run`. True when this shell isn't a run's agent command
# (GITSTEAD_RUN; the shell a run leaves behind is not), setting
# gitstead.route_agents is on, and the folder is a workspace's own or one of
# its replicas: `ws where` fails anywhere else, in a shared folder, and before
# gitstead 0.8.
_gitstead_route_here() {
  [[ -z ${GITSTEAD_RUN-} && ${DOTFILES_GITSTEAD_ROUTE_AGENTS:-true} != false ]] || return 1
  (( $+commands[gitstead] )) || return 1
  gitstead ws where >/dev/null 2>&1
}

# _gitstead_run LAUNCHER ARGS...: run LAUNCHER ARGS as an agent of the
# workspace this folder is in -- in the replica the folder is in, else one
# `ws run` claims: a free one, or a new one up to max_agents -- and come back
# to this shell when it exits. A Claude session resumed by its ID goes back to
# the replica it was started in, which holds its branch and unfinished work;
# `ws run` refuses while another session runs there.
_gitstead_run() {
  local REPLY
  local -a replica=()
  if [[ $1 == claude* ]] && _claude_resumed_id "${@:2}" && _claude_session_dir "$REPLY"; then
    # "WORKSPACE AGENT" in a replica, "WORKSPACE" in a workspace's own folder.
    replica=(${=$(gitstead ws where "$REPLY" 2>/dev/null)})
    (( $#replica == 2 )) || replica=()
  fi
  gitstead ws run "${replica[@]}" --no-shell --command "${(j: :)${(q-)@}}"
}
