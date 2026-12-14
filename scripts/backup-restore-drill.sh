#!/usr/bin/env bash
# M10.4a - isolated restore drill: prove a real backup can be decrypted, restored
# into a separate PostgreSQL 18 instance, reconciled and started as the app.
#
# Safety boundary (enforced, not advisory):
#   * its own Docker network, PostgreSQL container, disposable volume, scratch
#     uploads and scratch config directory - nothing is shared with the POS stack
#   * no published database port; the backend binds 127.0.0.1:<random> only
#   * the source archive is opened read-only and only sha256sum'd after the run
#   * temporary plaintext (payload tar, config.env) lives in a 0700 mktemp dir and
#     is removed on success and on failure
#   * with a scratch DB up, outbound integrations are neutralised before the app
#     starts (tenant SMTP columns, reminder/digest flags, queued campaigns)
#
# Stages: A preflight/verify, B database, C uploads, D config, E reconciliation,
#         G app startup + read-only access, F financial day comparison (needs G).
#
# Source version: the backend is built from a detached worktree at the commit
# recorded in the archive manifest, never from the current checkout.
#
# Usage:
#   ./scripts/backup-restore-drill.sh [--root DIR] [--archive NAME|latest]
#
# Env:
#   BACKUP_ROOT             backup root (default <repo>/backups)
#   DRILL_POSTGRES_IMAGE    default postgres:18-alpine3.23
#   DRILL_BACK_IMAGE        optional prebuilt image; default builds from the
#                           recorded commit (dependencies must match it if set)
#   DRILL_LOGIN_EMAIL       owner account for the authenticated read/report check
#   DRILL_LOGIN_PASSWORD    its password (never printed)
#   BACKUP_AGE_IDENTITY_FILE / GNUPGHOME   operator key (default
#                           ~/.pos-backup/age-identity.txt), as in backup-verify.sh
#
# Exit: 0 only when every required stage passed. A dirty data condition (e.g. no
# uploaded file is referenced by a row) is reported as a limitation, not a pass.

set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COUNTS_SQL="$SCRIPT_DIR/backup-manifest-counts.sql"
VERIFY="$SCRIPT_DIR/backup-verify.sh"
WORKTREE_TOOL="$SCRIPT_DIR/git-worktree-at-commit.sh"

BACKUP_ROOT="${BACKUP_ROOT:-$REPO_ROOT/backups}"
ARCHIVE_ARG="latest"
PG_IMAGE="${DRILL_POSTGRES_IMAGE:-postgres:18-alpine3.23}"
BACK_IMAGE="${DRILL_BACK_IMAGE:-}"
LOGIN_EMAIL="${DRILL_LOGIN_EMAIL:-}"
LOGIN_PASSWORD="${DRILL_LOGIN_PASSWORD:-}"

PYTHON_BIN="$(command -v python3 || command -v python || true)"

STAGE_LABEL="preflight"
fail() { FAILED_STAGE="$STAGE_LABEL"; echo "ERROR: $*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
step() { STAGE_LABEL="$*"; printf '\n=== %s ===\n' "$*"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --root) BACKUP_ROOT="${2:-}"; shift 2 ;;
        --archive) ARCHIVE_ARG="${2:-}"; shift 2 ;;
        --help|-h) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"; exit 0 ;;
        -*) fail "unknown option: $1" ;;
        *) ARCHIVE_ARG="$1"; shift ;;
    esac
done

for cmd in docker tar sha256sum curl; do
    command -v "$cmd" >/dev/null 2>&1 || fail "$cmd not found"
done
[[ -n "$PYTHON_BIN" ]] || fail "python3/python is required"
[[ -f "$COUNTS_SQL" ]] || fail "missing counts SQL: $COUNTS_SQL"
[[ -x "$VERIFY" ]] || fail "missing backup-verify.sh: $VERIFY"
[[ -x "$WORKTREE_TOOL" ]] || fail "missing worktree helper: $WORKTREE_TOOL"
docker info >/dev/null 2>&1 || fail "docker is not available"

# ---------------------------------------------------------------------------
# Windows/Linux path helpers + timings
# ---------------------------------------------------------------------------
host_path() {  # path Docker can bind on this host
    if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi
}
now_ms() { "$PYTHON_BIN" -c 'import time; print(int(time.time() * 1000))'; }
MS_PREFLIGHT=0; MS_BUILD=0; MS_PROVISION=0; MS_DECRYPT=0; MS_DB=0
MS_UPLOADS=0; MS_CONFIG=0; MS_STARTUP=0; MS_TOTAL=0
DRILL_T0="$(now_ms)"

WORK="$(mktemp -d -t pos-restore-drill-XXXXXX)"
chmod 700 "$WORK"
SOURCE_DIR=""
SOURCE_COMMIT=""
BACK_IMAGE_ID=""

DRILL_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
NET="pos-drill-net-$DRILL_ID"
PG_VOLUME="pos-drill-pgdata-$DRILL_ID"
PG_NAME="pos-drill-postgres-$DRILL_ID"
BACK_NAME="pos-drill-back-$DRILL_ID"
APP_PORT=""

