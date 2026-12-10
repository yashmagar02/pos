#!/usr/bin/env bash
# M10.1 - POS Backup Creation Script
# Creates a verified backup archive: pg_dump -Fc + uploads + manifest + checksum
# Usage: ./scripts/backup-create.sh [--verify-only]

set -euo pipefail

# Configuration
BACKUP_ROOT="${BACKUP_ROOT:-/var/lib/pos/backups}"
DAILY_DIR="${BACKUP_ROOT}/daily"
WEEKLY_DIR="${BACKUP_ROOT}/weekly"
MONTHLY_DIR="${BACKUP_ROOT}/monthly"
PENDING_UPLOAD_DIR="${BACKUP_ROOT}/pending-upload"

# Container names
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-pos-postgres}"
BACK_CONTAINER="${BACK_CONTAINER:-pos-back}"

# Timestamp for this run
TIMESTAMP="$(date -u +'%Y%m%dT%H%M%SZ')"
HOSTNAME="$(hostname -s)"
ARCHIVE_BASE="pos-backup-${HOSTNAME}-${TIMESTAMP}"
ARCHIVE_TAR="${ARCHIVE_BASE}.tar"
ARCHIVE_ENC="${ARCHIVE_TAR}.enc"
ARCHIVE_SHA="${ARCHIVE_ENC}.sha256"

# Paths inside the archive
PG_DUMP_FILE="pg_dump.custom"
UPLOADS_DIR="uploads"
MANIFEST_FILE="MANIFEST.json"

# Required tools check
for cmd in docker tar sha256sum; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "ERROR: $cmd not found" >&2; exit 1; }
done

# Ensure backup directories exist
mkdir -p "$DAILY_DIR" "$WEEKLY_DIR" "$MONTHLY_DIR" "$PENDING_UPLOAD_DIR"

# Temp workspace
WORKDIR="$(mktemp -d -t pos-backup-XXXXXX)"
trap 'rm -rf "$WORKDIR"' EXIT

echo "=== POS Backup ${TIMESTAMP} ==="
echo "Workdir: $WORKDIR"
echo "Target:  ${DAILY_DIR}/${ARCHIVE_ENC}"

# ---------------------------------------------------------------------------
# 1. pg_dump -Fc from the postgres container
# ---------------------------------------------------------------------------
echo "[1/6] Creating PostgreSQL custom-format dump..."
docker exec "$POSTGRES_CONTAINER" pg_dump -U pos -d pos -Fc > "${WORKDIR}/${PG_DUMP_FILE}"
if [[ ! -s "${WORKDIR}/${PG_DUMP_FILE}" ]]; then
    echo "ERROR: pg_dump produced empty output" >&2
    exit 1
fi
echo "       $(ls -lh "${WORKDIR}/${PG_DUMP_FILE}" | awk '{print $5}')"

# Verify the dump can be listed
echo "[2/6] Verifying dump integrity (pg_restore --list)..."
docker exec "$POSTGRES_CONTAINER" pg_restore --list < "${WORKDIR}/${PG_DUMP_FILE}" >/dev/null

# ---------------------------------------------------------------------------
# 2. Copy uploads from the back container (bind-mounted to host at ./back/uploads)
# ---------------------------------------------------------------------------
echo "[3/6] Archiving uploads..."
mkdir -p "${WORKDIR}/${UPLOADS_DIR}"
# The uploads directory is bind-mounted from host ./back/uploads to /app/uploads in the container
docker exec "$BACK_CONTAINER" tar -C /app -cf - uploads 2>/dev/null | tar -C "${WORKDIR}" -xf -
# Count files and bytes
UPLOAD_FILES=$(find "${WORKDIR}/${UPLOADS_DIR}" -type f 2>/dev/null | wc -l | tr -d ' ')
UPLOAD_BYTES=$(du -sb "${WORKDIR}/${UPLOADS_DIR}" 2>/dev/null | awk '{print $1}' || echo 0)
echo "       ${UPLOAD_FILES} files, ${UPLOAD_BYTES} bytes"

