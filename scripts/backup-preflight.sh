#!/usr/bin/env bash
# M10.2a.3 - refuse to start a backup that cannot fit or is not safe to write.
#
# Runs before the lock, before pg_dump and before any staging file is created.
# Read-only against the database: the only Docker call is pg_database_size().
#
# Peak storage of scripts/backup-create.sh, in staging order (everything below
# lives in one staging directory, on one filesystem with the destination):
#   1. payload/pg_dump.custom + payload/uploads (extracted)   D + Udisk
#   2. + <archive>.plain.tar (tar of dump + uploads)          D + Utar
#   3. + <archive>.tar.enc (age output of that tar)           D + Utar
#   4. plain tar removed; payload + ciphertext remain, config staged (K)
# The three copies coexist just before step 4. The dump D appears three times;
# the uploads appear once as extracted files (Udisk: real disk usage, block
# rounded) and twice inside the archives (Utar: the real tar stream size, which
# includes 512-byte headers, padding per file, long-name/PAX blocks and
# directory entries - none of which `du -sb` sees). So:
#   D_est = pg_database_size + 25%
#   peak  = 3 x D_est + 2 x Utar + Udisk + K
# D_est is a deliberate margin, NOT a proven upper bound. Udisk and Utar are
# measured, never assumed; no compression ratio is assumed anywhere.
#
# Inodes: extraction recreates every uploads file and directory in staging, so
# the staging filesystem must also have enough free inodes. Unknown inode
# availability fails closed.
#
# A second mode re-checks capacity after capture: `--stage-check <payload>`
# measures the staged payload's tar stream with the same tar binary, options
# and member list as backup-create.sh (tar headers and padding make the archive
# larger than the extracted payload on disk), requires room for the plaintext
# tar and the ciphertext on top of it, and re-checks free inodes for the archive
# and configuration files still to be created. create.sh runs it after
# extracting the uploads, so uploads that grew or changed shape since the
# preflight cannot silently invalidate the estimate. Unknown capacity or inodes
# still refuse.
#
# Env:
#   BACKUP_ROOT            backup root (default <repo>/backups)
#   BACKUP_DAILY_DIR       destination dir (default $BACKUP_ROOT/daily)
#   BACKUP_STAGING_DIR     staging parent (default $BACKUP_ROOT; must match
#                          the directory backup-create.sh creates .staging-* in)
#   BACKUP_UPLOADS_DIR     host uploads dir (default <repo>/back/uploads)
#   BACKUP_MIN_FREE_BYTES  reserve kept free (env, else config.env, default 512 MiB)
#   BACKUP_CONFIG_FILE     config file read for the reserve
#   POSTGRES_CONTAINER, POSTGRES_USER, POSTGRES_DB  size query
#
# Exit 0 only when every check passed. Any unknown capacity, permission,
# inode or filesystem result fails closed: no dump, no lock, no partial set,
# no pruning, no database change.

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
CONFIG_ALLOWANCE=2097152   # 2 MiB: manifest, sidecar, checksums, config copies, tar end
DUMP_MARGIN_PCT=25         # pg_database_size margin for dump headers/poor compression
PEAK_FACTOR=3              # payload + plaintext tar + ciphertext coexist
INODE_ALLOWANCE=16         # staging dir, lock dir, 5 published files, config staging
STAGE_INODE_ALLOWANCE=16   # payload tar, ciphertext, checksums, config dir/env/tar/enc, sidecar

MODE="full"
PAYLOAD_DIR=""

refuse() {
    echo "PREFLIGHT REFUSED: $*" >&2
    echo "No dump was started, no lock taken, no backup published, no pruning done." >&2
    exit 1
}

refuse_after_capture() {
    echo "PREFLIGHT REFUSED: $*" >&2
    echo "No archive was published and no pruning was done; the staged files are removed." >&2
    exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h) awk 'NR>1 { if (/^#/) { sub(/^# ?/, ""); print } else exit }' "${BASH_SOURCE[0]}"; exit 0 ;;
        --stage-check) MODE="stage"; PAYLOAD_DIR="${2:-}"; shift 2 ;;
        *) refuse "unknown argument: $1" ;;
    esac
done

PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || refuse "python3/python is required"
[[ -f "$SET_TOOL" ]] || refuse "missing complete-set verifier: $SET_TOOL"