FAILED_STAGE=""
cleanup() {
    local rc=$?
    set +e
    if [[ -n "$FAILED_STAGE" ]]; then
        log ""
        log "--- $FAILED_STAGE failed: recent backend/postgres log lines ---"
        docker logs --tail 60 "$BACK_NAME" 2>&1 | sed 's/\(password\|token\|secret\)[^ ]*/\1***/Ig' || true
        docker logs --tail 30 "$PG_NAME" 2>&1 || true
    fi
    # Scratch resources first, then plaintext and the detached worktree.
    docker rm -f "$BACK_NAME" >/dev/null 2>&1
    docker rm -f "$PG_NAME" >/dev/null 2>&1
    docker volume rm -f "$PG_VOLUME" >/dev/null 2>&1
    docker network rm "$NET" >/dev/null 2>&1
    if [[ -n "$SOURCE_DIR" && -d "$SOURCE_DIR" ]]; then
        git -C "$REPO_ROOT" worktree remove --force "$SOURCE_DIR" >/dev/null 2>&1 \
            || rm -rf "$SOURCE_DIR"
        git -C "$REPO_ROOT" worktree prune >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK"
    exit $rc
}
trap cleanup EXIT

json_field() {  # json_field FILE dotted.path  (always prints JSON for objects/arrays)
    "$PYTHON_BIN" - "$1" "$2" <<'PY'
import json, sys
node = json.load(open(sys.argv[1], encoding="utf-8"))
for part in sys.argv[2].split("."):
    node = node[part]
print(json.dumps(node) if isinstance(node, (dict, list)) else node)
PY
}

# ---------------------------------------------------------------------------
# A. preflight - normal + full verification, record what is being restored
# ---------------------------------------------------------------------------
step "A. preflight"
A_T0="$(now_ms)"

[[ -d "$BACKUP_ROOT" ]] || fail "backup root not found: $BACKUP_ROOT"
if [[ "$ARCHIVE_ARG" == "latest" ]]; then
    ARCHIVE="$(find "$BACKUP_ROOT" -maxdepth 2 -name 'pos-backup-*.tar.enc' -printf '%T@ %p\n' \
        | sort -rn | head -1 | sed 's/^[^ ]* //')"
    [[ -n "$ARCHIVE" ]] || fail "no archives under $BACKUP_ROOT"
elif [[ -f "$ARCHIVE_ARG" ]]; then
    ARCHIVE="$ARCHIVE_ARG"
elif [[ -f "$BACKUP_ROOT/daily/$ARCHIVE_ARG" ]]; then
    ARCHIVE="$BACKUP_ROOT/daily/$ARCHIVE_ARG"
elif [[ -f "$BACKUP_ROOT/$ARCHIVE_ARG" ]]; then
    ARCHIVE="$BACKUP_ROOT/$ARCHIVE_ARG"
else
    fail "archive not found: $ARCHIVE_ARG"
fi
ARCHIVE_DIR="$(cd "$(dirname "$ARCHIVE")" && pwd)"
ARCHIVE="$ARCHIVE_DIR/$(basename "$ARCHIVE")"
BASE="$(basename "$ARCHIVE" .tar.enc)"
SIDECAR="$ARCHIVE_DIR/$BASE.manifest.json"
CONFIG_ENC="$ARCHIVE_DIR/$BASE.config.enc"

[[ -s "$ARCHIVE" ]] || fail "archive missing or empty: $ARCHIVE"
[[ -s "$SIDECAR" ]] || fail "sidecar missing: $SIDECAR"
[[ -s "$CONFIG_ENC" ]] || fail "encrypted config missing: $CONFIG_ENC"

ARCHIVE_SHA_START="$(sha256sum "$ARCHIVE" | awk '{print $1}')"
ARCHIVE_BYTES="$(stat -c '%s' "$ARCHIVE" 2>/dev/null || wc -c < "$ARCHIVE")"
CREATED_AT="$(json_field "$SIDECAR" created_at)"
COMMIT="$(json_field "$SIDECAR" commit)"
SCHEMA_VERSION="$(json_field "$SIDECAR" schema_version)"
HOSTNAME_BAK="$(json_field "$SIDECAR" hostname)"
ENCRYPTION="$(json_field "$SIDECAR" payload.encryption)"
UPLOAD_COUNT="$(json_field "$SIDECAR" uploads.file_count)"
UPLOAD_BYTES="$(json_field "$SIDECAR" uploads.byte_size)"
PAYLOAD_PLAIN_SHA="$(json_field "$SIDECAR" payload.plain_sha256)"
CONFIG_PLAIN_SHA="$(json_field "$SIDECAR" config.plain_sha256)"

log "archive:      $ARCHIVE"
log "size:         $ARCHIVE_BYTES bytes"
log "sha256:       $ARCHIVE_SHA_START"
log "created_at:   $CREATED_AT   host: $HOSTNAME_BAK   commit: $COMMIT   schema: $SCHEMA_VERSION"
log "encryption:   $ENCRYPTION   uploads: $UPLOAD_COUNT files / $UPLOAD_BYTES bytes"
log "effective HEAD: $(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"

