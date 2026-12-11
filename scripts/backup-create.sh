#!/usr/bin/env bash
# M10.1.1 - create one verified POS backup.
#
# What is captured:
#   pg_dump.custom  full PostgreSQL dump (custom format)
#   uploads/        back/uploads as seen by the app container
#   MANIFEST.json   internal manifest (contents, counts, commit, schema version)
# Plus, encrypted as a separate artifact outside the payload tar:
#   config.env      runtime configuration (secrets stay encrypted)
#
# Encryption: age or GnuPG only. There is no unencrypted and no OpenSSL path.
# If the configured method or recipient is unavailable the run fails before
# anything is published.
#
# Layout (BACKUP_ROOT defaults to <repo>/backups):
#   daily/pos-backup-<host>-<UTC>.tar.enc            payload
#   daily/pos-backup-<host>-<UTC>.tar.enc.sha256     sha256 of the encrypted payload
#   daily/pos-backup-<host>-<UTC>.config.enc         tar of config.env, encrypted
#   daily/pos-backup-<host>-<UTC>.config.enc.sha256
#   daily/pos-backup-<host>-<UTC>.manifest.json      external sidecar, published last
#
# Usage: ./scripts/backup-create.sh [--result-file PATH] [--keep N]
#   --result-file  JSON {archive,sidecar,config,sha256} of this exact run
#   --keep         daily archives to retain (default 14)
#
# Env: BACKUP_ROOT, BACKUP_CONFIG_FILE, BACKUP_ENCRYPTION=auto|age|gpg,
#      BACKUP_AGE_RECIPIENT_FILE, BACKUP_GPG_RECIPIENT,
#      POSTGRES_CONTAINER, BACK_CONTAINER, POSTGRES_USER, POSTGRES_DB,
#      BACKUP_RETENTION_DAILY.

set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
MANIFEST_TOOL="$SCRIPT_DIR/backup-manifest.py"
COUNTS_SQL="$SCRIPT_DIR/backup-manifest-counts.sql"
SET_TOOL="$SCRIPT_DIR/backup-set.py"
PERMISSIONS_LIB="$SCRIPT_DIR/backup-permissions.sh"

BACKUP_ROOT="${BACKUP_ROOT:-$REPO_ROOT/backups}"
DAILY_DIR="$BACKUP_ROOT/daily"
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-pos-postgres}"
BACK_CONTAINER="${BACK_CONTAINER:-pos-back}"
PG_USER="${POSTGRES_USER:-pos}"
PG_DB="${POSTGRES_DB:-pos}"
CONFIG_FILE="${BACKUP_CONFIG_FILE:-$REPO_ROOT/config.env}"
ENCRYPTION="${BACKUP_ENCRYPTION:-auto}"
AGE_RECIPIENT_FILE="${BACKUP_AGE_RECIPIENT_FILE:-$BACKUP_ROOT/age-recipient.txt}"
GPG_RECIPIENT="${BACKUP_GPG_RECIPIENT:-}"
KEEP="${BACKUP_RETENTION_DAILY:-14}"
RESULT_FILE=""

fail() { echo "ERROR: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --result-file) RESULT_FILE="${2:-}"; shift 2 ;;
        --keep) KEEP="${2:-}"; shift 2 ;;
        --help|-h) sed -n '2,32p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) fail "unknown argument: $1" ;;
    esac
done

[[ "$KEEP" =~ ^[0-9]+$ ]] || fail "--keep must be a number"
[[ -f "$COUNTS_SQL" ]] || fail "missing counts SQL: $COUNTS_SQL"
[[ -f "$SET_TOOL" ]] || fail "missing complete-set verifier: $SET_TOOL"
[[ -f "$PERMISSIONS_LIB" ]] || fail "missing permission policy: $PERMISSIONS_LIB"
# shellcheck source=scripts/backup-permissions.sh
source "$PERMISSIONS_LIB"

PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || fail "python3/python is required"
for cmd in docker tar sha256sum; do
    command -v "$cmd" >/dev/null 2>&1 || fail "$cmd not found"
done

# ---------------------------------------------------------------------------
# Encryption method: decide up front so a missing key fails before any work.
# ---------------------------------------------------------------------------
if [[ "$ENCRYPTION" == "auto" ]]; then
    if command -v age >/dev/null 2>&1 && [[ -s "$AGE_RECIPIENT_FILE" ]]; then
        ENCRYPTION="age"
    elif command -v gpg >/dev/null 2>&1 && [[ -n "$GPG_RECIPIENT" ]]; then
        ENCRYPTION="gpg"
    else
        fail "no encryption available: install age and set BACKUP_AGE_RECIPIENT_FILE, or set BACKUP_GPG_RECIPIENT"
    fi