# ---------------------------------------------------------------------------
# Measured helpers. Every failure is unknown capacity, never zero.
# ---------------------------------------------------------------------------
free_bytes() {  # free_bytes <dir> -> bytes on stdout
    local out blocks
    out="$(df -Pk "$1" 2>/dev/null)" || return 1
    blocks="$(printf '%s\n' "$out" | awk 'NR==2 {print $4}')"
    [[ "$blocks" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$((blocks * 1024))"
}

free_inodes() {  # free_inodes <dir> -> inodes on stdout
    local out inodes
    out="$(df -Pi "$1" 2>/dev/null)" || return 1
    inodes="$(printf '%s\n' "$out" | awk 'NR==2 {print $4}')"
    [[ "$inodes" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$inodes"
}

device_id() {  # device_id <dir> -> filesystem device id on stdout
    local out
    out="$(stat -c '%d' "$1" 2>/dev/null)" || return 1
    [[ "$out" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$out"
}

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
# Post-capture mode: the payload exists, only the two archive copies are left.
# ---------------------------------------------------------------------------
if [[ "$MODE" == "stage" ]]; then
    [[ -n "$PAYLOAD_DIR" ]] || refuse "stage check needs a payload directory"
    [[ -d "$PAYLOAD_DIR" ]] || refuse_after_capture "staged payload does not exist: $PAYLOAD_DIR"
    STAGE_DIR="$(dirname "$PAYLOAD_DIR")"
    PAYLOAD_BYTES="$(du -s --block-size=1 "$PAYLOAD_DIR" 2>/dev/null | awk 'NR==1 {print $1}')" \
        || refuse_after_capture "cannot determine staged payload size: $PAYLOAD_DIR"
    [[ "$PAYLOAD_BYTES" =~ ^[0-9]+$ ]] \
        || refuse_after_capture "unexpected staged payload size: refusing to guess"
    # Same binary, options and member list as backup-create.sh step 4: tar
    # headers and padding make the archive larger than the extracted payload.
    STAGED_TAR_BYTES="$(tar -C "$PAYLOAD_DIR" -cf - pg_dump.custom uploads MANIFEST.json 2>/dev/null | wc -c)" \
        || refuse_after_capture "cannot measure the staged payload archive: $PAYLOAD_DIR"
    STAGED_TAR_BYTES="$(printf '%s' "$STAGED_TAR_BYTES" | tr -d '[:space:]')"
    [[ "$STAGED_TAR_BYTES" =~ ^[0-9]+$ && "$STAGED_TAR_BYTES" -gt 0 ]] \
        || refuse_after_capture "cannot measure the staged payload archive: $PAYLOAD_DIR"
    FREE_STAGE="$(free_bytes "$STAGE_DIR")" \
        || refuse_after_capture "cannot determine free space for staging: $STAGE_DIR"
    INODES_FREE="$(free_inodes "$STAGE_DIR")" \
        || refuse_after_capture "cannot determine free inodes after capture (filesystem does not report them): $STAGE_DIR"
    NEED=$(( PEAK_FACTOR - 1 ))
    REMAINING=$(( NEED * STAGED_TAR_BYTES + CONFIG_ALLOWANCE ))
    USABLE=$(( FREE_STAGE - RESERVE ))
    echo "preflight: staged payload   ${PAYLOAD_BYTES} B on disk"
    echo "preflight: staged archive   ${STAGED_TAR_BYTES} B"
    echo "preflight: remaining need   ${REMAINING} B (plaintext tar + ciphertext)"
    echo "preflight: available        ${FREE_STAGE} B"
    echo "preflight: inodes           ${INODES_FREE} free, ${STAGE_INODE_ALLOWANCE} needed"
    echo "preflight: reserve          ${RESERVE} B ($RESERVE_SOURCE)"
    if [[ "$USABLE" -lt "$REMAINING" ]]; then
        echo "preflight: safe             no"
        refuse_after_capture "staged payload no longer fits: needs ${REMAINING} B more, usable ${USABLE} B"
    fi
    if [[ "$INODES_FREE" -lt "$STAGE_INODE_ALLOWANCE" ]]; then
        echo "preflight: safe             no"
        refuse_after_capture "insufficient free inodes after capture on $STAGE_DIR: need ${STAGE_INODE_ALLOWANCE}, free ${INODES_FREE}"
    fi
    echo "preflight: safe             yes"
    echo "preflight: OK"
    exit 0
fi

# ---------------------------------------------------------------------------
# 1-2. Destination and staging exist/can be created and are writable by this
# operator. The staging root is the directory backup-create.sh puts .staging-*
# in, so it is probed separately from the destination.
# ---------------------------------------------------------------------------
mkdir -p "$DAILY_DIR" 2>/dev/null || refuse "cannot create backup destination: $DAILY_DIR"
if [[ ! -d "$STAGING_DIR" ]]; then
    refuse "staging directory does not exist: $STAGING_DIR"
fi
PROBE_DEST="$DAILY_DIR/.preflight-probe.$$"
PROBE_STAGE="$STAGING_DIR/.preflight-probe.$$"
cleanup_probe() { rm -f "$PROBE_DEST" "$PROBE_STAGE"; }
trap cleanup_probe EXIT INT TERM
( : > "$PROBE_DEST" ) 2>/dev/null || refuse "backup destination is not writable: $DAILY_DIR"
( : > "$PROBE_STAGE" ) 2>/dev/null || refuse "backup staging directory is not writable: $STAGING_DIR"
rm -f "$PROBE_DEST" "$PROBE_STAGE"
trap - EXIT INT TERM

# ---------------------------------------------------------------------------
# 3-4. Capacity and filesystem. df/stat must answer; anything else is unknown.
# ---------------------------------------------------------------------------
FREE_STAGING="$(free_bytes "$STAGING_DIR")" || refuse "cannot determine free space for staging: $STAGING_DIR"
FREE_DEST="$(free_bytes "$DAILY_DIR")" || refuse "cannot determine free space for destination: $DAILY_DIR"
AVAILABLE="$FREE_STAGING"
[[ "$FREE_DEST" -lt "$AVAILABLE" ]] && AVAILABLE="$FREE_DEST"

DEV_STAGING="$(device_id "$STAGING_DIR")" || refuse "cannot determine filesystem of staging: $STAGING_DIR"
DEV_DEST="$(device_id "$DAILY_DIR")" || refuse "cannot determine filesystem of destination: $DAILY_DIR"
[[ "$DEV_STAGING" == "$DEV_DEST" ]] \
    || refuse "staging ($STAGING_DIR) and destination ($DAILY_DIR) are on different filesystems"

# ---------------------------------------------------------------------------
# 5. Uploads. Missing or unreadable is unknown, not zero.
#   U_apparent  `du -sb`        content bytes (reporting only)
#   U_disk      `du -sB1`       what the extracted copy really occupies
#   U_tar       `tar -cf -`     what the archive really contains, including
#                                headers, per-file padding and directory entries
# The tar stream is measured, not estimated analytically: header size depends
# on name lengths, file types and PAX extensions, and a wrong analytic model is
# exactly how the 2x estimate went wrong. Cost: one extra read of the uploads
# tree, never staged to disk and never a Docker call.
# ---------------------------------------------------------------------------
[[ -d "$UPLOADS_DIR" ]] \
    || refuse "uploads directory is missing (set BACKUP_UPLOADS_DIR or start the stack): $UPLOADS_DIR"
UPLOADS_APPARENT="$(du -sb "$UPLOADS_DIR" 2>/dev/null | awk 'NR==1 {print $1}')" \
    || refuse "cannot determine uploads size: $UPLOADS_DIR"
[[ "$UPLOADS_APPARENT" =~ ^[0-9]+$ ]] \
    || refuse "unexpected uploads size result for $UPLOADS_DIR: refusing to guess"
UPLOADS_ON_DISK="$(du -s --block-size=1 "$UPLOADS_DIR" 2>/dev/null | awk 'NR==1 {print $1}')" \
    || refuse "cannot determine uploads disk usage: $UPLOADS_DIR"
[[ "$UPLOADS_ON_DISK" =~ ^[0-9]+$ ]] \
    || refuse "unexpected uploads disk usage result for $UPLOADS_DIR: refusing to guess"
UPLOADS_ENTRIES="$(find "$UPLOADS_DIR" -mindepth 1 2>/dev/null | wc -l)" \
    || refuse "cannot count uploads entries: $UPLOADS_DIR"
UPLOADS_ENTRIES="$(printf '%s' "$UPLOADS_ENTRIES" | tr -d '[:space:]')"
[[ "$UPLOADS_ENTRIES" =~ ^[0-9]+$ ]] \
    || refuse "unexpected uploads entry count: refusing to guess"
UPLOADS_PARENT="$(dirname "${UPLOADS_DIR%/}")"
UPLOADS_NAME="$(basename "${UPLOADS_DIR%/}")"
UPLOADS_TAR_BYTES="$(tar -C "$UPLOADS_PARENT" -cf - "$UPLOADS_NAME" 2>/dev/null | wc -c)" \
    || refuse "cannot measure the uploads archive: $UPLOADS_DIR"
UPLOADS_TAR_BYTES="$(printf '%s' "$UPLOADS_TAR_BYTES" | tr -d '[:space:]')"
[[ "$UPLOADS_TAR_BYTES" =~ ^[0-9]+$ && "$UPLOADS_TAR_BYTES" -gt 0 ]] \
    || refuse "cannot measure the uploads archive: $UPLOADS_DIR"

# Uploads-only floor: the extracted copy plus two archive copies. It is a strict
# subset of the full estimate (the dump term is >= 0), so refusing on the floor
# can never be stricter than the full model, and it saves the DB query when the
# uploads alone already cannot fit.
FLOOR=$(( (PEAK_FACTOR - 1) * UPLOADS_TAR_BYTES + UPLOADS_ON_DISK + CONFIG_ALLOWANCE ))
if [[ $(( AVAILABLE - RESERVE )) -lt "$FLOOR" ]]; then
    echo "preflight: available        ${AVAILABLE} B"
    echo "preflight: estimated        at least ${FLOOR} B (uploads only, database size not queried)"
    echo "preflight: reserve          ${RESERVE} B ($RESERVE_SOURCE)"
    echo "preflight: safe             no"
    refuse "insufficient free space on $DAILY_DIR: available ${AVAILABLE} B, uploads-only floor ${FLOOR} B, reserve ${RESERVE} B"
fi

# ---------------------------------------------------------------------------
# 6. Inodes. Extraction recreates every uploads entry in staging, so bytes
# alone are not enough on a filesystem with few inodes left.
# ---------------------------------------------------------------------------
INODES_FREE="$(free_inodes "$STAGING_DIR")" \
    || refuse "cannot determine free inodes (filesystem does not report them): $STAGING_DIR"
INODES_NEEDED=$(( UPLOADS_ENTRIES + INODE_ALLOWANCE ))
if [[ "$INODES_FREE" -lt "$INODES_NEEDED" ]]; then
    echo "preflight: free inodes      ${INODES_FREE}"
    echo "preflight: inodes needed    ${INODES_NEEDED} (uploads entries ${UPLOADS_ENTRIES} + ${INODE_ALLOWANCE})"
    echo "preflight: safe             no"
    refuse "insufficient free inodes on $STAGING_DIR: need ${INODES_NEEDED}, free ${INODES_FREE}"
fi

# ---------------------------------------------------------------------------
# 7. Database size (read-only). Unknown or non-numeric fails closed.
# ---------------------------------------------------------------------------
DB_BYTES="$(docker exec "$POSTGRES_CONTAINER" psql -U "$PG_USER" -d "$PG_DB" -tA \
    -c 'SELECT pg_database_size(current_database())' 2>/dev/null)" \
    || refuse "cannot determine database size (docker/psql unavailable)"
DB_BYTES="$(printf '%s' "$DB_BYTES" | tr -d '[:space:]')"
[[ "$DB_BYTES" =~ ^[0-9]+$ ]] || refuse "unexpected database size result: refusing to guess"
DUMP_BYTES=$(( DB_BYTES + DB_BYTES * DUMP_MARGIN_PCT / 100 ))

# ---------------------------------------------------------------------------
# 8. Existing verified backups are reported and left untouched. Unverified
# leftovers from older failed runs are ignored (retention never counts or
# deletes them); they are not used for capacity, because an encrypted archive
# says nothing reliable about the next dump size.
# ---------------------------------------------------------------------------
LIST="$(find "$DAILY_DIR" -maxdepth 1 -name 'pos-backup-*.tar.enc' -printf '%T@ %p\n' 2>/dev/null)" \
    || refuse "cannot list existing backups in $DAILY_DIR"
NEWEST=""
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

ESTIMATE=$(( PEAK_FACTOR * DUMP_BYTES + (PEAK_FACTOR - 1) * UPLOADS_TAR_BYTES \
    + UPLOADS_ON_DISK + CONFIG_ALLOWANCE ))
USABLE=$(( AVAILABLE - RESERVE ))
SAFE="yes"
[[ "$USABLE" -lt "$ESTIMATE" ]] && SAFE="no"

echo "preflight: backup root      $BACKUP_ROOT"
echo "preflight: staging fs dev   $DEV_STAGING (destination $DEV_DEST)"
echo "preflight: available        ${AVAILABLE} B"
echo "preflight: database         ${DB_BYTES} B (dump estimate ${DUMP_BYTES} B, +${DUMP_MARGIN_PCT}% margin)"
echo "preflight: uploads          ${UPLOADS_APPARENT} B apparent, ${UPLOADS_ON_DISK} B on disk, ${UPLOADS_ENTRIES} entries, archive ${UPLOADS_TAR_BYTES} B"
echo "preflight: inodes           ${INODES_FREE} free, ${INODES_NEEDED} needed"
echo "preflight: estimated        ${ESTIMATE} B (${PEAK_FACTOR} x dump + 2 x uploads archive + uploads on disk + ${CONFIG_ALLOWANCE} B)"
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
