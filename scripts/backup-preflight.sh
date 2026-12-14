#!/usr/bin/env bash
# M10.2a - refuse to start a backup that cannot fit or is not safe to write.
#
# Runs before the lock, before pg_dump and before any staging file is created.
# Read-only against the database: the only Docker call is pg_database_size().
#
# Capacity estimate (deliberately conservative, no compression ratio assumed):
#   peak = 2 x (database size + uploads bytes) + 1 MiB config allowance
# The plaintext payload tar (in staging) and the encrypted archive (in daily/)
# exist at the same time, hence the factor of 2. The live database size is the
# upper bound for the uncompressed dump staging. The operator reserve is added
# on top and must remain free after the operation.
#
# Env:
#   BACKUP_ROOT            backup root (default <repo>/backups)
#   BACKUP_DAILY_DIR       destination dir (default $BACKUP_ROOT/daily)
#   BACKUP_STAGING_DIR     staging parent (default $BACKUP_ROOT)
#   BACKUP_UPLOADS_DIR     host uploads dir (default <repo>/back/uploads)
#   BACKUP_MIN_FREE_BYTES  reserve kept free (env, else config.env, default 512 MiB)
#   BACKUP_CONFIG_FILE     config file read for the reserve
#   POSTGRES_CONTAINER, POSTGRES_USER, POSTGRES_DB  size query
#
# Exit 0 only when every check passed. Any unknown capacity, permission or
# filesystem result fails closed: no dump, no lock, no partial set, no pruning,
# no database change.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SET_TOOL="$SCRIPT_DIR/backup-set.py"

BACKUP_ROOT="${BACKUP_ROOT:-$REPO_ROOT/backups}"
DAILY_DIR="${BACKUP_DAILY_DIR:-$BACKUP_ROOT/daily}"
STAGING_DIR="${BACKUP_STAGING_DIR:-$BACKUP_ROOT}"
UPLOADS_DIR="${BACKUP_UPLOADS_DIR:-$REPO_ROOT/back/uploads}"
CONFIG_FILE="${BACKUP_CONFIG_FILE:-$REPO_ROOT/config.env}"
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-pos-postgres}"
PG_USER="${POSTGRES_USER:-pos}"
PG_DB="${POSTGRES_DB:-pos}"
DEFAULT_RESERVE=536870912
CONFIG_ALLOWANCE=1048576

refuse() {
    echo "PREFLIGHT REFUSED: $*" >&2
    echo "No dump was started, no lock taken, no backup published, no pruning done." >&2
    exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h) sed -n '2,29p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) refuse "unknown argument: $1" ;;
    esac
done

PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || refuse "python3/python is required"
[[ -f "$SET_TOOL" ]] || refuse "missing complete-set verifier: $SET_TOOL"

# ---------------------------------------------------------------------------
# Reserve. Environment wins; otherwise the documented config key, read without
# sourcing the file (it holds secrets). A malformed value refuses.
# ---------------------------------------------------------------------------
RESERVE_SOURCE="env BACKUP_MIN_FREE_BYTES"
RESERVE="${BACKUP_MIN_FREE_BYTES:-}"
if [[ -z "$RESERVE" ]]; then
    RESERVE_SOURCE="BACKUP_MIN_FREE_BYTES in $CONFIG_FILE"
    if [[ -f "$CONFIG_FILE" ]]; then
        RESERVE="$(sed -n 's/^BACKUP_MIN_FREE_BYTES=//p' "$CONFIG_FILE" | head -1 | tr -d '[:space:]')"
    fi
fi
if [[ -z "$RESERVE" ]]; then
    RESERVE="$DEFAULT_RESERVE"
    RESERVE_SOURCE="default"
fi
[[ "$RESERVE" =~ ^[0-9]+$ ]] || refuse "malformed BACKUP_MIN_FREE_BYTES from $RESERVE_SOURCE: expected bytes"

# ---------------------------------------------------------------------------
# 1-2. Destination exists/can be created and is writable by this operator.
# ---------------------------------------------------------------------------
mkdir -p "$DAILY_DIR" 2>/dev/null || refuse "cannot create backup destination: $DAILY_DIR"
PROBE="$DAILY_DIR/.preflight-probe.$$"
cleanup_probe() { rm -f "$PROBE"; }
trap cleanup_probe EXIT INT TERM
( : > "$PROBE" ) 2>/dev/null || refuse "backup destination is not writable: $DAILY_DIR"
rm -f "$PROBE"
trap - EXIT INT TERM

