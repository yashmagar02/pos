#!/usr/bin/env bash
# M10.1.4 - pre-update backup step for update-local.sh.
#
# Creates backups/ and backups/daily (upgrades from older layouts), applies the
# shared permission policy, reports - never deletes - legacy plaintext dumps,
# then creates and verifies one canonical encrypted five-artifact set through
# scripts/deploy-backup.sh. Prints the exact archive path on success.
#
# Env: BACKUP_ROOT, BACKUP_CONFIG_FILE, BACKUP_GROUP_GID, DEPLOY_COMPOSE_OPTS.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BACKUP_ROOT="${BACKUP_ROOT:-$REPO_ROOT/backups}"
CONFIG_FILE="${BACKUP_CONFIG_FILE:-$REPO_ROOT/config.env}"
DEPLOY_BACKUP="${DEPLOY_BACKUP:-$SCRIPT_DIR/deploy-backup.sh}"
PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || { echo "ERROR: python3/python is required" >&2; exit 1; }

fail() { echo "ERROR: $*" >&2; exit 1; }

# shellcheck source=scripts/backup-permissions.sh
source "$SCRIPT_DIR/backup-permissions.sh"

mkdir -p "$BACKUP_ROOT" "$BACKUP_ROOT/daily"
backup_apply_dir_policy "$BACKUP_ROOT" "$BACKUP_ROOT/daily" \
    || fail "could not apply backup directory permissions"

LEGACY="$(find "$BACKUP_ROOT" -maxdepth 1 \( -name '*.sql' -o -name '*.sql.age' \) 2>/dev/null)"
if [[ -n "$LEGACY" ]]; then
    echo "  WARN: legacy plaintext/old backup files found under $BACKUP_ROOT:" >&2
    while IFS= read -r old; do echo "        $old" >&2; done <<< "$LEGACY"
    echo "        These are not used by the canonical backup flow; handle them manually." >&2
fi

RESULT="$(mktemp "${TMPDIR:-/tmp}/pos-update-backup-XXXXXX")"
trap 'rm -f "$RESULT"' EXIT

# Progress stays on stderr: this script's stdout is the archive path only, and
# update-local.sh captures it into BACKUP_FILE and the deploy record.
DEPLOY_COMPOSE_OPTS="${DEPLOY_COMPOSE_OPTS:-}" "$DEPLOY_BACKUP" --result-file "$RESULT" >&2 \
    || fail "pre-update backup failed; aborting before any migration"

ARCHIVE="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["archive"])' "$RESULT" 2>/dev/null || true)"
[[ -n "$ARCHIVE" ]] || fail "no pre-update backup archive was produced; aborting"
[[ "$ARCHIVE" == /* ]] || fail "pre-update backup reported a non-absolute archive path: $ARCHIVE"
[[ "$ARCHIVE" != *$'\n'* ]] || fail "pre-update backup reported an ambiguous archive path"
printf '%s\n' "$ARCHIVE"
