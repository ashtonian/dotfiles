# shellcheck shell=bash
# The keys whose commits this machine installs. Sync merges an incoming commit
# into the dotfiles checkout or an overlay, and so builds and runs its code,
# only when the keys ~/.config/dotfiles/trusted-signers lists vouch for every
# commit it would bring. The file holds one key per line, blank lines and
# # comments skipped: the key's fingerprint, then optionally the word `merges`.
# A fingerprint is an OpenPGP key's 40 hex digits (64 for a version 5 or 6
# key), the signing key's or its primary key's, with or without spaces, or an
# SSH key's `SHA256:...`. A shorter key ID is not one: it names a key without
# identifying it.
#
# A key listed alone vouches for a commit it signed and for every commit
# behind that one. A key listed with `merges` vouches only for a merge that
# adds nothing of its own: a merge of two commits whose tree is what
# `git merge-tree` makes of them, each of them vouched for in turn. That is
# the level for the key a Git host signs with when a pull request is merged
# there: the host joins what this machine's publishers signed, and whoever
# controls the account there still publishes nothing of their own.
#
# The file is this machine's own: it is not tracked, and it has to be a
# regular file, since a link into a checkout would let an incoming commit
# choose who is trusted.

# trusted_signers FILE: print the keys FILE lists, one per line: the level
# (`all`, or `merges`), a space, and the fingerprint without spaces, a hex one
# in upper case. Status 1 when FILE is not a regular file. Status 2 when a
# line holds something other than a fingerprint, and then it prints which line
# instead, as the rest of a sentence about FILE: a list read past a slip would
# trust fewer keys than its owner wrote, without saying so.
trusted_signers() {
    local file="$1" line level number=0 keys=''
    [[ -f "$file" && ! -L "$file" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        number=$((number + 1))
        line=${line%%#*}
        level=all
        if [[ "$line" =~ ^(.*[^[:space:]])[[:space:]]+merges[[:space:]]*$ ]]; then
            level=merges
            line=${BASH_REMATCH[1]}
        fi
        line=${line//[[:space:]]/}
        [[ -n "$line" ]] || continue
        if [[ "$line" =~ ^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})$ ]]; then
            line=$(printf '%s' "$line" | tr 'a-f' 'A-F')
        elif [[ ! "$line" =~ ^SHA256:[A-Za-z0-9+/]{43}$ ]]; then
            echo "line $number holds '$line', which is not a key's fingerprint: 40 hex digits, or an SSH key's SHA256:... (gpg --fingerprint, ssh-keygen -lf)"
            return 2
        fi
        keys+="$level $line"$'\n'
    done < "$file"
    printf '%s' "$keys"
}

# signer_level DIR COMMIT TRUSTED FILE: print how far TRUSTED, the keys FILE
# lists as trusted_signers prints them, trusts the key that signed COMMIT:
# `all` or `merges`. Otherwise it prints why the signature does not count, as
# the rest of a sentence about the commit, and returns 1. Git checks the
# signature with the repository's configuration, so an OpenPGP signature needs
# the signer's public key in the keyring and an SSH one needs
# gpg.ssh.allowedSignersFile.
signer_level() {
    local dir="$1" commit="$2" trusted="$3" file="$4" signature status fingerprint primary key signer level listed headers
    # %G? is Git's verdict: G good, U good from a key of unknown validity, N
    # none, E cannot be checked, B bad, X and Y expired, R revoked. Then the
    # signing key's fingerprint, its primary key's, and the key the signature
    # names.
    if ! signature=$(git -C "$dir" log -1 --format='%G?|%GF|%GP|%GK' "$commit"); then
        echo "cannot be read"
        return 1
    fi
    IFS='|' read -r status fingerprint primary key <<< "$signature"
    signer=${primary:-${fingerprint:-${key:-an unknown key}}}
    case $status in
        G|U) ;;
        N)  # Git reports N for a signature it has no way to check as well as
            # for none. The commit's headers end at its first blank line.
            headers=$(git -C "$dir" cat-file commit "$commit") || headers=''
            headers=$'\n'${headers%%$'\n\n'*}
            if [[ "$headers" == *$'\n'gpgsig* ]]; then
                echo "has a signature Git could not check: an SSH signature needs gpg.ssh.allowedSignersFile in Git's configuration"
            else
                echo "is not signed"
            fi
            return 1 ;;
        E)  echo "is signed with $signer, and this machine cannot check that signature: the key is not in its keyring (gpg --import)"
            return 1 ;;
        B)  echo "has a bad signature"
            return 1 ;;
        X)  echo "has a signature that has expired"
            return 1 ;;
        Y)  echo "is signed with $signer, a key that has expired"
            return 1 ;;
        R)  echo "is signed with $signer, a key that is revoked"
            return 1 ;;
        *)  echo "has a signature Git reports as '$status'"
            return 1 ;;
    esac
    for level in all merges; do
        for listed in "$primary" "$fingerprint"; do
            [[ -n "$listed" ]] || continue
            if [[ "$listed" =~ ^[0-9a-fA-F]+$ ]]; then
                listed=$(printf '%s' "$listed" | tr 'a-f' 'A-F')
            fi
            if grep -qxF -- "$level $listed" <<< "$trusted"; then
                echo "$level"
                return 0
            fi
        done
    done
    echo "is signed with $signer, a key $file does not list"
    return 1
}

