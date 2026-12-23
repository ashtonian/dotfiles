#!/bin/bash
# Install the linters lint.py runs, at the versions pinned here, into a
# directory: shellcheck, actionlint and ruff, each from its project's own
# release, checked against the SHA-256 recorded below before it is unpacked.
#
# Usage: install-linters.sh DIR
#
# In a GitHub Actions job DIR also joins the PATH of the steps that follow.
# The pins are for macOS on Apple silicon, which CI's lint job runs on; on any
# other machine install the same versions another way and run lint.py.
#
# To move a pin, change its version and take the digest from the release's
# asset (gh api repos/OWNER/REPO/releases/tags/TAG --jq '.assets[] | "\(.name) \(.digest)"').
#
# Environment:
#   LINTERS_CONNECT_TIMEOUT   seconds to wait for a connection (default 15)
#   LINTERS_DOWNLOAD_TIMEOUT  seconds one download may take (default 300)
#
# Exit status: 0 installed, 64 usage, 65 a download did not match its digest,
# 69 no pin for this platform or a download failed.
set -euo pipefail

readonly SHELLCHECK_VERSION=0.12.0
readonly SHELLCHECK_SHA256=c014f7e5f766d68c9ce6f2cd322f8c2b7e531dc7ad7f008b30ec76b6d606a307
readonly ACTIONLINT_VERSION=1.7.12
readonly ACTIONLINT_SHA256=aba9ced2dee8d27fecca3dc7feb1a7f9a52caefa1eb46f3271ea66b6e0e6953f
readonly RUFF_VERSION=0.17.8
readonly RUFF_SHA256=4a03725c823daa642e533db3a50b8d76b11149626ec39b0bcc1ad4b356704f5b

die() {
    local status=$1
    shift
    echo "install-linters: $*" >&2
    exit "$status"
}

whole_seconds() {
    local name=$1 value=$2
    case "$value" in
        '' | *[!0-9]* | 0*) die 64 "$name must be a whole number of seconds, at least 1, not '$value'" ;;
    esac
}

# fetch NAME URL SHA256 MEMBER: download URL, check it, and leave the archive's
# MEMBER in $dest as NAME.
fetch() {
    local name=$1 url=$2 want=$3 member=$4
    local archive=$work/$name.tar.gz
    curl --fail --silent --show-error --location \
        --connect-timeout "$connect_timeout" --max-time "$download_timeout" \
        --retry 3 --output "$archive" "$url" ||
        die 69 "downloading $url failed"
    local got
    got=$(shasum -a 256 "$archive")
    got=${got%% *}
    [[ $got == "$want" ]] || die 65 "checksum mismatch for $url (got $got)"
    mkdir "$work/$name"
    tar -xzf "$archive" -C "$work/$name" "$member"
    install -m 0755 "$work/$name/$member" "$dest/$name"
}

[[ $# -eq 1 && -n $1 ]] || die 64 "usage: install-linters.sh DIR"
dest=$1

connect_timeout=${LINTERS_CONNECT_TIMEOUT:-15}
download_timeout=${LINTERS_DOWNLOAD_TIMEOUT:-300}
whole_seconds LINTERS_CONNECT_TIMEOUT "$connect_timeout"
whole_seconds LINTERS_DOWNLOAD_TIMEOUT "$download_timeout"

platform="$(uname -s) $(uname -m)"
[[ $platform == "Darwin arm64" ]] ||
    die 69 "no linter is pinned for $platform; install shellcheck $SHELLCHECK_VERSION, actionlint $ACTIONLINT_VERSION and ruff $RUFF_VERSION another way"

mkdir -p "$dest"
work=$(mktemp -d "${TMPDIR:-/tmp}/install-linters.XXXXXX")
trap 'rm -rf "$work"' EXIT

fetch shellcheck \
    "https://github.com/koalaman/shellcheck/releases/download/v$SHELLCHECK_VERSION/shellcheck-v$SHELLCHECK_VERSION.darwin.aarch64.tar.gz" \
    "$SHELLCHECK_SHA256" "shellcheck-v$SHELLCHECK_VERSION/shellcheck"
fetch actionlint \
    "https://github.com/rhysd/actionlint/releases/download/v$ACTIONLINT_VERSION/actionlint_${ACTIONLINT_VERSION}_darwin_arm64.tar.gz" \
    "$ACTIONLINT_SHA256" actionlint
fetch ruff \
    "https://github.com/astral-sh/ruff/releases/download/$RUFF_VERSION/ruff-aarch64-apple-darwin.tar.gz" \
    "$RUFF_SHA256" ruff-aarch64-apple-darwin/ruff

if [[ -n ${GITHUB_PATH:-} ]]; then
    echo "$dest" >>"$GITHUB_PATH"
fi
echo "install-linters: shellcheck $SHELLCHECK_VERSION, actionlint $ACTIONLINT_VERSION and ruff $RUFF_VERSION are in $dest"
