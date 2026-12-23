# GPT launchers (feature agents.codex). They attach to the Codex app-server the
# com.ashtonian.codex-remote-control LaunchAgent runs (bin/codex-app-server). A
# --remote session runs in the app-server's directory (~) unless -C names one.

# _gpt_session LAUNCHER MODEL EFFORT ARGS...: a session that skips approvals
# and the sandbox, so ChatGPT connector content (mail, Drive, GitHub) stays out
# unless this launch sets CODEX_CONNECTORS=1. --disable reaches the server as a
# thread setting. In a gitstead workspace it starts through `gitstead ws run`
# as LAUNCHER ARGS instead (tool.gitstead), which gives it a replica.
_gpt_session() {
  local launcher=$1 model=$2 effort=$3
  shift 3
  if (( $+functions[_gitstead_route_here] )) && _gitstead_route_here; then
    _gitstead_run "$launcher" "$@"
    return
  fi
  local endpoint
  endpoint=$("${DOTFILES:-$HOME/.dotfiles}/bin/codex-app-server" --print-endpoint) || return
  local -a connectors=()
  [[ ${CODEX_CONNECTORS:-0} == 1 ]] || connectors=(--disable apps)
  codex --remote "$endpoint" -C "$PWD" --model "$model" -c model_reasoning_effort="$effort" \
    "${connectors[@]}" --yolo "$@"
}

gptmore() {
  _gpt_session gptmore gpt-6.2-sol xhigh "$@"
}

gptmax() {
  _gpt_session gptmax gpt-6.3-astra max "$@"
}
