#!/usr/bin/env bash
# Claude Code status line mirroring the p10k prompt: os_icon + dir + vcs (left
# elements), with the model where p10k's transient right side would be, then how
# full the context window, the 5-hour limit and the weekly limit are.
input=$(cat)
# One field per line: a limit Claude Code doesn't report (API billing, the
# first request still out) is an empty one.
{
  IFS= read -r cwd
  IFS= read -r model
  IFS= read -r context
  IFS= read -r five_hour
  IFS= read -r five_hour_reset
  IFS= read -r week
} < <(printf '%s' "$input" | jq -r '
  def percent: if . == null then "" else round end;
  (.workspace.current_dir // .cwd // ""),
  (.model.display_name // ""),
  (.context_window.used_percentage | percent),
  (.rate_limits.five_hour.used_percentage | percent),
  (.rate_limits.five_hour.resets_at // "" | if type == "number" then floor else "" end),
  (.rate_limits.seven_day.used_percentage | percent)')
[ -n "$cwd" ] || cwd=$PWD
dir=${cwd/#$HOME/\~}
# p10k shortens long paths; keep the last two components beyond that.
IFS=/ read -ra parts <<< "$dir"
n=${#parts[@]}
if [ "$n" -gt 3 ]; then dir="…/${parts[n-2]}/${parts[n-1]}"; fi
vcs=""
ref=$(git -C "$cwd" branch --show-current 2>/dev/null)
if [ -n "$ref" ]; then
  if git -C "$cwd" status --porcelain 2>/dev/null | head -1 | grep -q .; then
    vcs=$(printf ' \033[38;5;178m %s ±\033[0m' "$ref")   # dirty: p10k yellow
  else
    vcs=$(printf ' \033[38;5;76m %s\033[0m' "$ref")      # clean: p10k green
  fi
fi

# meter LABEL PERCENT [NOTE]: a five-cell bar, green, then yellow from 60%, then
# red from 85%. Prints nothing without a percentage.
meter() {
  local label=$1 percent=$2 note=${3:-} color=76 filled bar="" cell
  [ -n "$percent" ] || return 0
  if [ "$percent" -ge 85 ]; then color=203; elif [ "$percent" -ge 60 ]; then color=178; fi
  filled=$(( (percent + 10) / 20 ))
  for cell in 1 2 3 4 5; do
    if [ "$cell" -le "$filled" ]; then bar+="━"; else bar+="╌"; fi
  done
  printf '  \033[2m%s\033[0m \033[38;5;%sm%s %s%%\033[0m\033[2m%s\033[0m' "$label" "$color" "$bar" "$percent" "$note"
}

reset=""
if [ -n "$five_hour_reset" ]; then
  # BSD date, then GNU date.
  reset=$(date -r "$five_hour_reset" +%H:%M 2>/dev/null || date -d "@$five_hour_reset" +%H:%M 2>/dev/null)
  reset=${reset:+ until $reset}
fi
printf ' \033[38;5;39m%s\033[0m%s \033[2m%s\033[0m' "$dir" "$vcs" "$model"
meter context "$context"
meter 5h "$five_hour" "$reset"
meter week "$week"
