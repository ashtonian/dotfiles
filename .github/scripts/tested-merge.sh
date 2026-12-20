#!/usr/bin/env bash
# Decide whether a push to master landed exactly a pull request merge that this
# workflow already tested, so the push run can skip the jobs it would repeat.
#
# Writes covered=true to $GITHUB_OUTPUT only when all of these hold:
#   - the pushed commit is a merge whose first parent is the previous tip;
#   - the latest pull request run of this workflow for its second parent came
#     from this repository and succeeded on its first attempt;
#   - the merge commit that run tested, which run-name puts in its title, has
#     the same tree and the same parents in the same order as the pushed commit;
#   - every job of that run other than this check passed.
# Anything else, an API error included, prints why and leaves the output unset,
# so the full suite runs.
#
# Environment: GITHUB_REPOSITORY, GITHUB_SHA, GITHUB_WORKFLOW_REF, GITHUB_JOB
# and GITHUB_OUTPUT from Actions; BEFORE, the push's previous tip; GH_TOKEN;
# API_TIMEOUT, seconds per GitHub API call (default 15).
set -euo pipefail

# Four calls at most: keep their sum well inside the job's timeout-minutes, so a
# hung call falls back to the full suite instead of ending the job unfinished.
api_timeout=${API_TIMEOUT:-15}
repo="repos/$GITHUB_REPOSITORY"
workflow=${GITHUB_WORKFLOW_REF%@*}
workflow=${workflow##*/}
shape='{tree: .tree.sha, parents: [.parents[].sha]}'

full_suite() {
    echo "Running the full suite: $1"
    exit 0
}

api() {
    local status=0
    timeout "$api_timeout" gh api "$@" || status=$?
    if [[ "$status" -eq 124 ]]; then
        echo "gh api $1 timed out after ${api_timeout}s" >&2
    fi
    return "$status"
}

merged=$(api "$repo/git/commits/$GITHUB_SHA" --jq "$shape") ||
    full_suite "cannot read the pushed commit $GITHUB_SHA"
head=$(jq -er --arg before "$BEFORE" '.parents | select(length == 2 and .[0] == $before) | .[1]' <<<"$merged") ||
    full_suite "$GITHUB_SHA is not a merge whose first parent is the previous tip $BEFORE"

run=$(api "$repo/actions/workflows/$workflow/runs?event=pull_request&head_sha=$head&per_page=1" \
    --jq '.workflow_runs[0] // empty') ||
    full_suite "cannot list the pull request runs for $head"
[[ -n "$run" ]] || full_suite "no pull request run tested $head"
run_url=$(jq -r '.html_url' <<<"$run")

run_repository=$(jq -r '.head_repository.full_name' <<<"$run")
[[ "$run_repository" == "$GITHUB_REPOSITORY" ]] ||
    full_suite "$run_url came from $run_repository"
run_head=$(jq -r '.head_sha' <<<"$run")
[[ "$run_head" == "$head" ]] || full_suite "$run_url ran for $run_head, not $head"
outcome=$(jq -r '.conclusion // .status' <<<"$run")
[[ "$outcome" == success ]] || full_suite "$run_url is $outcome"
attempt=$(jq -r '.run_attempt' <<<"$run")
[[ "$attempt" == 1 ]] || full_suite "$run_url was re-run (attempt $attempt)"

tested=$(jq -er '.display_title | capture("^PR merge (?<sha>[0-9a-f]{40})$").sha' <<<"$run") ||
    full_suite "$run_url does not name the merge commit it tested"
candidate=$(api "$repo/git/commits/$tested" --jq "$shape") ||
    full_suite "cannot read the tested merge $tested"
[[ "$candidate" == "$merged" ]] ||
    full_suite "the tested merge $tested differs from $GITHUB_SHA in tree or parents"

# The tested tree holds this workflow file, so that run had this run's jobs.
# The list must be complete; every job in it but this check must have passed.
run_id=$(jq -r '.id' <<<"$run")
jobs=$(api "$repo/actions/runs/$run_id/jobs?filter=latest&per_page=100") ||
    full_suite "cannot list the jobs of $run_url"
unpassed=$(jq -er --arg self "$GITHUB_JOB" '
    select(.total_count == (.jobs | length)) |
    [.jobs[] | select(.name != $self)] | select(length > 0) |
    map(select(.conclusion != "success") | "\(.name): \(.conclusion // .status)") | join(", ")' <<<"$jobs") ||
    full_suite "$run_url has an incomplete or empty job list"
[[ -z "$unpassed" ]] || full_suite "$run_url did not pass every job ($unpassed)"

echo "::notice title=Reused pull request run::$run_url passed every job on $tested, which has the tree and parents of $GITHUB_SHA"
echo 'covered=true' >>"$GITHUB_OUTPUT"
