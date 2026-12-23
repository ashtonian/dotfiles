# What unattended runs left for the owner (feature dotfiles.sync): a sync only
# logs, so a new terminal says so. Everything here is read with builtins; a
# shell's start forks nothing for it.
() {
  local state=${XDG_STATE_HOME:-$HOME/.local/state}/dotfiles

  # The problems the last `dotfiles apply` left. apply rewrites the file every
  # run and removes it once there are none.
  local file=$state/attention
  if [[ -s $file ]]; then
    local -a problems=("${(@f)$(<$file)}")
    print -u2 -- "dotfiles: ${#problems} problem(s) need you; the first: ${problems[1]}"
    print -u2 -- "dotfiles: see all with: dotfiles doctor"
  fi

  # A sync that failed, while none has completed since. sync.sh records each
  # run's end: the time on the first line, then the errors of a failed run.
  [[ -s $state/sync-failed ]] || return 0
  local -a failed=("${(@f)$(<$state/sync-failed)}") completed=(0)
  [[ ! -s $state/sync-completed ]] || completed=("${(@f)$(<$state/sync-completed)}")
  [[ ${failed[1]} == <-> && ${completed[1]} == <-> ]] || return 0
  (( failed[1] > completed[1] )) || return 0
  zmodload -F zsh/datetime b:strftime
  local when
  strftime -s when '%Y-%m-%d %H:%M' ${failed[1]}
  print -u2 -- "dotfiles: the last sync failed ($when); its first error: ${failed[2]:-not recorded}"
  print -u2 -- "dotfiles: see the rest in: ${DOTFILES_DIR:-$HOME/.dotfiles}/logs/sync.log"
}
