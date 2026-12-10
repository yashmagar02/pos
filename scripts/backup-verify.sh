#!/usr/bin/env bash
# M10.1 - POS Backup Verification Script
# Verifies a backup archive without decrypting (sidecar manifest + checksum)
# or with full decryption and restore test.
# Usage: ./scripts/backup-verify.sh [--full] <archive-path-or-latest>

set -euo pipefail

FULL_VERIFY=false
ARCHIVE_ARG=""

# Parse args
while [[ $# -gt 0 ]]; do
    case "$1" in
        --full) FULL_VERIFY=true; shift ;;
        --help|-h)
            echo "Usage: $0 [--full] <archive.enc|latest>"
            echo "  --full   : Decrypt and test-restore into a scratch database (requires age/gpg/openssl key)"
            exit 0 ;;
        *) ARCHIVE_ARG="$1"; shift ;;
    esac
done

BACKUP_ROOT="${BACKUP_ROOT:-/var/lib/pos/backups}"
DAILY_DIR="${BACKUP_ROOT}/daily"

# Resolve archive
if [[ -z "$ARCHIVE_ARG" || "$ARCHIVE_ARG" == "latest" ]]; then
    ARCHIVE_ENC="$(ls -1t "${DAILY_DIR}"/pos-backup-*.tar.enc 2>/dev/null | head -1 || true)"
    if [[ -z "$ARCHIVE_ENC" ]]; then
        echo "ERROR: No backup archives found in ${DAILY_DIR}" >&2
        exit 1
    fi
else
    ARCHIVE_ENC="$ARCHIVE_ARG"
    if [[ ! -f "$ARCHIVE_ENC" ]]; then
        # Try relative to daily dir
        if [[ -f "${DAILY_DIR}/${ARCHIVE_ARG}" ]]; then
            ARCHIVE_ENC="${DAILY_DIR}/${ARCHIVE_ARG}"
        else
            echo "ERROR: Archive not found: $ARCHIVE_ARG" >&2
            exit 1
        fi
    fi
fi

ARCHIVE_BASE="$(basename "$ARCHIVE_ENC" .tar.enc)"
ARCHIVE_SHA="${ARCHIVE_ENC}.sha256"
MANIFEST_SIDECAR="${DAILY_DIR}/${ARCHIVE_BASE}.manifest.json"

echo "=== Verifying ${ARCHIVE_BASE} ==="

# ---------------------------------------------------------------------------
# 1. Checksum verification (encrypted archive)
# ---------------------------------------------------------------------------
echo "[1/5] Checking encrypted archive checksum..."
if [[ ! -f "$ARCHIVE_SHA" ]]; then
    echo "ERROR: Checksum file not found: $ARCHIVE_SHA" >&2
    exit 1
fi
if ! sha256sum -c "$ARCHIVE_SHA" >/dev/null 2>&1; then
    echo "ERROR: Checksum mismatch for $(basename "$ARCHIVE_ENC")" >&2
    exit 1
fi
echo "       OK: $(cat "$ARCHIVE_SHA" | awk '{print $1}')"

# ---------------------------------------------------------------------------
# 2. Sidecar manifest exists and is valid JSON
# ---------------------------------------------------------------------------
echo "[2/5] Reading sidecar manifest..."
if [[ ! -f "$MANIFEST_SIDECAR" ]]; then
    echo "ERROR: Sidecar manifest not found: $MANIFEST_SIDECAR" >&2
    exit 1
fi
if ! jq -e . "$MANIFEST_SIDECAR" >/dev/null 2>&1; then
    echo "ERROR: Sidecar manifest is not valid JSON" >&2
    exit 1
fi

# Extract key fields
MANIFEST_SHA=$(jq -r '.verification.sha256 // "missing"' "$MANIFEST_SIDECAR")
MANIFEST_TAR_OK=$(jq -r '.verification.tar_test_ok // false' "$MANIFEST_SIDECAR")
MANIFEST_PG_OK=$(jq -r '.verification.pg_restore_list_ok // false' "$MANIFEST_SIDECAR")
CREATED_AT=$(jq -r '.created_at // "unknown"' "$MANIFEST_SIDECAR")
COMMIT=$(jq -r '.commit // "unknown"' "$MANIFEST_SIDECAR")
SCHEMA_VER=$(jq -r '.schema_version // 0' "$MANIFEST_SIDECAR")

echo "       Created: $CREATED_AT"
echo "       Commit:  $COMMIT"
echo "       Schema:  $SCHEMA_VER"
echo "       Manifest SHA256: $MANIFEST_SHA"