step "A1. normal verification"
"$VERIFY" --root "$BACKUP_ROOT" "$ARCHIVE" 2>&1 | tee "$WORK/verify-normal.log"
[[ "${PIPESTATUS[0]}" -eq 0 ]] || fail "normal verification failed"

step "A2. full verification (decrypts; needs the operator key)"
"$VERIFY" --full --root "$BACKUP_ROOT" "$ARCHIVE" 2>&1 | tee "$WORK/verify-full.log"
[[ "${PIPESTATUS[0]}" -eq 0 ]] || fail "full verification failed - the drill does not bypass encryption"

# Key custody: never accept key material inside the repository.
AGE_IDENTITY="${BACKUP_AGE_IDENTITY_FILE:-$HOME/.pos-backup/age-identity.txt}"
case "$ENCRYPTION" in
    age)
        [[ -s "$AGE_IDENTITY" ]] || fail "age identity missing: $AGE_IDENTITY"
        ;;
    gpg) ;;
    *) fail "unknown encryption in sidecar: $ENCRYPTION" ;;
esac
if [[ -n "${GNUPGHOME:-}" && "$(cd "$GNUPGHOME" && pwd)" == "$REPO_ROOT"* ]]; then
    fail "GNUPGHOME is inside the repository - move the operator key outside it"
fi
[[ ! -e "$REPO_ROOT/age-identity.txt" ]] || fail "private age key found inside the repository"
[[ ! -e "$BACKUP_ROOT/age-identity.txt" ]] || fail "private age key found inside the backup root"

# Linux permission evidence. Windows/NTFS results are not Linux evidence.
if [[ "$(uname -s)" == Linux ]]; then
    mode_of() { stat -c '%a' "$1"; }
    [[ "$(mode_of "$BACKUP_ROOT")" == "2750" ]] \
        || fail "backup root is not 2750 (group-readable setgid): $BACKUP_ROOT"
    for f in "$ARCHIVE" "$SIDECAR" "$CONFIG_ENC" "$ARCHIVE.sha256" "$CONFIG_ENC.sha256"; do
        [[ -e "$f" ]] || continue
        [[ "$(mode_of "$f")" == "640" ]] || fail "backup file is not 0640: $f"
    done
    log "Linux filesystem permissions: backup root 2750, artifacts 0640 (backend group read-only)"
else
    log "NOT Linux ($(uname -s)): file-mode acceptance is not demonstrated by this run"
fi
MS_PREFLIGHT=$(( $(now_ms) - A_T0 ))

# ---------------------------------------------------------------------------
# A3. backend source at the exact commit recorded in the archive
# ---------------------------------------------------------------------------
step "A3. recorded source commit + backend image"
BUILD_T0="$(now_ms)"
SOURCE_DIR="$WORK/source"
SOURCE_COMMIT="$("$WORKTREE_TOOL" "$REPO_ROOT" "$COMMIT" "$SOURCE_DIR")" \
    || fail "recorded commit is not available; a drill cannot substitute current source"
log "archive commit:   $COMMIT"
log "worktree commit:  $SOURCE_COMMIT (detached, $SOURCE_DIR)"
if [[ -n "$BACK_IMAGE" ]]; then
    log "DRILL_BACK_IMAGE=$BACK_IMAGE (operator-selected; dependencies must match $SOURCE_COMMIT)"
else
    BACK_IMAGE="pos-drill-back:${SOURCE_COMMIT:0:12}"
    docker build -t "$BACK_IMAGE" "$SOURCE_DIR/back" > "$WORK/docker-build.log" 2>&1 \
        || { tail -30 "$WORK/docker-build.log"; fail "could not build the backend from $SOURCE_COMMIT"; }
fi
BACK_IMAGE_ID="$(docker image inspect -f '{{.Id}}' "$BACK_IMAGE")" \
    || fail "could not record image identity for $BACK_IMAGE"
log "backend image:    $BACK_IMAGE ($BACK_IMAGE_ID)"
MS_BUILD=$(( $(now_ms) - BUILD_T0 ))

# ---------------------------------------------------------------------------
# B. isolated PostgreSQL 18 + database restore
# ---------------------------------------------------------------------------
step "B. database restore into an isolated PostgreSQL 18 instance"
B_T0="$(now_ms)"
docker network create "$NET" >/dev/null
docker volume create "$PG_VOLUME" >/dev/null
MSYS_NO_PATHCONV=1 docker run -d --name "$PG_NAME" --network "$NET" --network-alias db \
    -e POSTGRES_USER=pos -e POSTGRES_PASSWORD=pos -e POSTGRES_DB=pos \
    -v "$PG_VOLUME:/var/lib/postgresql" \
    --health-cmd 'pg_isready -U pos -d pos' --health-interval 2s --health-retries 30 \
    "$PG_IMAGE" >/dev/null

for _ in $(seq 1 90); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$PG_NAME" 2>/dev/null || echo x)" == healthy ]] && break
    sleep 1
