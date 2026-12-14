# shellcheck shell=bash
# Tool caches of a run's own (sync.sh, bin/dotfiles-update.sh).
#
# A machine can keep Go's, mise's and uv's caches on an external drive: `go env
# -w` can point GOCACHE, GOMODCACHE and GOTMPDIR there, and bin/disk-hygiene
# moves mise's and uv's and leaves a link behind. macOS lets a program that
# launchd started read such a drive only once someone has allowed it on the
# Mac's screen; until then the program waits on the prompt, or is refused. So a
# run gives the Go, mise and uv it starts caches in a directory of its own under
# TMPDIR, on the internal disk, and removes it when the run ends. They stay
# small: the engine's build and its few modules, a Go release for mise to
# install, the wheels of the uv tools that changed.
#
# A cache the environment already names is kept: dotfiles-update.sh passes its
# own to the sync it starts, and a person or a test can choose one. Homebrew
# runs a Brewfile's `go` entries with only its own variables, so their
# `go install` still uses `go env`'s caches. Sourced by both scripts; bash 3.2
# compatible.

# The directory this process made, which only the run it started removes.
RUN_CACHES_OWNED=""

# run_caches_open LOCK_DIR: export GOCACHE, GOMODCACHE, GOTMPDIR,
# MISE_CACHE_DIR and UV_CACHE_DIR, each unless already set, in a new directory
# under TMPDIR named by DOTFILES_RUN_CACHES. Does nothing when
# DOTFILES_RUN_CACHES is set: the run that started this one made it.
#
# Call it holding the sync lock in LOCK_DIR. It first removes the directories
# earlier runs under that lock left, as a run stopped by KILL does; while the
# lock is held, none of them can be in use. One it cannot remove stays for the
# next run, and this run's own is new either way.
run_caches_open() {
    [[ -z "${DOTFILES_RUN_CACHES:-}" ]] || return 0
    local base="${TMPDIR:-/tmp}" prefix stale dir
    base=${base%/}
    prefix=$(run_caches_prefix "$1") || return
    for stale in "$base/$prefix".*; do
        [[ -d "$stale" ]] || continue
        remove_run_caches "$stale"
    done
    dir=$(mktemp -d "$base/$prefix.XXXXXX") || return
    RUN_CACHES_OWNED=$dir
    export DOTFILES_RUN_CACHES="$dir"
    export GOCACHE="${GOCACHE:-$dir/go-build}"
    export GOMODCACHE="${GOMODCACHE:-$dir/go-mod}"
    if [[ -z "${GOTMPDIR:-}" ]]; then
        # Go requires GOTMPDIR to exist.
        mkdir "$dir/go-tmp" || return
        export GOTMPDIR="$dir/go-tmp"
    fi
    export MISE_CACHE_DIR="${MISE_CACHE_DIR:-$dir/mise}"
    export UV_CACHE_DIR="${UV_CACHE_DIR:-$dir/uv}"
}

# run_caches_prefix LOCK_DIR: the name of LOCK_DIR's runs' directories under
# TMPDIR, from its device and inode, the same however its path is spelled. Each
# checkout has its own lock, so two can run at once; one never removes the
# other's.
run_caches_prefix() {
    local id
    # GNU stat (Linux) takes -c; BSD stat (macOS) takes -f.
    if stat -L -c '%d' / >/dev/null 2>&1; then
        id=$(stat -L -c '%d-%i' "$1") || return
    else
        id=$(stat -L -f '%d-%i' "$1") || return
    fi
    printf 'dotfiles-run-caches.%s\n' "$id"
}

# closing_run_caches COMMAND...: run COMMAND, the run's work, then remove the
# directory run_caches_open made in this script, also when a signal ends it.
# The run's own work does this, rather than the shell that made the directory,
# so the caches go with the work and never from under it.
closing_run_caches() (
    trap run_caches_close EXIT
    "$@"
)

# run_caches_close: remove the directory run_caches_open made, if this script
# made one. A directory it cannot remove is the next run's to remove, so this
# never fails.
run_caches_close() {
    [[ -n "$RUN_CACHES_OWNED" ]] || return 0
    remove_run_caches "$RUN_CACHES_OWNED"
}

# remove_run_caches DIR: delete DIR; Go leaves its module cache read-only.
remove_run_caches() {
    chmod -R u+w -- "$1" 2>/dev/null || true
    rm -rf -- "$1" 2>/dev/null || true
}
