#!/bin/bash
# Update the local LAN deployment to a validated commit with a pre-migration
# database backup and code-level rollback.
#
# What this script does NOT do:
#   - It never deletes database volumes or customer data.
#   - It does not restore the database automatically. Database migrations are
#     not assumed reversible. Restore is a documented manual step.

set -euo pipefail

cd "$(dirname "$0")"
COMPOSE=(docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml)
BACKUP_DIR="backups"
DEPLOY_RECORD="$BACKUP_DIR/last-deploy.txt"

info() { echo "  $*"; }
fail() { echo "  ERROR: $*" >&2; exit 1; }

echo "=== Updating India POS Local LAN Deployment ==="

[[ -f config.env ]] || fail "config.env not found. Run ./install-local.sh first."

# --- preflight ---------------------------------------------------------------
if [[ -n "$(git status --porcelain)" ]]; then
    fail "working tree has uncommitted changes. Commit or stash them before updating."
fi

read_env() { sed -n "s/^$1=//p" config.env | head -1; }
POSTGRES_USER="$(read_env POSTGRES_USER)"; POSTGRES_USER="${POSTGRES_USER:-pos}"
POSTGRES_DB="$(read_env POSTGRES_DB)"; POSTGRES_DB="${POSTGRES_DB:-pos}"

CURRENT_COMMIT="$(git rev-parse HEAD)"
echo "Current commit: $CURRENT_COMMIT"

git fetch origin --tags

read -r -p "Enter target commit/tag (default: origin/india-pos-development): " TARGET
TARGET="${TARGET:-origin/india-pos-development}"

git rev-parse --verify "$TARGET^{commit}" >/dev/null 2>&1 \
    || fail "'$TARGET' is not a known commit. Fetch the tag first or check the SHA."
TARGET_COMMIT="$(git rev-parse "$TARGET^{commit}")"
echo "Target commit : $TARGET_COMMIT"

if [[ "$CURRENT_COMMIT" == "$TARGET_COMMIT" ]]; then
    info "Already deployed at that commit; nothing to do."
    exit 0
fi

# --- database backup (must succeed) ------------------------------------------
echo ""
echo "Creating database backup..."
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
STAMP="$(date +%F_%H%M%S)"
AGE_PUBKEY="$(read_env AGE_PUBLIC_KEY)"

if [[ -n "$AGE_PUBKEY" ]] && command -v age >/dev/null 2>&1; then
    BACKUP_FILE="$BACKUP_DIR/pos_pre_update_${STAMP}_${CURRENT_COMMIT:0:12}.sql.age"
    if ! "${COMPOSE[@]}" exec -T db pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
            --no-owner --clean --if-exists | age -r "$AGE_PUBKEY" -o "$BACKUP_FILE"; then
        rm -f "$BACKUP_FILE"
        fail "encrypted backup failed; aborting before any migration."
    fi
    info "Encrypted backup: $BACKUP_FILE"
else
    BACKUP_FILE="$BACKUP_DIR/pos_pre_update_${STAMP}_${CURRENT_COMMIT:0:12}.sql"
    if ! "${COMPOSE[@]}" exec -T db pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
            --no-owner --clean --if-exists > "$BACKUP_FILE"; then
        fail "database backup failed; aborting before any migration."
    fi
    chmod 600 "$BACKUP_FILE"
    echo "  WARNING: AGE_PUBLIC_KEY is not set (or age is missing)."
    echo "  WARNING: backup is UNENCRYPTED at $BACKUP_FILE - copy it offsite and delete it here."
fi

# --- deploy ------------------------------------------------------------------
echo ""
info "Checking out $TARGET_COMMIT..."
git checkout --detach "$TARGET_COMMIT" || fail "git checkout failed; code was not changed."

CURL=(curl -sS --resolve pos.local:443:127.0.0.1)
if [[ -f certs/rootCA.pem ]]; then
    CURL+=(--cacert certs/rootCA.pem)
else
    CURL+=(-k)
fi

verify() {
    for i in $(seq 1 10); do
        "${CURL[@]}" https://pos.local/api/health 2>/dev/null | grep -q '"status":"ok"' && return 0
        sleep 3
    done
    return 1
}