done
[[ "$(docker inspect -f '{{.State.Health.Status}}' "$PG_NAME" 2>/dev/null || echo x)" == healthy ]] \
    || fail "scratch PostgreSQL did not become healthy"
log "scratch PostgreSQL healthy: $(docker exec "$PG_NAME" psql -U pos -d pos -tA -c 'show server_version')"
log "postgres container: $PG_NAME on network $NET (no host port), volume $PG_VOLUME"
MS_PROVISION=$(( $(now_ms) - B_T0 ))
log "scratch provisioning (network, volume, PostgreSQL startup): $(printf '%d.%03d s' $((MS_PROVISION / 1000)) $((MS_PROVISION % 1000)))"

# Decrypt the payload to a 0700 dir. This is the only plaintext copy.
step "B1. decrypt payload"
D_T0="$(now_ms)"
case "$ENCRYPTION" in
    age)
        age --decrypt --identity "$AGE_IDENTITY" \
            --output "$WORK/payload.tar" "$ARCHIVE" || fail "age decryption failed"
        ;;
    gpg)
        gpg --batch --quiet --yes --output "$WORK/payload.tar" --decrypt "$ARCHIVE" \
            || fail "gpg decryption failed"
        ;;
esac
chmod 600 "$WORK/payload.tar"
[[ "$(sha256sum "$WORK/payload.tar" | awk '{print $1}')" == "$PAYLOAD_PLAIN_SHA" ]] \
    || fail "decrypted payload does not match sidecar plain_sha256"
MS_DECRYPT=$(( $(now_ms) - D_T0 ))
log "decrypted payload matches plain_sha256 ($MS_DECRYPT ms)"

mkdir -p "$WORK/payload"
tar -C "$WORK/payload" -xf "$WORK/payload.tar" || fail "payload tar extraction failed"
[[ -s "$WORK/payload/pg_dump.custom" ]] || fail "payload is missing pg_dump.custom"
[[ -s "$WORK/payload/MANIFEST.json" ]] || fail "payload is missing MANIFEST.json"

step "B2. pg_restore (--exit-on-error --single-transaction)"
R_T0="$(now_ms)"
set +e
docker exec -i "$PG_NAME" pg_restore -U pos -d pos --exit-on-error --single-transaction --verbose \
    < "$WORK/payload/pg_dump.custom" > "$WORK/pg_restore.log" 2>&1
RESTORE_RC=$?
set -e
ERRORS="$(grep -ci 'error' "$WORK/pg_restore.log" || true)"
grep -i 'error' "$WORK/pg_restore.log" | head -20 || true
log "pg_restore exit=$RESTORE_RC errors=$ERRORS (verbose log: $WORK/pg_restore.log)"
[[ "$RESTORE_RC" -eq 0 ]] || fail "pg_restore failed (exit $RESTORE_RC)"
[[ "$ERRORS" -eq 0 ]] || fail "pg_restore reported $ERRORS error line(s)"
MS_DB=$(( $(now_ms) - R_T0 ))

RESTORED_SCHEMA="$(docker exec "$PG_NAME" psql -U pos -d pos -tA -c \
    'SELECT COALESCE(MAX(version),0) FROM schema_version' | tr -d '[:space:]')"
[[ "$RESTORED_SCHEMA" == "$SCHEMA_VERSION" ]] \
    || fail "restored schema $RESTORED_SCHEMA != manifest $SCHEMA_VERSION"
log "schema_version after restore: $RESTORED_SCHEMA"

# ---------------------------------------------------------------------------
# C. uploads
# ---------------------------------------------------------------------------
step "C. uploads"
C_T0="$(now_ms)"
UPLOADS="$WORK/payload/uploads"
[[ -d "$UPLOADS" ]] || fail "payload has no uploads/ directory"
RESTORED_FILES="$(find "$UPLOADS" -type f | wc -l | tr -d ' ')"
RESTORED_UPLOAD_BYTES="$(find "$UPLOADS" -type f -printf '%s\n' | awk '{s+=$1} END {print s+0}')"
log "restored uploads: $RESTORED_FILES files / $RESTORED_UPLOAD_BYTES bytes (manifest: $UPLOAD_COUNT / $UPLOAD_BYTES)"
[[ "$RESTORED_FILES" -eq "$UPLOAD_COUNT" ]] || fail "upload file count mismatch"
[[ "$RESTORED_UPLOAD_BYTES" -eq "$UPLOAD_BYTES" ]] || fail "upload byte size mismatch"
MS_UPLOADS=$(( $(now_ms) - C_T0 ))

step "C1. referenced upload files"
REFS="$(docker exec "$PG_NAME" psql -U pos -d pos -tA -F '|' -c "
    SELECT 'product', p.id::text, p.tenant_id::text, p.image_filename FROM product p
      WHERE coalesce(length(p.image_filename),0) > 0
    UNION ALL
    SELECT 'tenant_logo', t.id::text, t.id::text, t.logo_filename FROM tenant t
      WHERE coalesce(length(t.logo_filename),0) > 0
    UNION ALL
    SELECT 'tenant_header', t.id::text, t.id::text, t.header_background_filename FROM tenant t
      WHERE coalesce(length(t.header_background_filename),0) > 0
    UNION ALL
    SELECT 'provider_product', pp.id::text, pp.provider_id::text, pp.image_filename FROM providerproduct pp
      WHERE coalesce(length(pp.image_filename),0) > 0
    UNION ALL
    SELECT 'staff_contract', s.id::text, s.tenant_id::text, s.document_filename FROM staff_contract s
      WHERE coalesce(length(s.document_filename),0) > 0
    LIMIT 50")"