fi

case "$ENCRYPTION" in
    age)
        command -v age >/dev/null 2>&1 || fail "BACKUP_ENCRYPTION=age but age is not installed"
        [[ -s "$AGE_RECIPIENT_FILE" ]] || fail "BACKUP_ENCRYPTION=age but recipient file is missing: $AGE_RECIPIENT_FILE"
        ;;
    gpg)
        command -v gpg >/dev/null 2>&1 || fail "BACKUP_ENCRYPTION=gpg but gpg is not installed"
        [[ -n "$GPG_RECIPIENT" ]] || fail "BACKUP_ENCRYPTION=gpg but BACKUP_GPG_RECIPIENT is empty"
        ;;
    *) fail "BACKUP_ENCRYPTION must be auto, age or gpg (got '$ENCRYPTION')" ;;
esac

[[ -f "$CONFIG_FILE" ]] || fail "runtime config not found: $CONFIG_FILE (set BACKUP_CONFIG_FILE)"

encrypt_file() {  # encrypt_file <src> <dst>
    local src="$1" dst="$2"
    if [[ "$ENCRYPTION" == "age" ]]; then
        age --recipient "$(tr -d '[:space:]' < "$AGE_RECIPIENT_FILE")" --output "$dst" "$src"
    else
        gpg --batch --yes --quiet --encrypt --recipient "$GPG_RECIPIENT" --cipher-algo AES256 --output "$dst" "$src"
    fi
}

sha256_of() { sha256sum "$1" | awk '{print $1}'; }

is_complete_set() {  # payload + checksum + config + checksum + manifest
    "$PYTHON_BIN" "$SET_TOOL" verify "$1" >/dev/null 2>&1
}

# ---------------------------------------------------------------------------
# Concurrency + staging. Atomic mkdir: no flock dependency (Git Bash lacks it).
# ---------------------------------------------------------------------------
mkdir -p "$DAILY_DIR"
backup_apply_dir_policy "$BACKUP_ROOT" "$DAILY_DIR" \
    || fail "could not enforce backup directory permissions"

LOCK_DIR="$BACKUP_ROOT/.lock"
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    fail "another backup is running (lock: $LOCK_DIR). If it is stale: rm -rf '$LOCK_DIR'"
fi

STAGE="$(mktemp -d "$BACKUP_ROOT/.staging-XXXXXX")"
cleanup() { rm -rf "$STAGE"; rmdir "$LOCK_DIR" 2>/dev/null || true; }
trap cleanup EXIT

TIMESTAMP="$(date -u +'%Y%m%dT%H%M%SZ')"
HOST_SHORT="$(hostname -s 2>/dev/null || hostname)"
BASE="pos-backup-${HOST_SHORT}-${TIMESTAMP}"
ARCHIVE_ENC="${BASE}.tar.enc"
CONFIG_ENC="${BASE}.config.enc"
SIDECAR="${BASE}.manifest.json"

mkdir -p "$STAGE/payload"
echo "=== POS backup ${TIMESTAMP} ==="
echo "target: $DAILY_DIR/$ARCHIVE_ENC"

# ---------------------------------------------------------------------------
# 1. Full database dump + readability check
# ---------------------------------------------------------------------------
echo "[1/7] pg_dump"
docker exec "$POSTGRES_CONTAINER" pg_dump -U "$PG_USER" -d "$PG_DB" -Fc > "$STAGE/payload/pg_dump.custom"
[[ -s "$STAGE/payload/pg_dump.custom" ]] || fail "pg_dump produced no output"
docker exec -i "$POSTGRES_CONTAINER" pg_restore --list < "$STAGE/payload/pg_dump.custom" > /dev/null \
    || fail "pg_restore --list rejected the dump"

# ---------------------------------------------------------------------------
# 2. Uploads
# ---------------------------------------------------------------------------
echo "[2/7] uploads"
MSYS_NO_PATHCONV=1 docker exec "$BACK_CONTAINER" tar -C /app -cf - uploads | tar -C "$STAGE/payload" -xf - \
    || fail "could not copy uploads from $BACK_CONTAINER"
