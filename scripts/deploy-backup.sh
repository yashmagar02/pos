#!/usr/bin/env bash
# M10.1.4 - pre-deploy backup: canonical encrypted set + verification.
#
# Replaces the legacy plaintext `pg_dump > backups/*.sql` path. The database
# state is classified explicitly; only a running database gets a new backup,
# and only a positively-identified fresh install may continue without one.
# Any state we cannot establish aborts the deployment.
#
# Usage: ./scripts/deploy-backup.sh [--result-file PATH]
#   --result-file  write JSON {archive,sha256,...} of the exact set created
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
RESULT_FILE=""

fail() { echo "ERROR: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --result-file) RESULT_FILE="${2:-}"; shift 2 ;;
        --help|-h) sed -n '2,18p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) fail "unknown argument: $1" ;;
    esac
done

[[ -x "$CREATE" ]] || fail "missing backup-create.sh: $CREATE"
[[ -x "$VERIFY" ]] || fail "missing backup-verify.sh: $VERIFY"
[[ -f "$PERMISSIONS_LIB" ]] || fail "missing permission policy: $PERMISSIONS_LIB"
# shellcheck source=scripts/backup-permissions.sh
source "$PERMISSIONS_LIB"

PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || fail "python3/python is required"

# ---------------------------------------------------------------------------
# Database state. Every branch must end in RUNNING, EXISTING_STOPPED,
# EXISTING_VOLUME, ABSENT or UNKNOWN. A failed/ambiguous Docker query is
# UNKNOWN, never "empty": pipeline exit statuses are checked explicitly.
# ---------------------------------------------------------------------------
detect_db_state() {
    local out rc project

    # Compose config must load; otherwise we cannot even name the services.
    if ! docker compose $COMPOSE_OPTS config --quiet >/dev/null 2>&1; then
        echo UNKNOWN; return
    fi

    out="$(docker compose $COMPOSE_OPTS ps -q db 2>/dev/null)"; rc=$?
    [[ $rc -eq 0 ]] || { echo UNKNOWN; return; }
    if [[ -n "$(printf '%s' "$out" | tr -d '[:space:]')" ]]; then
        echo RUNNING; return
    fi

    out="$(docker compose $COMPOSE_OPTS ps -a -q db 2>/dev/null)"; rc=$?
    [[ $rc -eq 0 ]] || { echo UNKNOWN; return; }
    if [[ -n "$(printf '%s' "$out" | tr -d '[:space:]')" ]]; then
        echo EXISTING_STOPPED; return
    fi

    # Use the resolved Compose project, not an assumed volume name.
    out="$(docker compose $COMPOSE_OPTS config --format json 2>/dev/null)"; rc=$?
    [[ $rc -eq 0 ]] || { echo UNKNOWN; return; }
    project="$(printf '%s' "$out" | "$PYTHON_BIN" -c 'import json,sys; print(json.load(sys.stdin).get("name",""))' 2>/dev/null)"
    [[ -n "$project" ]] || { echo UNKNOWN; return; }

    out="$(docker volume ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null)"; rc=$?
    [[ $rc -eq 0 ]] || { echo UNKNOWN; return; }
    if [[ -n "$(printf '%s' "$out" | tr -d '[:space:]')" ]]; then
        echo EXISTING_VOLUME; return
    fi

    echo ABSENT
}

mkdir -p "$BACKUP_ROOT/daily"
backup_apply_dir_policy "$BACKUP_ROOT" "$BACKUP_ROOT/daily" \
    || fail "could not enforce backup directory permissions"

STATE="$(detect_db_state)"
echo "Database state: $STATE"

case "$STATE" in
    RUNNING)
        if [[ -z "$RESULT_FILE" ]]; then
            RESULT_FILE="$(mktemp "${TMPDIR:-/tmp}/pos-deploy-backup-XXXXXX")"
            trap 'rm -f "$RESULT_FILE"' EXIT
        fi

        echo "Creating encrypted pre-deploy backup under $BACKUP_ROOT"
        "$CREATE" --result-file "$RESULT_FILE" || fail "backup creation failed; aborting deploy"

        ARCHIVE="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["archive"])' "$RESULT_FILE")" \
            || fail "backup result file is unreadable; aborting deploy"
        [[ -n "$ARCHIVE" ]] || fail "backup did not report an archive; aborting deploy"

        "$VERIFY" --root "$BACKUP_ROOT" "$ARCHIVE" \
            || fail "verification of $ARCHIVE failed; aborting deploy"
        echo "Pre-deploy backup verified: $ARCHIVE"
        ;;
    EXISTING_STOPPED|EXISTING_VOLUME)
        fail "existing database detected ($STATE) but it is not running; refusing to deploy without a fresh verified backup"
        ;;
    ABSENT)
        echo "Virgin database: no database container or volume; continuing without a pre-deploy backup."
        ;;
    *)
        fail "could not establish the database state (Docker/Compose error or unexpected output); refusing to deploy"
        ;;
esac
