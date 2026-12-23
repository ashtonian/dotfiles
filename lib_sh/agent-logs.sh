# shellcheck shell=bash
# The stdout and stderr logs of the LaunchAgents `dotfiles apply` installed.
# launchd appends to them for as long as a job is loaded, and nothing else
# trims them, so sync.sh caps each on every run.

# agent_logs STATE: print each installed LaunchAgent's StandardOutPath and
# StandardErrorPath, read from the plists that STATE, the engine's
# applied.json, names: the ones launchd reads. Before the first apply there
# are none.
agent_logs() {
    local state="$1" plists installed key value
    [[ -f "$state" ]] || return 0
    plists=$(jq -r '(.agents // {})[].path' "$state") || return 1
    while IFS= read -r installed; do
        [[ -f "$installed" ]] || continue
        for key in StandardOutPath StandardErrorPath; do
            if value=$(plutil -extract "$key" raw -o - "$installed" 2>/dev/null); then
                printf '%s\n' "$value"
            fi
        done
    done <<< "$plists" | sort -u
}

# cap_log FILE MAX_BYTES: cut FILE, once it is larger than MAX_BYTES, to its
# newest half from a line boundary, and print what was done. launchd keeps the
# file open for appending, so it is rewritten in place; moved aside, the job
# would go on writing to the moved file. Status 1 when it could not be cut.
cap_log() {
    local file="$1" max="$2" size tmp status=0
    [[ -f "$file" && ! -L "$file" ]] || return 0
    size=$(wc -c < "$file" | tr -d ' ') || return 1
    (( size > max )) || return 0
    tmp=$(mktemp "$file.XXXXXX") || return 1
    if tail -c $(( max / 2 )) "$file" | tail -n +2 > "$tmp" && cat "$tmp" > "$file"; then
        printf 'capped %s (%d KiB to %d KiB)\n' "$file" $(( size / 1024 )) $(( $(wc -c < "$file") / 1024 ))
    else
        status=1
    fi
    rm -f -- "$tmp"
    return "$status"
}