REF_OK=0
REF_MISSING=0
while IFS='|' read -r kind row_id owner file; do
    [[ -n "${kind:-}" ]] || continue
    [[ -z "${file:-}" ]] && continue
    case "$kind" in
        product)          rel="$owner/products/$file" ;;
        tenant_logo)      rel="$owner/logo/$file" ;;
        tenant_header)    rel="$owner/header/$file" ;;
        staff_contract)   rel="$owner/contracts/$file" ;;
        provider_product) rel="providers/$owner/products/$file" ;;
        *)                rel="" ;;
    esac
    [[ -n "$rel" ]] || continue
    if [[ -f "$UPLOADS/$rel" ]]; then
        REF_OK=$((REF_OK + 1))
        log "  referenced and present: $kind#$row_id -> $rel"
    else
        REF_MISSING=$((REF_MISSING + 1))
        log "  referenced but MISSING: $kind#$row_id -> $rel"
    fi
done <<< "$REFS"
[[ "$REF_MISSING" -eq 0 ]] || fail "$REF_MISSING referenced upload file(s) are missing from the restore"
if [[ "$REF_OK" -lt 3 ]]; then
    log "LIMITATION: this dataset references only $REF_OK upload file(s); the >=3 referenced-file acceptance needs richer data"
fi

# Three readable restored files (used again over HTTP once the app is up).
mapfile -t SPOT_FILES < <(find "$UPLOADS" -type f | head -3 | sed "s#^$UPLOADS/##")
[[ "${#SPOT_FILES[@]}" -ge 3 ]] || fail "fewer than 3 uploaded files exist to spot-check"

# ---------------------------------------------------------------------------
# D. runtime config
# ---------------------------------------------------------------------------
step "D. runtime configuration"
CONFIG_T0="$(now_ms)"
case "$ENCRYPTION" in
    age)
        age --decrypt --identity "$AGE_IDENTITY" \
            --output "$WORK/config.tar" "$CONFIG_ENC" || fail "config decryption failed"
        ;;
    gpg)
        gpg --batch --quiet --yes --output "$WORK/config.tar" --decrypt "$CONFIG_ENC" \
            || fail "config decryption failed"
        ;;
esac
chmod 600 "$WORK/config.tar"
[[ "$(sha256sum "$WORK/config.tar" | awk '{print $1}')" == "$CONFIG_PLAIN_SHA" ]] \
    || fail "decrypted config does not match sidecar config.plain_sha256"
tar -tf "$WORK/config.tar" | grep -qx 'config.env' || fail "config archive does not contain config.env"
mkdir -p "$WORK/config"
tar -C "$WORK/config" -xf "$WORK/config.tar"
chmod 700 "$WORK/config"
chmod 600 "$WORK/config/config.env"
log "config decrypted: tar contains config.env; plaintext kept in 0700 scratch dir"
if find "$BACKUP_ROOT" -maxdepth 2 -name 'config.env' 2>/dev/null | grep -q .; then
    fail "plaintext config.env found under the backup root"
fi
if [[ -f "$REPO_ROOT/config.env" ]]; then
    log "note: a plaintext config.env exists in the repository root (expected for dev; never commit it)"
fi

# Sanitized config: scratch DB, no outbound credentials, no printer targets.
"$PYTHON_BIN" - "$WORK/config/config.env" "$WORK/config.env" <<'PY'
import sys

src, dst = sys.argv[1], sys.argv[2]
drop_exact = {
    "DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME",
    "ROOT_PATH", "PRODUCTION", "API_URL", "WS_URL",
    "RATE_LIMIT_REDIS_URL", "REDIS_URL", "PRINT_AGENT_TOKEN",
}
drop_prefix = (
    "SMTP_", "EMAIL_", "STRIPE_", "SAAS_STRIPE_", "TWILIO_", "META_",
    "LIVEKIT_", "FISCAL_", "TSE_", "PRODUCT_VISION_", "LOYALTY_",
    "BAR_PRINTER_", "KITCHEN_PRINTER_", "RECEIPT_PRINTER_",
)
overrides = {
    "DB_HOST": "db", "DB_PORT": "5432", "DB_USER": "pos",
    "DB_PASSWORD": "pos", "DB_NAME": "pos",
    "ROOT_PATH": "", "PRODUCTION": "false", "API_URL": "", "WS_URL": "",
    "RATE_LIMIT_REDIS_URL": "", "REDIS_URL": "",
}
out = []
for line in open(src, encoding="utf-8"):
    s = line.rstrip("\n")
    stripped = s.lstrip()
    if not s or stripped.startswith("#") or "=" not in s:
        out.append(s)
        continue
    key = s.split("=", 1)[0].strip()
    if key in drop_exact or key.startswith(drop_prefix):
        continue
    out.append(s)
