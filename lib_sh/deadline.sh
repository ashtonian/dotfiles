# shellcheck shell=bash
# Deadlines for unattended runs (sync.sh, bin/dotfiles-update.sh).
#
# launchd starts no second instance of a job while one is running, so a run
# that never returned would stop every later run of its job, and hold the sync
# lock against the other, without a line in the log. Each run, and each step
# known to hang, therefore runs under a deadline. Sourced by both scripts; bash
# 3.2 compatible.

# has_terminal: this process is in the foreground of its controlling terminal,
# where sudo can ask for a password (it reads one only from /dev/tty) and the
# person at it can stop a run with Ctrl-C. A run started with `&` from a shell is
# not: the terminal stops it the moment it reads.
has_terminal() {
    local groups group foreground
    (: </dev/tty) 2>/dev/null || return 1
    # $$ is the script's pid even in a subshell; sh's parent is this process.
    groups=$(sh -c 'ps -o pgid= -o tpgid= -p "$PPID"' 2>/dev/null) || return 1
    read -r group foreground <<<"$groups"
    [[ -n "$group" && "$group" == "$foreground" ]]
}

# run_with_deadline SECONDS COMMAND...: supervise_with_deadline in a subshell,
# for a step of a run.
run_with_deadline() (
    supervise_with_deadline "$@"
)

# supervise_with_deadline SECONDS COMMAND...: run COMMAND in its own process
# group and, if it is still running after SECONDS, stop the group, with every
# group started under it, and return 124. A TERM, HUP or INT to this shell stops
# them the same way and ends the shell (143 or 130). A script's main shell calls
# it directly as its last step: launchd stops a job by signalling that process
# alone, and the run's group is not one launchd stops.
#
# In the foreground of a terminal, COMMAND runs there instead, without a
# deadline: in a group of its own it would be in the background, where the
# terminal stops it the moment it reads, so sudo could never ask for a password.
supervise_with_deadline() {
    local deadline=$((SECONDS + $1)) pid status=0
    shift
    if has_terminal; then
        "$@"
        return
    fi
    # Job control gives the command its own group; the job notices it prints
    # go to this shell's stderr, /dev/null until the command is done.
    exec 3>&2 2>/dev/null
    set -m
    "$@" </dev/null 2>&3 3>&- &
    pid=$!
    set +m
    trap 'stop_group "$pid"; exit 130' INT
    trap 'stop_group "$pid"; exit 143' TERM HUP
    while kill -0 "$pid" 2>/dev/null; do
        if ((SECONDS >= deadline)); then
            stop_group "$pid"
            status=124
            break
        fi
        # wait, unlike a plain sleep, returns as soon as a trapped signal arrives.
        sleep 1 &
        wait $! || true
    done
    if [[ $status -eq 0 ]]; then
        wait "$pid" || status=$?
    fi
    trap - INT TERM HUP
    exec 2>&3 3>&-
    return "$status"
}

# stop_group PGID: stop the process group PGID leads, a deadline's command:
# TERM, then KILL whatever is still there 10 seconds later, in that group and in
# every group started under it. A deadline nested in the command passes the
# TERM on to its own group, but its supervisor is in PGID and dies in the KILL
# before it could KILL that group itself.
stop_group() {
    local pgid=$1 waited=0 groups group own
    # The group may be gone already, and the job's own status is not ours.
    kill -TERM -- "-$pgid" 2>/dev/null || true
    while kill -0 -- "-$pgid" 2>/dev/null && ((waited < 10)); do
        sleep 1
        waited=$((waited + 1))
    done
    groups=$(process_groups_under "$pgid") || groups=""
    own=$(sh -c 'ps -o pgid= -p "$PPID"' 2>/dev/null) || own=""
    own=${own// /}
    for group in "$pgid" $groups; do
        # Never this shell's own group, nor -1, which kill reads as every process.
        [[ "$group" -gt 1 && "$group" != "$own" ]] || continue
        kill -KILL -- "-$group" 2>/dev/null || true
    done
    wait "$pgid" 2>/dev/null || true
}

# process_groups_under PGID: the process groups of the members of PGID and of
# every process descended from one, one per line.
process_groups_under() {
    ps -A -o pid= -o ppid= -o pgid= | awk -v root="$1" '
        { pid[NR] = $1; parent[NR] = $2; group[NR] = $3; if ($3 == root) member[$1] = 1 }
        END {
            do {
                added = 0
                for (i = 1; i <= NR; i++) {
                    if (!(pid[i] in member) && (parent[i] in member)) {
                        member[pid[i]] = 1
                        added = 1
                    }
                }
            } while (added)
            for (i = 1; i <= NR; i++) {
                if ((pid[i] in member) && !(group[i] in seen)) {
                    seen[group[i]] = 1
                    print group[i]
                }
            }
        }'
}

# is_deadline VALUE: VALUE is a whole number of seconds, at least 1, as a
# deadline needs.
is_deadline() {
    [[ "$1" =~ ^[1-9][0-9]*$ ]]
}
