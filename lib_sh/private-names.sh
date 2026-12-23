# shellcheck shell=bash
# The names the overlays keep private, and where the public checkout holds one.
# Each overlay ENGINE lists (`dotfiles overlays`) may hold denylist.txt: one
# name per line, matched as a whole word and ignoring case; blank lines and
# lines starting with # are skipped. The lists stay in the overlays, so the
# checks run only where they are cloned, never in public CI.

# private_names ENGINE: print the names, one per line. Status 2 when ENGINE
# cannot list this machine's overlays.
private_names() {
    local engine="$1" dirs dir
    dirs=$("$engine" overlays) || return 2
    while IFS= read -r dir; do
        [[ -n "$dir" && -f "$dir/denylist.txt" ]] || continue
        sed -e 's/[[:space:]]*#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$dir/denylist.txt"
    done <<< "$dirs" | sed '/^$/d' | sort -u
}

# private_names_found CHECKOUT ENGINE [TREE]: print each tracked line of
# CHECKOUT that names something private, and succeed when there is one. TREE is
# what `git grep` reads in place of the working tree: --cached for the index,
# or a commit. Status 1 when no line does, 2 when the check could not run.
private_names_found() {
    local checkout="$1" engine="$2" names status=0
    shift 2
    names=$(private_names "$engine") || return 2
    [[ -n "$names" ]] || return 1
    git -C "$checkout" grep -n -I -i -w -F -f <(printf '%s\n' "$names") "$@" -- . || status=$?
    [[ $status -le 1 ]] || status=2
    return "$status"
}

# private_names_in_commits CHECKOUT ENGINE BASE TIP: the same for every commit
# in BASE..TIP, which is what a push of TIP publishes: each commit's files, as
# `<commit>:<path>:<line>:<text>`, and its message, as
# `<commit>:message:<line>:<text>`. A name in a commit between the two is
# published with the rest, even when a later commit takes it out.
private_names_in_commits() {
    local checkout="$1" engine="$2" base="$3" tip="$4" names commits sha message hits line status result=1
    names=$(private_names "$engine") || return 2
    [[ -n "$names" ]] || return 1
    commits=$(git -C "$checkout" rev-list "$base..$tip") || return 2
    while IFS= read -r sha; do
        [[ -n "$sha" ]] || continue
        status=0
        git -C "$checkout" grep -n -I -i -w -F -f <(printf '%s\n' "$names") "$sha" -- . || status=$?
        case $status in
            0) result=0 ;;
            1) ;;
            *) return 2 ;;
        esac
        message=$(git -C "$checkout" show -s --format=%B "$sha") || return 2
        status=0
        hits=$(grep -n -i -w -F -f <(printf '%s\n' "$names") <<< "$message") || status=$?
        case $status in
            0) result=0
               while IFS= read -r line; do printf '%s:message:%s\n' "$sha" "$line"; done <<< "$hits" ;;
            1) ;;
            *) return 2 ;;
        esac
    done <<< "$commits"
    return "$result"
}
