#!/usr/bin/env bash
# M10.1.2 - create a detached worktree at an exact recorded commit.
#
# Usage: ./scripts/git-worktree-at-commit.sh <repo> <commit-ish> <destination>
#
# Prints the full commit SHA. Fails when the commit is unavailable. The source
# checkout and its working tree are never modified; the caller owns removal
# (git -C <repo> worktree remove --force <destination>).

set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $# -eq 3 ]] || fail "usage: $0 <repo> <commit-ish> <destination>"
REPO="$1"
COMMIT="$2"
DEST="$3"

[[ -d "$REPO" ]] || fail "repository not found: $REPO"
[[ ! -e "$DEST" ]] || fail "destination already exists: $DEST"

FULL="$(git -C "$REPO" rev-parse --verify --quiet "${COMMIT}^{commit}")" \
    || fail "recorded commit is unavailable in $REPO: $COMMIT"

git -C "$REPO" worktree add --detach --force "$DEST" "$FULL" >/dev/null 2>&1 \
    || fail "could not create a worktree at $FULL"

printf '%s\n' "$FULL"
