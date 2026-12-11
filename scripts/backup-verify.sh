#!/usr/bin/env bash
# M10.1.1 - verify a POS backup archive.
#
# Normal mode (no key needed):
#   - archive and sidecar exist, sidecar is valid JSON
#   - sidecar describes this archive (payload.file matches the filename)
#   - the .sha256 sidecar matches the encrypted archive
#   - sidecar.payload.sha256 matches the encrypted archive
#   - the encrypted config artifact matches its own .sha256 and sidecar field
#
# --full adds (needs the private key):
#   - decrypt payload, match sidecar.payload.plain_sha256
#   - tar integrity of payload and config
#   - internal MANIFEST.json agrees with the external sidecar
#   - pg_restore --list accepts the dump
#
# NOT a restore. --full proves the archive is intact and the dump is readable;
# the actual restore drill into a scratch database is M10.4 acceptance work.
#
# Usage: ./scripts/backup-verify.sh [--full] [--root DIR] [<archive>|latest]
#   <archive>  absolute or relative path, or a bare filename under DIR/daily
#   latest     newest pos-backup-*.tar.enc under DIR (daily/, weekly/, monthly/)
#
# Env: BACKUP_ROOT, BACKUP_AGE_IDENTITY_FILE, POSTGRES_CONTAINER.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
MANIFEST_TOOL="$SCRIPT_DIR/backup-manifest.py"

BACKUP_ROOT="${BACKUP_ROOT:-$REPO_ROOT/backups}"
AGE_IDENTITY_FILE="${BACKUP_AGE_IDENTITY_FILE:-$BACKUP_ROOT/age-identity.txt}"
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-pos-postgres}"
FULL=false
ROOT="$BACKUP_ROOT"
ARCHIVE_ARG="latest"

fail() { echo "ERROR: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --full) FULL=true; shift ;;
        --root) ROOT="${2:-}"; shift 2 ;;
        --help|-h) sed -n '2,23p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) fail "unknown option: $1" ;;
        *) ARCHIVE_ARG="$1"; shift ;;
    esac
done

PYTHON_BIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON_BIN" ]] || fail "python3/python is required"
[[ -d "$ROOT" ]] || fail "backup root not found: $ROOT"

resolve_archive() {
    if [[ "$ARCHIVE_ARG" == "latest" ]]; then
        local newest
        newest="$(find "$ROOT" -maxdepth 2 -name 'pos-backup-*.tar.enc' -printf '%T@ %p\n' 2>/dev/null \
            | sort -rn | head -1 | sed 's/^[^ ]* //')"
        [[ -n "$newest" ]] || fail "no archives under $ROOT"
        echo "$newest"
    elif [[ -f "$ARCHIVE_ARG" ]]; then
        echo "$ARCHIVE_ARG"
    elif [[ -f "$ROOT/daily/$ARCHIVE_ARG" ]]; then
        echo "$ROOT/daily/$ARCHIVE_ARG"
    elif [[ -f "$ROOT/$ARCHIVE_ARG" ]]; then
        echo "$ROOT/$ARCHIVE_ARG"
    else
        fail "archive not found: $ARCHIVE_ARG"
    fi
}

ARCHIVE="$(resolve_archive)"
ARCHIVE_DIR="$(cd "$(dirname "$ARCHIVE")" && pwd)"
ARCHIVE="$ARCHIVE_DIR/$(basename "$ARCHIVE")"
BASE="$(basename "$ARCHIVE" .tar.enc)"
SIDECAR="$ARCHIVE_DIR/$BASE.manifest.json"
CONFIG_ENC="$ARCHIVE_DIR/$BASE.config.enc"

echo "=== verify $(basename "$ARCHIVE") ==="
[[ -s "$ARCHIVE" ]] || fail "archive is missing or empty: $ARCHIVE"

# 1. Sidecar present and structurally valid
[[ -f "$SIDECAR" ]] || fail "sidecar missing: $SIDECAR"
"$PYTHON_BIN" "$MANIFEST_TOOL" validate --kind sidecar "$SIDECAR" \
    || fail "sidecar is not a valid sidecar manifest: $SIDECAR"
echo "OK  sidecar"

PAYLOAD_FILE="$("$PYTHON_BIN" "$MANIFEST_TOOL" field --file "$SIDECAR" --field payload.file)"
PAYLOAD_SHA="$("$PYTHON_BIN" "$MANIFEST_TOOL" field --file "$SIDECAR" --field payload.sha256)"
[[ "$PAYLOAD_FILE" == "$(basename "$ARCHIVE")" ]] \
    || fail "sidecar describes '$PAYLOAD_FILE', not '$(basename "$ARCHIVE")'"
echo "OK  sidecar describes this archive"

# 2. Checksum of the encrypted payload: .sha256 file and sidecar must agree
sha256_of() { sha256sum "$1" | awk '{print $1}'; }
[[ -f "$ARCHIVE.sha256" ]] || fail "checksum file missing: $ARCHIVE.sha256"
SUM_FILE="$(awk '{print $1; exit}' "$ARCHIVE.sha256")"
ACTUAL="$(sha256_of "$ARCHIVE")"
[[ "$SUM_FILE" == "$ACTUAL" ]] || fail "checksum mismatch: .sha256=$SUM_FILE actual=$ACTUAL"
[[ "$PAYLOAD_SHA" == "$ACTUAL" ]] || fail "checksum mismatch: sidecar=$PAYLOAD_SHA actual=$ACTUAL"
echo "OK  payload sha256 $ACTUAL"