MIGRATION_ATTEMPTED=0
MIGRATION_COMPLETED=0

recovery_notes() {
    echo ""
    echo "Recovery procedure"
    echo "------------------"
    echo "1. Code has been returned to: $CURRENT_COMMIT"
    if [[ $MIGRATION_COMPLETED -eq 1 ]]; then
        echo "2. Database migrations COMPLETED for $TARGET_COMMIT. They are NOT"
        echo "   automatically reverted. The old code may not run on this schema."
    elif [[ $MIGRATION_ATTEMPTED -eq 1 ]]; then
        echo "2. Migration execution was interrupted. The database MAY have been"
        echo "   partially changed and is NOT automatically reverted."
    else
        echo "2. No migration was started; the database is unchanged."
    fi
    echo "3. Pre-update backup (kept): $BACKUP_FILE"
    echo "   If the database must be restored:"
    echo "   - Encrypted:"
    echo "       age -d -i /path/to/offsite-age-key.txt $BACKUP_FILE | \\"
    echo "       ${COMPOSE[*]} exec -T db psql -U $POSTGRES_USER -d $POSTGRES_DB"
    echo "   - Plain SQL:"
    echo "       ${COMPOSE[*]} exec -T db psql -U $POSTGRES_USER -d $POSTGRES_DB < $BACKUP_FILE"
    echo "   Restoring replaces current data. Take a fresh backup first if the"
    echo "   database changed after this backup."
    echo "4. Keep the offsite private key off this server. The public key in"
    echo "   config.env cannot decrypt backups."
}

abort_after_checkout() {
    local stage="$1"
    echo ""
    echo "=== Update FAILED ==="
    echo "Failed stage: $stage"
    echo "Rolling code back to $CURRENT_COMMIT (database is NOT rolled back automatically)."
    git checkout --detach "$CURRENT_COMMIT" \
        || echo "WARN: code checkout back to $CURRENT_COMMIT failed; inspect the working tree."
    "${COMPOSE[@]}" build \
        || echo "WARN: rebuilding the previous commit's images failed; services may be stale."
    "${COMPOSE[@]}" up -d \
        || echo "WARN: starting services on the previous commit failed."
    if verify; then
        echo "Code rollback successful. Services healthy on $CURRENT_COMMIT."
    else
        echo "Code rollback did not restore health. Manual intervention required."
    fi
    recovery_notes
    exit 1
}

info "Building images..."
"${COMPOSE[@]}" build --pull || abort_after_checkout "image build"

info "Starting database and cache..."
"${COMPOSE[@]}" up -d db redis || abort_after_checkout "database/cache startup"

POSTGRES_USER="$(read_env POSTGRES_USER)"; POSTGRES_USER="${POSTGRES_USER:-pos}"
POSTGRES_DB="$(read_env POSTGRES_DB)"; POSTGRES_DB="${POSTGRES_DB:-pos}"
for _ in $(seq 1 30); do
    "${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1 && break
    sleep 2
done
"${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null \
    || abort_after_checkout "database readiness (migrations NOT started)"

info "Running migrations..."
MIGRATION_ATTEMPTED=1
if ! "${COMPOSE[@]}" run --rm --no-deps back python -m app.migrate; then
    abort_after_checkout "migration execution"
fi
MIGRATION_COMPLETED=1

info "Starting services..."
"${COMPOSE[@]}" up -d || abort_after_checkout "service startup"

if verify; then
    {
        echo "timestamp=$(date -Is)"
        echo "previous_commit=$CURRENT_COMMIT"
        echo "deployed_commit=$TARGET_COMMIT"
        echo "database_migrated=$MIGRATION_COMPLETED"
        echo "backup=$BACKUP_FILE"
    } > "$DEPLOY_RECORD"
    echo ""
    echo "=== Update Complete ==="
    echo "Previous : $CURRENT_COMMIT"
    echo "Deployed : $TARGET_COMMIT"
    echo "Backup   : $BACKUP_FILE"
    echo "Record   : $DEPLOY_RECORD"
    exit 0
fi

abort_after_checkout "final health verification"
