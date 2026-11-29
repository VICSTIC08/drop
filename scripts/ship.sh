#!/bin/sh
# Save the current uncommitted work to GitHub in one go:
# branch -> commit -> push -> pull request -> wait for CI -> merge -> back on main.
# It stops without merging if anything fails, including a failed CI check.
#
# Usage: sh scripts/ship.sh <branch-name> "<commit message>"
set -e

branch="$1"
message="$2"
if [ -z "$branch" ] || [ -z "$message" ]; then
    echo 'usage: sh scripts/ship.sh <branch-name> "<commit message>"'
    exit 1
fi
if [ "$(git branch --show-current)" != "main" ]; then
    echo "stop: you are on branch '$(git branch --show-current)', not main. Run: git switch main"
    exit 1
fi
if [ -z "$(git status --porcelain)" ]; then
    echo "stop: there is nothing to commit."
    exit 1
fi

git switch -c "$branch"
git add .
git commit -m "$message"
git push -u origin "$branch"
gh pr create --fill

echo "waiting for the CI check to start..."
tries=0
until gh pr checks >/dev/null 2>&1 || [ "$(gh pr checks 2>&1 | grep -c 'no checks reported')" = "0" ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt 12 ]; then
        echo "stop: no CI check appeared after 2 minutes. Nothing was merged."
        exit 1
    fi
    sleep 10
done

gh pr checks --watch
gh pr merge --squash --delete-branch
echo "done: merged, and you are back on main."