# 3. Encrypted runtime config artifact
[[ -f "$CONFIG_ENC" ]] || fail "encrypted config missing: $CONFIG_ENC"
CONFIG_SHA="$("$PYTHON_BIN" "$MANIFEST_TOOL" field --file "$SIDECAR" --field config.sha256)"
CONFIG_ACTUAL="$(sha256_of "$CONFIG_ENC")"
[[ "$CONFIG_SHA" == "$CONFIG_ACTUAL" ]] || fail "config checksum mismatch: sidecar=$CONFIG_SHA actual=$CONFIG_ACTUAL"
if [[ -f "$CONFIG_ENC.sha256" ]]; then
    [[ "$(awk '{print $1; exit}' "$CONFIG_ENC.sha256")" == "$CONFIG_ACTUAL" ]] \
        || fail "config .sha256 does not match the config artifact"
fi
echo "OK  config artifact sha256"

# 4. Full integrity check (still not a restore)
if [[ "$FULL" == true ]]; then
    WORKDIR="$(mktemp -d -t pos-backup-verify-XXXXXX)"
    trap 'rm -rf "$WORKDIR"' EXIT

    ENCRYPTION="$("$PYTHON_BIN" "$MANIFEST_TOOL" field --file "$SIDECAR" --field payload.encryption)"
    decrypt() {  # decrypt <src> <dst>
        local src="$1" dst="$2"
        case "$ENCRYPTION" in
            age)
                command -v age >/dev/null 2>&1 || fail "--full needs age to decrypt"
                [[ -s "$AGE_IDENTITY_FILE" ]] || fail "age identity missing: $AGE_IDENTITY_FILE"
                age --decrypt --identity "$AGE_IDENTITY_FILE" --output "$dst" "$src" \
                    || fail "age decryption failed (wrong key or corrupt archive)"
                ;;
            gpg)
                command -v gpg >/dev/null 2>&1 || fail "--full needs gpg to decrypt"
                gpg --batch --quiet --yes --output "$dst" --decrypt "$src" \
                    || fail "gpg decryption failed (missing secret key or corrupt archive)"
                ;;
            *) fail "unknown encryption in sidecar: '$ENCRYPTION'" ;;
        esac
    }

    echo "--  decrypting payload"
    decrypt "$ARCHIVE" "$WORKDIR/plain.tar" || fail "payload decryption failed"
    PLAIN_SHA="$(sha256_of "$WORKDIR/plain.tar")"
    EXPECTED_PLAIN="$("$PYTHON_BIN" "$MANIFEST_TOOL" field --file "$SIDECAR" --field payload.plain_sha256)"
    [[ "$PLAIN_SHA" == "$EXPECTED_PLAIN" ]] \
        || fail "decrypted payload sha256 mismatch: expected=$EXPECTED_PLAIN actual=$PLAIN_SHA"
    echo "OK  decrypted payload matches sidecar payload.plain_sha256"

    tar -tf "$WORKDIR/plain.tar" > /dev/null || fail "payload tar is not readable"
    echo "OK  payload tar readable"

    mkdir -p "$WORKDIR/payload"
    tar -C "$WORKDIR/payload" -xf "$WORKDIR/plain.tar" MANIFEST.json pg_dump.custom \
        || fail "payload tar is missing MANIFEST.json or pg_dump.custom"
    "$PYTHON_BIN" "$MANIFEST_TOOL" validate --kind internal "$WORKDIR/payload/MANIFEST.json"
    "$PYTHON_BIN" "$MANIFEST_TOOL" compare \
        --internal "$WORKDIR/payload/MANIFEST.json" --sidecar "$SIDECAR" \
        || fail "internal manifest and sidecar disagree"
    echo "OK  internal manifest matches sidecar"

    docker exec -i "$POSTGRES_CONTAINER" pg_restore --list < "$WORKDIR/payload/pg_dump.custom" > /dev/null \
        || fail "pg_restore --list rejected the dump"
    echo "OK  pg_restore --list accepts the dump"

    echo "--  checking encrypted config"
    decrypt "$CONFIG_ENC" "$WORKDIR/config.tar" || fail "config decryption failed"
    CONFIG_PLAIN="$("$PYTHON_BIN" "$MANIFEST_TOOL" field --file "$SIDECAR" --field config.plain_sha256)"
    [[ "$(sha256_of "$WORKDIR/config.tar")" == "$CONFIG_PLAIN" ]] \
        || fail "decrypted config sha256 mismatch"
    tar -tf "$WORKDIR/config.tar" > /dev/null || fail "config tar is not readable"
    echo "OK  config tar readable and matches sidecar"
else
    echo "SKIP full integrity check (pass --full; needs the private key)"
fi

echo ""
if [[ "$FULL" == true ]]; then
    echo "VERIFICATION PASSED (full integrity; not a restore)"
else
    echo "VERIFICATION PASSED (checksums and sidecar)"
fi
