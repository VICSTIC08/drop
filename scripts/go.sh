#!/bin/sh
# One command for a whole stage: run every test, build and smoke-test the
# containers, then ship the work to GitHub (pull request, CI, merge).
# Usage: sh scripts/go.sh <branch-name> "<commit message>"
set -e
if [ -f ci.yml ]; then
    mv ci.yml .github/workflows/ci.yml
    echo "moved the new CI file into place"
fi
sh scripts/check.sh
sh scripts/stack.sh
sh scripts/ship.sh "$1" "$2"
