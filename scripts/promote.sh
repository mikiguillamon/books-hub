#!/bin/sh
# No persistent checkout credentials or server secrets in this job. Only move a deployment
# branch forward after 'verify' succeeded on the current main revision.
set -eu
test "$GITHUB_EVENT_NAME" = push
test "$GITHUB_REF" = refs/heads/main
case "$1" in
    production|staging) branch="deploy/$1" ;;
    *) exit 2 ;;
esac
repo="repos/$GITHUB_REPOSITORY"
test "$(gh api "$repo/commits/main" --jq .sha)" = "$GITHUB_SHA"
current=$(gh api "$repo/git/matching-refs/heads/$branch" --jq ".[] | select(.ref == \"refs/heads/$branch\") | .object.sha")
if [ "$current" = "$GITHUB_SHA" ]; then
    echo "Revision already selected"
elif [ -z "$current" ]; then
    gh api -X POST "$repo/git/refs" -f ref="refs/heads/$branch" -f sha="$GITHUB_SHA" --silent
else
    gh api -X PATCH "$repo/git/refs/heads/$branch" -f sha="$GITHUB_SHA" -F force=false --silent
fi
test "$(gh api "$repo/git/ref/heads/$branch" --jq .object.sha)" = "$GITHUB_SHA"