out += ["", "# --- restore drill overrides (sanitized) ---"]
out += [f"{k}={v}" for k, v in overrides.items()]
open(dst, "w", encoding="utf-8").write("\n".join(out) + "\n")
print(f"sanitized config: {len(out)} lines; integrations disabled, DB points at db:5432")
PY
chmod 600 "$WORK/config.env"

# Neutralise outbound integrations in the scratch database (never the source).
docker exec -i "$PG_NAME" psql -U pos -d pos -v ON_ERROR_STOP=1 -q <<'SQL'
UPDATE tenant SET smtp_host = NULL, smtp_user = NULL, smtp_password = NULL,
                  reservation_reminder_24h_enabled = false,
                  reservation_reminder_2h_enabled = false,
                  daily_owner_digest_enabled = false;
UPDATE newsletter_campaign SET status = 'paused' WHERE status IN ('queued', 'sending');
UPDATE platform_feature_digest_campaign SET status = 'paused' WHERE status IN ('queued', 'sending');
UPDATE social_post SET status = 'draft' WHERE status IN ('scheduled', 'queued', 'pending', 'approved');
SQL
log "outbound integrations neutralised in the scratch database only"
MS_CONFIG=$(( $(now_ms) - CONFIG_T0 ))

# ---------------------------------------------------------------------------
# E. reconciliation - exact counts SQL, then sequences
# ---------------------------------------------------------------------------
step "E. reconciliation"
docker exec -i "$PG_NAME" psql -U pos -d pos -v ON_ERROR_STOP=1 -tA -f - \
    < "$COUNTS_SQL" > "$WORK/restored-counts.json" || fail "restored count query failed"
"$PYTHON_BIN" - "$SIDECAR" "$WORK/restored-counts.json" <<'PY'
import json, sys

manifest = json.load(open(sys.argv[1], encoding="utf-8"))["counts"]
restored = json.load(open(sys.argv[2], encoding="utf-8"))
width = max(len(k) for k in manifest)
bad = []
print(f"{'table'.ljust(width)}  manifest  restored")
for key in manifest:
    got = restored.get(key)
    print(f"{key.ljust(width)}  {str(manifest[key]).rjust(8)}  {str(got).rjust(8)}")
    if got != manifest[key]:
        bad.append(key)
if bad:
    print("MISMATCH: " + ", ".join(bad))
    sys.exit(1)
print(f"counts match for {len(manifest)} tables")
PY

step "E1. sequence integrity"
{
    for pair in "order:order_id_seq" "orderitem:orderitem_id_seq" \
                "order_payment:order_payment_id_seq" "order_payment_item:order_payment_item_id_seq" \
                "product:product_id_seq" "user:user_id_seq" "reservation:reservation_id_seq" \
                "waiting_list_entry:waiting_list_entry_id_seq" "print_job:print_job_id_seq" \
                "order_change_event:order_change_event_id_seq" \
                "tenant_activity_event:tenant_activity_event_id_seq"; do
        table="${pair%%:*}"; seq="${pair##*:}"
        printf "SELECT '%s', (SELECT coalesce(max(id),0) FROM \"%s\"), s.last_value, s.is_called FROM %s s;\n" \
            "$table" "$table" "$seq"
    done
} | docker exec -i "$PG_NAME" psql -U pos -d pos -tA -v ON_ERROR_STOP=1 \
    > "$WORK/sequences.txt" || fail "sequence query failed"

SEQ_BAD=0
while IFS='|' read -r table max_id last_value is_called; do
    [[ -n "${table:-}" ]] || continue
    if [[ "$is_called" == "t" && "$last_value" -ge "$max_id" ]] \
       || [[ "$is_called" == "f" && "$last_value" -gt "$max_id" ]]; then
        log "  $table: max_id=$max_id sequence last_value=$last_value is_called=$is_called OK"
    else
        SEQ_BAD=$((SEQ_BAD + 1))
        log "  $table: max_id=$max_id sequence last_value=$last_value is_called=$is_called INVALID"
    fi
done < "$WORK/sequences.txt"
[[ "$SEQ_BAD" -eq 0 ]] || fail "$SEQ_BAD sequence(s) would reuse an existing id"

# ---------------------------------------------------------------------------
# G. start the backend against the restored database + uploads
# ---------------------------------------------------------------------------
step "G. application startup"
G_T0="$(now_ms)"
APP_PORT="$("$PYTHON_BIN" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
# The image was built from SOURCE_DIR/back, so /app is the recorded code. No
# source bind mount: a read-only /app cannot accept the nested config mountpoint,
# and production runs the image without a source mount too.
MSYS_NO_PATHCONV=1 docker run -d --name "$BACK_NAME" --network "$NET" \
    -p "127.0.0.1:$APP_PORT:8020" \
    -v "$(host_path "$UPLOADS"):/app/uploads" \
    -v "$(host_path "$WORK/config.env"):/app/config.env:ro" \
    "$BACK_IMAGE" >/dev/null