UPLOAD_FILES="$(find "$STAGE/payload/uploads" -type f | wc -l | tr -d ' ')"
UPLOAD_BYTES="$(find "$STAGE/payload/uploads" -type f -printf '%s\n' | awk '{sum+=$1} END {print sum+0}')"

# ---------------------------------------------------------------------------
# 3. Counts + schema version. Any SQL error aborts; never a fake zero.
# ---------------------------------------------------------------------------
echo "[3/7] manifest counts"
COUNTS_JSON="$(docker exec -i "$POSTGRES_CONTAINER" psql -U "$PG_USER" -d "$PG_DB" \
    -v ON_ERROR_STOP=1 -tA -f - < "$COUNTS_SQL")" || fail "manifest count query failed"
COUNTS_JSON="$(printf '%s' "$COUNTS_JSON" | tr -d '\n')"
[[ -n "$COUNTS_JSON" ]] || fail "manifest count query returned nothing"
"$PYTHON_BIN" -c 'import json,sys; json.loads(sys.argv[1])' "$COUNTS_JSON" \
    || fail "manifest counts are not valid JSON"

SCHEMA_VERSION="$(docker exec "$POSTGRES_CONTAINER" psql -U "$PG_USER" -d "$PG_DB" \
    -v ON_ERROR_STOP=1 -tA -c 'SELECT COALESCE(MAX(version), 0) FROM schema_version')" \
    || fail "schema_version query failed"
SCHEMA_VERSION="$(printf '%s' "$SCHEMA_VERSION" | tr -d '[:space:]')"
[[ "$SCHEMA_VERSION" =~ ^[0-9]+$ ]] || fail "unexpected schema_version: '$SCHEMA_VERSION'"

COMMIT="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
CREATED_AT="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"

cat > "$STAGE/payload/MANIFEST.json" <<EOF
{
  "backup_version": 2,
  "created_at": "${CREATED_AT}",
  "hostname": "${HOST_SHORT}",
  "commit": "${COMMIT}",
  "schema_version": ${SCHEMA_VERSION},
  "pg_dump_format": "custom",
  "payload_members": ["pg_dump.custom", "uploads", "MANIFEST.json"],
  "uploads": {"file_count": ${UPLOAD_FILES}, "byte_size": ${UPLOAD_BYTES}},
  "counts": ${COUNTS_JSON}
}
EOF
"$PYTHON_BIN" "$MANIFEST_TOOL" validate --kind internal "$STAGE/payload/MANIFEST.json"

# ---------------------------------------------------------------------------
# 4. Payload tar + encrypt (plaintext tar removed immediately)
# ---------------------------------------------------------------------------
echo "[4/7] payload archive"
tar -C "$STAGE/payload" -cf "$STAGE/$ARCHIVE_ENC.plain.tar" pg_dump.custom uploads MANIFEST.json
tar -tf "$STAGE/$ARCHIVE_ENC.plain.tar" > /dev/null || fail "payload tar is not readable"
PAYLOAD_PLAIN_SHA="$(sha256_of "$STAGE/$ARCHIVE_ENC.plain.tar")"
encrypt_file "$STAGE/$ARCHIVE_ENC.plain.tar" "$STAGE/$ARCHIVE_ENC"
rm -f "$STAGE/$ARCHIVE_ENC.plain.tar"
PAYLOAD_SHA="$(sha256_of "$STAGE/$ARCHIVE_ENC")"
PAYLOAD_BYTES="$(stat -c '%s' "$STAGE/$ARCHIVE_ENC" 2>/dev/null || wc -c < "$STAGE/$ARCHIVE_ENC")"
printf '%s  %s\n' "$PAYLOAD_SHA" "$ARCHIVE_ENC" > "$STAGE/$ARCHIVE_ENC.sha256"

# ---------------------------------------------------------------------------
# 5. Runtime config, encrypted separately. Never published in plaintext.
# ---------------------------------------------------------------------------
echo "[5/7] runtime config"
mkdir -p "$STAGE/config"
cp "$CONFIG_FILE" "$STAGE/config/config.env"
tar -C "$STAGE/config" -cf "$STAGE/$CONFIG_ENC.plain.tar" config.env
CONFIG_PLAIN_SHA="$(sha256_of "$STAGE/$CONFIG_ENC.plain.tar")"
encrypt_file "$STAGE/$CONFIG_ENC.plain.tar" "$STAGE/$CONFIG_ENC"
rm -rf "$STAGE/config" "$STAGE/$CONFIG_ENC.plain.tar"
CONFIG_SHA="$(sha256_of "$STAGE/$CONFIG_ENC")"
CONFIG_BYTES="$(stat -c '%s' "$STAGE/$CONFIG_ENC" 2>/dev/null || wc -c < "$STAGE/$CONFIG_ENC")"
printf '%s  %s\n' "$CONFIG_SHA" "$CONFIG_ENC" > "$STAGE/$CONFIG_ENC.sha256"