# ---------------------------------------------------------------------------
# 3. Create manifest
# ---------------------------------------------------------------------------
echo "[4/6] Creating manifest..."
COMMIT_HASH="$(git -C "$(dirname "$0")/.." rev-parse --short HEAD 2>/dev/null || echo unknown)"
SCHEMA_VERSION="$(docker exec "$POSTGRES_CONTAINER" psql -U pos -d pos -tAc "SELECT COALESCE(MAX(version),0) FROM schema_version" 2>/dev/null || echo 0)"

# Key table row counts for the manifest
get_count() {
    docker exec "$POSTGRES_CONTAINER" psql -U pos -d pos -tAc "SELECT COUNT(*) FROM $1 WHERE tenant_id = 1" 2>/dev/null || echo 0
}

ORDERS_COUNT=$(get_count '"order"')
PAYMENTS_COUNT=$(get_count 'order_payment')
ITEMS_COUNT=$(get_count 'orderitem')
PRODUCTS_COUNT=$(get_count 'product')
USERS_COUNT=$(get_count '"user"')
AUDIT_COUNT=$(get_count 'order_audit')

cat > "${WORKDIR}/${MANIFEST_FILE}" <<EOF
{
  "backup_version": 1,
  "created_at": "$(date -u +'%Y-%m-%dT%H:%M:%SZ')",
  "hostname": "${HOSTNAME}",
  "commit": "${COMMIT_HASH}",
  "schema_version": ${SCHEMA_VERSION},
  "pg_dump_format": "custom",
  "pg_dump_file": "${PG_DUMP_FILE}",
  "uploads_dir": "${UPLOADS_DIR}",
  "uploads_file_count": ${UPLOAD_FILES},
  "uploads_byte_size": ${UPLOAD_BYTES},
  "table_counts": {
    "orders": ${ORDERS_COUNT},
    "payments": ${PAYMENTS_COUNT},
    "order_items": ${ITEMS_COUNT},
    "products": ${PRODUCTS_COUNT},
    "users": ${USERS_COUNT},
    "audit_rows": ${AUDIT_COUNT}
  },
  "verification": {
    "pg_restore_list_ok": true,
    "tar_test_ok": false,
    "sha256": null
  }
}
EOF

# ---------------------------------------------------------------------------
# 4. Create tar archive (pg_dump + uploads + manifest)
# ---------------------------------------------------------------------------
echo "[5/6] Creating tar archive..."
tar -C "${WORKDIR}" -cf "${WORKDIR}/${ARCHIVE_TAR}" "${PG_DUMP_FILE}" "${UPLOADS_DIR}" "${MANIFEST_FILE}"
echo "       $(ls -lh "${WORKDIR}/${ARCHIVE_TAR}" | awk '{print $5}')"

# Test the tar can be listed
tar -tf "${WORKDIR}/${ARCHIVE_TAR}" >/dev/null
# Update manifest with tar test result
sed -i 's/"tar_test_ok": false/"tar_test_ok": true/' "${WORKDIR}/${MANIFEST_FILE}"
# Re-create tar with updated manifest
tar -C "${WORKDIR}" -cf "${WORKDIR}/${ARCHIVE_TAR}" "${PG_DUMP_FILE}" "${UPLOADS_DIR}" "${MANIFEST_FILE}"

# ---------------------------------------------------------------------------
# 5. Checksum the tar (before encryption)
# ---------------------------------------------------------------------------
TAR_SHA256=$(sha256sum "${WORKDIR}/${ARCHIVE_TAR}" | awk '{print $1}')
echo "       SHA256: ${TAR_SHA256}"

# ---------------------------------------------------------------------------
# 6. Encrypt (age preferred, gpg fallback, openssl last resort)
# ---------------------------------------------------------------------------
echo "[6/6] Encrypting archive..."
ENCRYPTED=false

# age: check for public key file
AGE_PUBKEY="${AGE_PUBKEY:-/etc/pos/backup.age.pub}"
if command -v age >/dev/null 2>&1 && [[ -f "$AGE_PUBKEY" ]]; then
    age -r "$(cat "$AGE_PUBKEY")" -o "${WORKDIR}/${ARCHIVE_ENC}" "${WORKDIR}/${ARCHIVE_TAR}"
    ENCRYPTED=true
    echo "       encrypted with age"
