#!/usr/bin/env bash
# M10.1.2 - pre-deploy backup: canonical encrypted set + verification.
#
# Replaces the legacy plaintext `pg_dump > backups/*.sql` path. On an existing
# database this creates one complete backup set with scripts/backup-create.sh
# and verifies that exact archive with scripts/backup-verify.sh; any failure
# aborts the deployment. A virgin installation (no db container, no existing
# encrypted set) is allowed to continue without a backup.
#
# Env:
#   BACKUP_ROOT          default <repo>/backups
#   DEPLOY_COMPOSE_OPTS  compose flags (default: prod stack on config.env)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CREATE="$SCRIPT_DIR/backup-create.sh"
VERIFY="$SCRIPT_DIR/backup-verify.sh"
PERMISSIONS_LIB="$SCRIPT_DIR/backup-permissions.sh"
BACKUP_ROOT="${BACKUP_ROOT:-$REPO_ROOT/backups}"
COMPOSE_OPTS="${DEPLOY_COMPOSE_OPTS:---env-file config.env -f docker-compose.yml -f docker-compose.prod.yml}"

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ -x "$CREATE" ]] || fail "missing backup-create.sh: $CREATE"
[[ -x "$VERIFY" ]] || fail "missing backup-verify.sh: $VERIFY"
[[ -f "$PERMISSIONS_LIB" ]] || fail "missing permission policy: $PERMISSIONS_LIB"
# shellcheck source=scripts/backup-permissions.sh
source "$PERMISSIONS_LIB"

PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || fail "python3/python is required"

db_running() {
    # shellcheck disable=SC2086
    docker compose $COMPOSE_OPTS ps -q db 2>/dev/null | head -1 | grep -q .
}

db_has_existing_data() {
    # Returns 0 if there's evidence of an existing PostgreSQL database.
    # We check for: running container, stopped container, or named data volume.
    # Backup archives alone are NOT sufficient evidence (could be from a different instance).
    # 1. Check for running container
    if db_running; then
        return 0
    fi
    # 2. Check for stopped container
    if docker compose $COMPOSE_OPTS ps -a -q db 2>/dev/null | head -1 | grep -q .; then
        return 0
    fi
    # 3. Check for named data volume
    if docker volume ls -q -f name=pos_pgdata 2>/dev/null | grep -q .; then
        return 0
    fi
    return 1
}

mkdir -p "$BACKUP_ROOT/daily"
backup_apply_dir_policy "$BACKUP_ROOT" "$BACKUP_ROOT/daily" \
    || fail "could not enforce backup directory permissions"

if db_running; then
    RESULT_FILE="$(mktemp "${TMPDIR:-/tmp}/pos-deploy-backup-XXXXXX")"
    trap 'rm -f "$RESULT_FILE"' EXIT

    echo "Creating encrypted pre-deploy backup under $BACKUP_ROOT"
    "$CREATE" --result-file "$RESULT_FILE" || fail "backup creation failed; aborting deploy"

    ARCHIVE="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["archive"])' "$RESULT_FILE")" \
        || fail "backup result file is unreadable; aborting deploy"
    [[ -n "$ARCHIVE" ]] || fail "backup did not report an archive; aborting deploy"

    "$VERIFY" --root "$BACKUP_ROOT" "$ARCHIVE" \
        || fail "verification of $ARCHIVE failed; aborting deploy"
    echo "Pre-deploy backup verified: $ARCHIVE"
elif db_has_existing_data; then
    fail "database container is not running but existing database detected (stopped container or data volume); refusing to deploy without a fresh verified backup"
else
    echo "Virgin database: no existing database volume, container, or backup set; continuing without a pre-deploy backup."
fi