# ---------------------------------------------------------------------------
# 6. External sidecar (holds the hashes; the internal manifest never does)
# ---------------------------------------------------------------------------
echo "[6/7] sidecar manifest"
"$PYTHON_BIN" "$MANIFEST_TOOL" sidecar \
    --internal "$STAGE/payload/MANIFEST.json" \
    --out "$STAGE/$SIDECAR" \
    --payload-file "$ARCHIVE_ENC" --payload-sha256 "$PAYLOAD_SHA" \
    --payload-plain-sha256 "$PAYLOAD_PLAIN_SHA" --payload-bytes "$PAYLOAD_BYTES" \
    --config-file "$CONFIG_ENC" --config-sha256 "$CONFIG_SHA" \
    --config-plain-sha256 "$CONFIG_PLAIN_SHA" --config-bytes "$CONFIG_BYTES" \
    --encryption "$ENCRYPTION"

# ---------------------------------------------------------------------------
# 7. Publish atomically. Sidecar last, so its presence means a complete set.
# ---------------------------------------------------------------------------
echo "[7/7] publish"
[[ ! -e "$DAILY_DIR/$ARCHIVE_ENC" ]] || fail "an archive named $ARCHIVE_ENC already exists"
mv -f "$STAGE/$ARCHIVE_ENC" "$DAILY_DIR/"
mv -f "$STAGE/$ARCHIVE_ENC.sha256" "$DAILY_DIR/"
mv -f "$STAGE/$CONFIG_ENC" "$DAILY_DIR/"
mv -f "$STAGE/$CONFIG_ENC.sha256" "$DAILY_DIR/"
mv -f "$STAGE/$SIDECAR" "$DAILY_DIR/"

backup_apply_artifact_policy \
    "$DAILY_DIR/$ARCHIVE_ENC" "$DAILY_DIR/$ARCHIVE_ENC.sha256" \
    "$DAILY_DIR/$CONFIG_ENC" "$DAILY_DIR/$CONFIG_ENC.sha256" \
    "$DAILY_DIR/$SIDECAR" \
    || fail "could not enforce backup artifact permissions"

if [[ -n "$RESULT_FILE" ]]; then
    "$PYTHON_BIN" "$MANIFEST_TOOL" pair --out "$RESULT_FILE" \
        "archive=$DAILY_DIR/$ARCHIVE_ENC" \
        "sidecar=$DAILY_DIR/$SIDECAR" \
        "config=$DAILY_DIR/$CONFIG_ENC" \
        "sha256=$PAYLOAD_SHA" \
        "created_at=$CREATED_AT"
fi

# ---------------------------------------------------------------------------
# Retention: verify each candidate, keep the newest KEEP verified, never the
# newest verified, never an unverified archive, never a partial run's files.
# ---------------------------------------------------------------------------
prune_daily() {
    local verified=() archives=() f
    mapfile -t archives < <(find "$DAILY_DIR" -maxdepth 1 -name 'pos-backup-*.tar.enc' -printf '%T@ %p\n' \
        | sort -rn | sed 's/^[0-9.]* //')
    for f in "${archives[@]}"; do
        if is_complete_set "$f"; then
            verified+=("$f")
        fi
    done
    local count=${#verified[@]}
    [[ "$count" -gt "$KEEP" ]] || return 0
    local i old
    for ((i = KEEP; i < count; i++)); do
        old="${verified[$i]}"
        [[ "$old" == "${verified[0]}" ]] && continue
        local prefix="${old%.tar.enc}"
        echo "prune: $(basename "$old")"
        rm -f "$old" "$old.sha256" "${prefix}.manifest.json" \
              "${prefix}.config.enc" "${prefix}.config.enc.sha256"
    done
}

# A set that does not verify must never drive retention.
if ! is_complete_set "$DAILY_DIR/$ARCHIVE_ENC"; then
    fail "published backup set did not pass complete-set verification; pruning skipped"
fi
prune_daily

echo ""
echo "backup OK: $DAILY_DIR/$ARCHIVE_ENC"
echo "sha256:    $PAYLOAD_SHA"
echo "encrypted: $ENCRYPTION"
