#!/bin/bash
# Start the local LAN deployment (idempotent; safe to re-run).

set -euo pipefail

cd "$(dirname "$0")"
COMPOSE=(docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml)

info() { echo "  $*"; }
fail() { echo "  ERROR: $*" >&2; exit 1; }

echo "=== Starting India POS Local LAN Deployment ==="

[[ -f config.env ]] || fail "config.env not found. Run ./install-local.sh first."
[[ -f certs/pos.local.pem && -f certs/pos.local-key.pem ]] \
    || fail "TLS certificates missing. Run ./install-local.sh first."

read_env() { sed -n "s/^$1=//p" config.env | head -1; }

info "Starting database and cache..."
"${COMPOSE[@]}" up -d db redis

POSTGRES_USER="$(read_env POSTGRES_USER)"; POSTGRES_USER="${POSTGRES_USER:-pos}"
POSTGRES_DB="$(read_env POSTGRES_DB)"; POSTGRES_DB="${POSTGRES_DB:-pos}"

for _ in $(seq 1 30); do
    "${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1 && break
    sleep 2
done
"${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null \
    || fail "PostgreSQL not ready. Check: ${COMPOSE[*]} logs db"

info "Applying migrations..."
"${COMPOSE[@]}" run --rm --no-deps back python -m app.migrate

info "Starting services..."
"${COMPOSE[@]}" up -d

CURL=(curl -sS --resolve pos.local:443:127.0.0.1)
if [[ -f certs/rootCA.pem ]]; then
    CURL+=(--cacert certs/rootCA.pem)
else
    CURL+=(-k)
fi

info "Verifying services..."
for i in $(seq 1 10); do
    if "${CURL[@]}" https://pos.local/api/health 2>/dev/null | grep -q '"status":"ok"'; then
        info "OK  API healthy"
        break
    fi
    [[ $i -eq 10 ]] && fail "API health check failed. Check: ${COMPOSE[*]} logs back"
    sleep 3
done

if [[ "$("${CURL[@]}" -o /dev/null -w '%{http_code}' https://pos.local/ 2>/dev/null)" == "200" ]]; then
    info "OK  Frontend"
else
    fail "Frontend check failed. Check: ${COMPOSE[*]} logs front"
fi

info "OK  Database"
echo ""
echo "=== India POS is running: https://pos.local ==="
echo "Logs: ${COMPOSE[*]} logs -f"