log "backend: $BACK_NAME, image $BACK_IMAGE ($BACK_IMAGE_ID), source commit $SOURCE_COMMIT (code baked in image), db $PG_NAME"

HEALTH_CODE=""
for _ in $(seq 1 180); do
    HEALTH_CODE="$(curl -s -o "$WORK/health.json" -w '%{http_code}' "http://127.0.0.1:$APP_PORT/health" || true)"
    [[ "$HEALTH_CODE" == "200" ]] && break
    sleep 1
done
[[ "$HEALTH_CODE" == "200" ]] || fail "backend did not become healthy (last HTTP $HEALTH_CODE)"
MS_STARTUP=$(( $(now_ms) - G_T0 ))
log "GET /health -> 200 in $MS_STARTUP ms"
cat "$WORK/health.json"; echo

DB_HEALTH_CODE="$(curl -s -o "$WORK/health-db.json" -w '%{http_code}' "http://127.0.0.1:$APP_PORT/health/db" || true)"
[[ "$DB_HEALTH_CODE" == "200" ]] || fail "GET /health/db -> $DB_HEALTH_CODE"
log "GET /health/db -> 200"; cat "$WORK/health-db.json"; echo

# Migration/schema compatibility as seen by the app itself.
docker logs "$BACK_NAME" 2>&1 | grep -Ei 'schema version|migration' | tail -5 || true
AFTER_SCHEMA="$(docker exec "$PG_NAME" psql -U pos -d pos -tA -c \
    'SELECT COALESCE(MAX(version),0) FROM schema_version' | tr -d '[:space:]')"
[[ "$AFTER_SCHEMA" == "$SCHEMA_VERSION" ]] \
    || fail "app startup changed the schema ($SCHEMA_VERSION -> $AFTER_SCHEMA)"
log "schema_version unchanged after startup: $AFTER_SCHEMA"

step "G1. read-only business data"
MENU_CODE="$(curl -s -o "$WORK/menu.json" -w '%{http_code}' "http://127.0.0.1:$APP_PORT/public/tenants/1/menu" || true)"
[[ "$MENU_CODE" == "200" ]] || fail "GET /public/tenants/1/menu -> $MENU_CODE"
"$PYTHON_BIN" - "$WORK/menu.json" <<'PY'
import json, sys
body = json.load(open(sys.argv[1], encoding="utf-8"))
cats = body.get("categories") or body.get("menu") or []
products = sum(len(c.get("products") or c.get("items") or []) for c in cats)
print(f"public menu: {len(cats)} categories, {products} products from the restored database")
if not cats:
    sys.exit("restored public menu is empty")
PY

step "G2. restored uploads over HTTP"
for rel in "${SPOT_FILES[@]}"; do
    code="$(curl -s -o "$WORK/upload.bin" -w '%{http_code}' "http://127.0.0.1:$APP_PORT/uploads/$rel" || true)"
    [[ "$code" == "200" ]] || fail "GET /uploads/$rel -> $code"
    [[ "$(sha256sum "$WORK/upload.bin" | awk '{print $1}')" == \
       "$(sha256sum "$UPLOADS/$rel" | awk '{print $1}')" ]] \
        || fail "served bytes differ from restored file: $rel"
    log "  /uploads/$rel -> 200, bytes identical"
done