# gpg: check for public key
elif command -v gpg >/dev/null 2>&1 && gpg --list-keys "pos-backup@local" >/dev/null 2>&1; then
    gpg --encrypt --recipient "pos-backup@local" --cipher-algo AES256 --output "${WORKDIR}/${ARCHIVE_ENC}" "${WORKDIR}/${ARCHIVE_TAR}"
    ENCRYPTED=true
    echo "       encrypted with gpg"
# openssl: fallback (unauthenticated, documented)
elif command -v openssl >/dev/null 2>&1; then
    # Use a key derived from a passphrase file that must exist
    OPENSSL_PASS_FILE="${OPENSSL_PASS_FILE:-/etc/pos/backup.openssl.pass}"
    if [[ -f "$OPENSSL_PASS_FILE" ]]; then
        openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt -in "${WORKDIR}/${ARCHIVE_TAR}" -out "${WORKDIR}/${ARCHIVE_ENC}" -pass file:"$OPENSSL_PASS_FILE"
        ENCRYPTED=true
        echo "       encrypted with openssl (fallback, UNAUTHENTICATED)"
    else
        echo "ERROR: No encryption method available. Provide age pubkey, gpg key, or openssl pass file." >&2
        exit 1
    fi
else
    echo "ERROR: No encryption tool available (age/gpg/openssl)" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# 7. Final checksum of encrypted archive
# ---------------------------------------------------------------------------
ENC_SHA256=$(sha256sum "${WORKDIR}/${ARCHIVE_ENC}" | awk '{print $1}')
echo "${ENC_SHA256}  ${ARCHIVE_ENC}" > "${WORKDIR}/${ARCHIVE_SHA}"
echo "       Encrypted SHA256: ${ENC_SHA256}"

# Update manifest with final checksum
sed -i "s/\"sha256\": null/\"sha256\": \"${ENC_SHA256}\"/" "${WORKDIR}/${MANIFEST_FILE}"

# ---------------------------------------------------------------------------
# 8. Move to daily directory (atomic)
# ---------------------------------------------------------------------------
mv "${WORKDIR}/${ARCHIVE_ENC}" "${DAILY_DIR}/"
mv "${WORKDIR}/${ARCHIVE_SHA}" "${DAILY_DIR}/"

# Also write a sidecar manifest (readable without decryption)
cp "${WORKDIR}/${MANIFEST_FILE}" "${DAILY_DIR}/${ARCHIVE_BASE}.manifest.json"

echo ""
echo "=== Backup created successfully ==="
echo "Archive:  ${DAILY_DIR}/${ARCHIVE_ENC}"
echo "Checksum: ${DAILY_DIR}/${ARCHIVE_SHA}"
echo "Manifest: ${DAILY_DIR}/${ARCHIVE_BASE}.manifest.json"
echo ""

# ---------------------------------------------------------------------------
# 9. Prune old daily backups (keep 14, but never delete the newest verified)
# ---------------------------------------------------------------------------
prune_tier() {
    local tier_dir="$1"
    local keep="$2"
    local prefix="pos-backup-${HOSTNAME}-"
    
    # List verified archives (those with .sha256 present and matching)
    mapfile -t verified < <(ls -1t "${tier_dir}"/${prefix}*.tar.enc 2>/dev/null | while read -r f; do
        if [[ -f "${f}.sha256" ]] && sha256sum -c "${f}.sha256" >/dev/null 2>&1; then
            echo "$f"
        fi
    done)
    
    if [[ ${#verified[@]} -le $keep ]]; then
        return 0
    fi
    
    # Keep the newest 'keep' verified archives, delete older ones
    for ((i=keep; i<${#verified[@]}; i++)); do
        old="${verified[i]}"
        echo "Pruning old backup: $(basename "$old")"
        rm -f "$old" "${old}.sha256" "${tier_dir}/$(basename "$old" .tar.enc).manifest.json"
    done
}

echo "Pruning old daily backups (keep 14)..."
prune_tier "$DAILY_DIR" 14

echo "Done."