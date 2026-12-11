#!/usr/bin/env bash
# Reset tenant 1 demo data (remove existing orders and reservations) and re-seed.
#
# Safety guard (M10.1.1): a destructive reset is only allowed after a fresh
# backup has been created AND verified. If backup creation, encryption, the
# verification key or the verification itself fails, the script exits non-zero
# and nothing is deleted. There is no bypass flag.
#
# Manual (from repo root on the server, e.g. amvara9):
#   cd /development/pos && ./scripts/reset-demo-data-on-server.sh
# Or via SSH:
#   ssh amvara9 "cd /development/pos && ./scripts/reset-demo-data-on-server.sh"
#
# Daily cron (UTC) — see docs/0001-ci-cd-amvara9.md:
#   0 4 * * * cd /development/pos && ./scripts/reset-demo-data-on-server.sh >>/var/log/pos-demo-reset.log 2>&1
#
# Requires: config.env, running containers, and a backup encryption key
# (BACKUP_AGE_RECIPIENT_FILE for creation, BACKUP_AGE_IDENTITY_FILE or a gpg
# secret key for verification). See docs/architecture/india-pos/M10_BACKUP_DR.md.

set -euo pipefail
cd "$(dirname "$0")/.."
REPO_ROOT="$PWD"

PYTHON_BIN="$(command -v python3 || command -v python || true)"
if [ -z "$PYTHON_BIN" ]; then
    echo "ERROR: python3/python is required to read the backup result file" >&2
    exit 1
fi

RESULT_FILE="$(mktemp "${TMPDIR:-/tmp}/pos-reset-guard-XXXXXX")"
trap 'rm -f "$RESULT_FILE"' EXIT

echo "[guard] creating pre-reset backup"
./scripts/backup-create.sh --result-file "$RESULT_FILE"

ARCHIVE="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["archive"])' "$RESULT_FILE")"
if [ -z "$ARCHIVE" ]; then
    echo "ERROR: backup did not report an archive; refusing to reset" >&2
    exit 1
fi

echo "[guard] verifying $ARCHIVE"
# Normal verification (checksums + sidecar + config artifact) always runs and
# needs no private key, so the guard works with the operator-held key model.
# BACKUP_GUARD_FULL=1 additionally decrypts; only usable where the key is
# mounted for the job (see M10_BACKUP_DR.md § 5.1).
VERIFY_ARGS=()
if [ "${BACKUP_GUARD_FULL:-0}" = "1" ]; then
    VERIFY_ARGS+=(--full)
fi
./scripts/backup-verify.sh "${VERIFY_ARGS[@]}" "$ARCHIVE"

echo "[guard] backup verified; resetting demo data for tenant 1"
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.prod.yml exec -T back python -m app.seeds.reset_demo_data
echo "Done."