# ---------------------------------------------------------------------------
# F. financial integrity on a closed day (needs the running app)
# ---------------------------------------------------------------------------
step "F. financial reconciliation"
FIN_RESULT="PENDING"
if [[ -n "$LOGIN_EMAIL" && -n "$LOGIN_PASSWORD" ]]; then
    TOKEN_CODE="$(curl -s -o "$WORK/login.json" -c "$WORK/cookies.txt" -w '%{http_code}' -X POST \
        "http://127.0.0.1:$APP_PORT/token" \
        --data-urlencode "username=$LOGIN_EMAIL" \
        --data-urlencode "password=$LOGIN_PASSWORD")"
    [[ "$TOKEN_CODE" == "200" ]] || fail "test-account login failed (HTTP $TOKEN_CODE)"
    log "test-account login -> 200 (session cookie kept in the scratch dir, never printed)"

    EMAIL_SQL="${LOGIN_EMAIL//\'/\'\'}"
    TENANT_ID="$(docker exec "$PG_NAME" psql -U pos -d pos -tA \
        -c "SELECT tenant_id FROM \"user\" WHERE email = '$EMAIL_SQL'" | tr -d '[:space:]')"
    [[ "$TENANT_ID" =~ ^[0-9]+$ ]] || fail "could not resolve tenant for the test account"

    DAY="$(docker exec "$PG_NAME" psql -U pos -d pos -tA -c "
        SELECT max(d) FROM (
          SELECT coalesce(o.paid_at, o.created_at)::date AS d
          FROM order_payment p JOIN \"order\" o ON o.id = p.order_id
          WHERE o.tenant_id = $TENANT_ID AND o.deleted_at IS NULL
            AND o.status IN ('paid','completed') AND p.voided_at IS NULL
        ) x
        WHERE d < CURRENT_DATE" | tr -d '[:space:]')"
    if [[ -n "$DAY" ]]; then
        [[ "$DAY" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || fail "unexpected closed-day value: $DAY"
    fi
    if [[ -z "$DAY" ]]; then
        log "PENDING: no closed business day with payments in tenant $TENANT_ID"
    else
        LEDGER_CENTS="$(docker exec "$PG_NAME" psql -U pos -d pos -tA -c "
            SELECT coalesce(sum(p.amount_cents),0)
            FROM order_payment p JOIN \"order\" o ON o.id = p.order_id
            WHERE o.tenant_id = $TENANT_ID AND o.deleted_at IS NULL
              AND o.status IN ('paid','completed') AND p.voided_at IS NULL
              AND coalesce(o.paid_at, o.created_at)::date = '$DAY'::date" | tr -d '[:space:]')"
        REPORT_CODE="$(curl -s -o "$WORK/report.json" -b "$WORK/cookies.txt" -w '%{http_code}' \
            "http://127.0.0.1:$APP_PORT/reports/sales?from_date=$DAY&to_date=$DAY")"
        [[ "$REPORT_CODE" == "200" ]] || fail "GET /reports/sales -> $REPORT_CODE"
        "$PYTHON_BIN" - "$WORK/report.json" "$DAY" "$LEDGER_CENTS" <<'PY'
import json, sys
body = json.load(open(sys.argv[1], encoding="utf-8"))
day, ledger = sys.argv[2], int(sys.argv[3])
rows = [r for r in body.get("by_payment_method_daily", []) if r.get("date") == day]
app_total = sum(int(r.get("amount_cents") or 0) for r in rows)
print(f"closed day {day}: payment ledger = {ledger} cents; /reports/sales = {app_total} cents")
print("by method: " + ", ".join(f"{r['payment_method']}={r['amount_cents']}" for r in rows))
if not rows:
    sys.exit("app report has no payment rows for that day - not demonstrated")
if app_total != ledger:
    sys.exit(f"FINANCIAL MISMATCH: ledger {ledger} != report {app_total}")
print("FINANCIAL CHECK PASSED: restored ledger and the application's own report agree")
PY
        FIN_RESULT="PASS ($DAY, ledger = /reports/sales)"
    fi
else
    log "PENDING: set DRILL_LOGIN_EMAIL / DRILL_LOGIN_PASSWORD to compare the ledger with /reports/sales"
fi

# ---------------------------------------------------------------------------
# Source archive is untouched + summary
# ---------------------------------------------------------------------------
ARCHIVE_SHA_END="$(sha256sum "$ARCHIVE" | awk '{print $1}')"
[[ "$ARCHIVE_SHA_END" == "$ARCHIVE_SHA_START" ]] || fail "source archive changed during the drill"
MS_TOTAL=$(( $(now_ms) - DRILL_T0 ))

CATEGORIES=$(( MS_PREFLIGHT + MS_BUILD + MS_PROVISION + MS_DECRYPT + MS_DB \
    + MS_UPLOADS + MS_CONFIG + MS_STARTUP ))
[[ "$CATEGORIES" -le "$MS_TOTAL" ]] || fail "timing categories exceed total elapsed time"
MS_OTHER=$(( MS_TOTAL - CATEGORIES ))

ms() { printf '%d.%03d s' $(( $1 / 1000 )) $(( $1 % 1000 )); }
log ""
log "=== drill evidence ==="
log "archive:            $(basename "$ARCHIVE")"
log "archive size:       $ARCHIVE_BYTES bytes"
log "archive sha256:     $ARCHIVE_SHA_START (unchanged after drill)"
log "created_at/commit:  $CREATED_AT / $COMMIT"
log "source commit:      $SOURCE_COMMIT (detached worktree; not the current checkout)"
log "backend image:      $BACK_IMAGE ($BACK_IMAGE_ID)"
log "schema_version:     $SCHEMA_VERSION (unchanged after startup)"
log "uploads:            $RESTORED_FILES files / $RESTORED_UPLOAD_BYTES bytes; referenced-present=$REF_OK referenced-missing=$REF_MISSING"
log "financial:          $FIN_RESULT"
log "timings:            preflight $(ms $MS_PREFLIGHT) | source-build $(ms $MS_BUILD) | provisioning $(ms $MS_PROVISION) | decrypt $(ms $MS_DECRYPT) | db-restore $(ms $MS_DB) | uploads $(ms $MS_UPLOADS) | config $(ms $MS_CONFIG) | startup $(ms $MS_STARTUP) | other $(ms $MS_OTHER) | total $(ms $MS_TOTAL)"
log "reconciliation:     categories $(ms $CATEGORIES) + other $(ms $MS_OTHER) = total $(ms $MS_TOTAL)"
log "RTO observation:    <= 2 h same host, <= 4 h clean host (M10_BACKUP_DR.md §3) - observed, not a guarantee"
log ""
log "DRILL PASSED (with the limitations printed above)"