# ---------------------------------------------------------------------------
# 3-4. Capacity and filesystem. df/stat must answer; anything else is unknown.
# ---------------------------------------------------------------------------
free_bytes() {  # free_bytes <dir> -> bytes on stdout
    local out blocks
    out="$(df -Pk "$1" 2>/dev/null)" || return 1
    blocks="$(printf '%s\n' "$out" | awk 'NR==2 {print $4}')"
    [[ "$blocks" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$((blocks * 1024))"
}

device_id() {  # device_id <dir> -> filesystem device id on stdout
    local out
    out="$(stat -c '%d' "$1" 2>/dev/null)" || return 1
    [[ "$out" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$out"
}

FREE_STAGING="$(free_bytes "$STAGING_DIR")" || refuse "cannot determine free space for staging: $STAGING_DIR"
FREE_DEST="$(free_bytes "$DAILY_DIR")" || refuse "cannot determine free space for destination: $DAILY_DIR"
AVAILABLE="$FREE_STAGING"
[[ "$FREE_DEST" -lt "$AVAILABLE" ]] && AVAILABLE="$FREE_DEST"

DEV_STAGING="$(device_id "$STAGING_DIR")" || refuse "cannot determine filesystem of staging: $STAGING_DIR"
DEV_DEST="$(device_id "$DAILY_DIR")" || refuse "cannot determine filesystem of destination: $DAILY_DIR"
[[ "$DEV_STAGING" == "$DEV_DEST" ]] \
    || refuse "staging ($STAGING_DIR) and destination ($DAILY_DIR) are on different filesystems"

# ---------------------------------------------------------------------------
# 5. Existing verified backups stay untouched. Unverified leftovers from older
# failed runs are ignored (retention never counts or deletes them); the newest
# verified set is reported and never touched by this preflight.
# ---------------------------------------------------------------------------
LIST="$(find "$DAILY_DIR" -maxdepth 1 -name 'pos-backup-*.tar.enc' -printf '%T@ %p\n' 2>/dev/null)" \
    || refuse "cannot list existing backups in $DAILY_DIR"
NEWEST=""
LAST_BYTES=0
while IFS= read -r candidate; do
    [[ -n "$candidate" ]] || continue
    if "$PYTHON_BIN" "$SET_TOOL" verify "$candidate" >/dev/null 2>&1; then
        NEWEST="$candidate"
        break
    fi
done < <(printf '%s\n' "$LIST" | sort -rn | sed 's/^[0-9.]* //')
if [[ -n "$NEWEST" ]]; then
    LAST_BYTES="$(stat -c '%s' "$NEWEST" 2>/dev/null)" || refuse "cannot stat existing archive: $NEWEST"
elif [[ -n "$LIST" ]]; then
    echo "preflight: warning: existing archives fail verification; no verified set to protect" >&2
fi

UPLOADS_BYTES=0
if [[ -d "$UPLOADS_DIR" ]]; then
    UPLOADS_BYTES="$(du -sb "$UPLOADS_DIR" 2>/dev/null | awk 'NR==1 {print $1}')"
    [[ "$UPLOADS_BYTES" =~ ^[0-9]+$ ]] || refuse "cannot determine uploads size: $UPLOADS_DIR"
fi

# Cheap lower bound first: if even this cannot fit, refuse before any Docker call.
LOWER=$(( (LAST_BYTES + UPLOADS_BYTES) * 2 + CONFIG_ALLOWANCE ))
if [[ $(( AVAILABLE - RESERVE )) -lt "$LOWER" ]]; then
    echo "preflight: available        ${AVAILABLE} B"
    echo "preflight: estimated        at least ${LOWER} B (measured files only, database size not queried)"
    echo "preflight: reserve          ${RESERVE} B ($RESERVE_SOURCE)"
    echo "preflight: safe             no"
    refuse "insufficient free space on $DAILY_DIR: available ${AVAILABLE} B, lower-bound estimate ${LOWER} B, reserve ${RESERVE} B"
fi

# Database size (read-only). Unknown or non-numeric fails closed.
DB_BYTES="$(docker exec "$POSTGRES_CONTAINER" psql -U "$PG_USER" -d "$PG_DB" -tA \
    -c 'SELECT pg_database_size(current_database())' 2>/dev/null)" \
    || refuse "cannot determine database size (docker/psql unavailable)"
DB_BYTES="$(printf '%s' "$DB_BYTES" | tr -d '[:space:]')"
[[ "$DB_BYTES" =~ ^[0-9]+$ ]] || refuse "unexpected database size result: refusing to guess"

ESTIMATE=$(( (DB_BYTES + UPLOADS_BYTES) * 2 + CONFIG_ALLOWANCE ))
USABLE=$(( AVAILABLE - RESERVE ))
SAFE="yes"
[[ "$USABLE" -lt "$ESTIMATE" ]] && SAFE="no"

echo "preflight: backup root      $BACKUP_ROOT"
echo "preflight: staging fs dev   $DEV_STAGING (destination $DEV_DEST)"
echo "preflight: available        ${AVAILABLE} B"
echo "preflight: estimated        ${ESTIMATE} B (database ${DB_BYTES} B + uploads ${UPLOADS_BYTES} B, x2 peak, + ${CONFIG_ALLOWANCE} B config)"
echo "preflight: reserve          ${RESERVE} B ($RESERVE_SOURCE)"
if [[ -n "$NEWEST" ]]; then
    echo "preflight: newest verified  $(basename "$NEWEST") (${LAST_BYTES} B, left untouched)"
else
    echo "preflight: newest verified  none"
fi
echo "preflight: safe             $SAFE"

if [[ "$SAFE" != "yes" ]]; then
    refuse "insufficient free space: need ${ESTIMATE} B, usable ${USABLE} B (available ${AVAILABLE} B - reserve ${RESERVE} B)"
fi

echo "preflight: OK"