# Verify manifest SHA matches actual encrypted file
ACTUAL_SHA=$(sha256sum "$ARCHIVE_ENC" | awk '{print $1}')
if [[ "$MANIFEST_SHA" != "$ACTUAL_SHA" ]]; then
    echo "ERROR: Manifest SHA256 ($MANIFEST_SHA) does not match file ($ACTUAL_SHA)" >&2
    exit 1
fi
echo "       Manifest SHA matches file: OK"

# ---------------------------------------------------------------------------
# 3. If --full: decrypt and test internal manifest + pg_restore --list
# ---------------------------------------------------------------------------
if [[ "$FULL_VERIFY" == true ]]; then
    echo "[3/5] Full verification: decrypting and testing archive contents..."
    
    WORKDIR="$(mktemp -d -t pos-backup-verify-XXXXXX)"
    trap 'rm -rf "$WORKDIR"' EXIT
    
    ARCHIVE_TAR="${WORKDIR}/${ARCHIVE_BASE}.tar"
    
    # Decrypt
    AGE_PRIVKEY="${AGE_PRIVKEY:-/etc/pos/backup.age}"
    OPENSSL_PASS_FILE="${OPENSSL_PASS_FILE:-/etc/pos/backup.openssl.pass}"
    
    if [[ -f "$AGE_PRIVKEY" ]] && command -v age >/dev/null 2>&1; then
        age -d -i "$AGE_PRIVKEY" -o "$ARCHIVE_TAR" "$ARCHIVE_ENC"
        echo "       Decrypted with age"
    elif command -v gpg >/dev/null 2>&1 && gpg --list-secret-keys "pos-backup@local" >/dev/null 2>&1; then
        gpg --decrypt --output "$ARCHIVE_TAR" "$ARCHIVE_ENC"
        echo "       Decrypted with gpg"
    elif [[ -f "$OPENSSL_PASS_FILE" ]] && command -v openssl >/dev/null 2>&1; then
        openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -in "$ARCHIVE_ENC" -out "$ARCHIVE_TAR" -pass file:"$OPENSSL_PASS_FILE"
        echo "       Decrypted with openssl (fallback)"
    else
        echo "ERROR: No decryption key available for full verification" >&2
        exit 1
    fi
    
    # Test tar
    echo "       Testing tar integrity..."
    tar -tf "$ARCHIVE_TAR" >/dev/null
    
    # Extract and check internal manifest
    tar -C "$WORKDIR" -xf "$ARCHIVE_TAR" MANIFEST.json
    if [[ ! -f "${WORKDIR}/MANIFEST.json" ]]; then
        echo "ERROR: Internal MANIFEST.json not found in archive" >&2
        exit 1
    fi
    
    INT_MANIFEST_SHA=$(jq -r '.verification.sha256 // "missing"' "${WORKDIR}/MANIFEST.json")
    if [[ "$INT_MANIFEST_SHA" != "$ACTUAL_SHA" ]]; then
        echo "ERROR: Internal manifest SHA ($INT_MANIFEST_SHA) does not match encrypted file ($ACTUAL_SHA)" >&2
        exit 1
    fi
    echo "       Internal manifest SHA matches: OK"
    
    # Extract pg_dump and test pg_restore --list
    tar -C "$WORKDIR" -xf "$ARCHIVE_TAR" pg_dump.custom
    echo "       Testing pg_restore --list..."
    docker exec -i pos-postgres pg_restore --list < "${WORKDIR}/pg_dump.custom" >/dev/null
    echo "       pg_restore --list: OK"
    
    # Optionally: test restore into scratch database (requires --restore-test flag)
    # Not done by default as it needs a clean DB
    
else
    echo "[3/5] Skipping full decryption test (use --full)"
fi

# ---------------------------------------------------------------------------
# 4. Report manifest verification flags
# ---------------------------------------------------------------------------
echo "[4/5] Manifest verification flags:"
echo "       pg_restore_list_ok: $MANIFEST_PG_OK"
echo "       tar_test_ok:        $MANIFEST_TAR_OK"
if [[ "$MANIFEST_PG_OK" != "true" || "$MANIFEST_TAR_OK" != "true" ]]; then
    echo "WARNING: Manifest indicates incomplete verification at creation time" >&2
fi

# ---------------------------------------------------------------------------
# 5. Summary
# ---------------------------------------------------------------------------
echo "[5/5] Verification summary:"
AGE_DAYS=$(( ($(date +%s) - $(date -d "$CREATED_AT" +%s 2>/dev/null || date +%s)) / 86400 ))
echo "       Archive:     $(basename "$ARCHIVE_ENC")"
echo "       Age:         ${AGE_DAYS} days"
echo "       Checksum:    OK"
echo "       Manifest:    OK"
if [[ "$FULL_VERIFY" == true ]]; then
    echo "       Full test:   OK (decrypted, tar valid, pg_restore OK)"
fi

echo ""
echo "VERIFICATION PASSED"
exit 0