# commit_trusted DIR REV FILE: the keys FILE lists vouch for every commit that
# merging REV would bring into the checkout at DIR. Otherwise it prints why
# not, as the rest of a sentence about REV, and returns 1. What the checkout
# already has is not checked again. The walk goes past a commit only through
# a merge a `merges` key signed, so it reads those merges and the two commits
# each one joins, however long the history behind them.
commit_trusted() {
    local dir="$1" rev="$2" file="$3" trusted commit level why='' tree merged status=0
    local pending=() seen=' ' parents=()
    trusted=$(trusted_signers "$file") || status=$?
    if [[ $status -eq 2 ]]; then
        echo "cannot be trusted: $file $trusted"
        return 1
    fi
    if [[ $status -ne 0 ]]; then
        if [[ -L "$file" ]]; then
            echo "cannot be trusted: $file is a link, and the list of trusted keys has to be a file of this machine's own"
        else
            echo "cannot be trusted: this machine has no $file, the list of the keys whose commits it installs"
        fi
        return 1
    fi
    if [[ -z "$trusted" ]]; then
        echo "cannot be trusted: $file lists no key"
        return 1
    fi
    if ! rev=$(git -C "$dir" rev-parse --quiet --verify "$rev^{commit}"); then
        echo "cannot be read"
        return 1
    fi
    pending=("$rev")
    while [[ ${#pending[@]} -gt 0 ]]; do
        commit=${pending[0]}
        pending=("${pending[@]:1}")
        [[ "$seen" != *" $commit "* ]] || continue
        seen+="$commit "
        status=0
        git -C "$dir" merge-base --is-ancestor "$commit" HEAD 2>/dev/null || status=$?
        [[ $status -ne 0 ]] || continue
        if [[ $status -ne 1 ]]; then
            why="cannot be compared with what the checkout has"
            break
        fi
        if ! level=$(signer_level "$dir" "$commit" "$trusted" "$file"); then
            why=$level
            break
        fi
        [[ "$level" == merges ]] || continue
        read -r -a parents <<< "$(git -C "$dir" rev-list --parents -1 "$commit")"
        if [[ ${#parents[@]} -ne 3 ]]; then
            why="is signed with a key $file trusts for merges only, and is not a merge of two commits"
            break
        fi
        tree=$(git -C "$dir" rev-parse --quiet --verify "$commit^{tree}") || tree=''
        merged=$(git -C "$dir" merge-tree --write-tree --no-messages "${parents[1]}" "${parents[2]}" 2>/dev/null) || merged=''
        if [[ -z "$tree" || "$merged" != "$tree" ]]; then
            why="is a merge signed with a key $file trusts for merges only, and is not the plain merge of the two commits it joins"
            break
        fi
        pending+=("${parents[1]}" "${parents[2]}")
    done
    [[ -n "$why" ]] || return 0
    if [[ "$commit" == "$rev" ]]; then
        echo "$why"
    else
        echo "brings ${commit:0:12}, which $why"
    fi
    return 1
}
