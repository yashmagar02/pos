#!/bin/bash
# Health check and diagnostics for the local LAN deployment.
# Exits non-zero when any critical check fails.

set -euo pipefail

cd "$(dirname "$0")"
COMPOSE=(docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml)
HEALTH_FAILED=0

pass()  { echo "  OK   $*"; }
warn()  { echo "  WARN $*"; }
bad()   { echo "  FAIL $*"; HEALTH_FAILED=1; }

read_env() { sed -n "s/^$1=//p" config.env | head -1; }

echo "=== India POS Local LAN Health Check ==="
echo "Time: $(date)"
echo ""

echo "=== Service Status ==="
"${COMPOSE[@]}" ps --format "table {{.Name}}\t{{.Status}}\t{{.Ports}}"
echo ""

CURL=(curl -sS --resolve pos.local:443:127.0.0.1)
if [[ -f certs/rootCA.pem ]]; then
    CURL+=(--cacert certs/rootCA.pem)
else
    CURL+=(-k)
    warn "certs/rootCA.pem missing; TLS verification skipped for checks."
fi

echo "=== API ==="
HEALTH="$("${CURL[@]}" https://pos.local/api/health 2>/dev/null || echo '{"status":"unreachable"}')"
echo "$HEALTH" | python3 -m json.tool 2>/dev/null || echo "$HEALTH"
if echo "$HEALTH" | grep -q '"status":"ok"'; then pass "API health"; else bad "API health"; fi
echo ""

echo "=== Frontend ==="
if [[ "$("${CURL[@]}" -o /dev/null -w '%{http_code}' https://pos.local/ 2>/dev/null)" == "200" ]]; then
    pass "Frontend HTTP 200"
else
    bad "Frontend HTTP status"
fi
echo ""

echo "=== Database ==="
POSTGRES_USER="$(read_env POSTGRES_USER)"; POSTGRES_USER="${POSTGRES_USER:-pos}"
POSTGRES_DB="$(read_env POSTGRES_DB)"; POSTGRES_DB="${POSTGRES_DB:-pos}"
if "${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
    pass "PostgreSQL accepting connections"
else
    bad "PostgreSQL not ready"
fi
CONN_COUNT="$("${COMPOSE[@]}" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -c \
    "SELECT count(*) FROM pg_stat_activity WHERE state = 'active';" 2>/dev/null | tr -d ' ' || true)"
DB_SIZE="$("${COMPOSE[@]}" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -c \
    "SELECT pg_size_pretty(pg_database_size(current_database()));" 2>/dev/null | tr -d ' ' || true)"
echo "  Active connections: ${CONN_COUNT:-N/A}"
echo "  Database size     : ${DB_SIZE:-N/A}"
echo ""

echo "=== Redis ==="
if [[ "$("${COMPOSE[@]}" exec -T redis redis-cli ping 2>/dev/null | tr -d '\r')" == "PONG" ]]; then
    pass "Redis ping"
else
    bad "Redis ping"
fi
echo ""

echo "=== Port exposure ==="
LAN_80="$("${COMPOSE[@]}" port haproxy 80 2>/dev/null || true)"
LAN_443="$("${COMPOSE[@]}" port haproxy 443 2>/dev/null || true)"
echo "  HAProxy 80 : ${LAN_80:-not published}"
echo "  HAProxy 443: ${LAN_443:-not published}"
if [[ -n "$LAN_443" ]]; then pass "HAProxy publishes 443"; else bad "HAProxy does not publish 443"; fi
if [[ -z "$("${COMPOSE[@]}" port db 5432 2>/dev/null || true)" ]]; then
    pass "PostgreSQL not published"
else
    bad "PostgreSQL is published outside Docker"
fi
if [[ -z "$("${COMPOSE[@]}" port redis 6379 2>/dev/null || true)" ]]; then
    pass "Redis not published"
else
    bad "Redis is published outside Docker"
fi
echo ""

echo "=== Print agent ==="
TOKEN="$(read_env PRINT_AGENT_TOKEN)"
if [[ -z "$TOKEN" ]]; then
    warn "PRINT_AGENT_TOKEN not configured (Settings -> Printing)"
elif [[ "$("${COMPOSE[@]}" ps --status running --services 2>/dev/null | grep -c '^print-agent$')" == "1" ]]; then
    pass "print-agent container running"
else
    bad "print-agent container not running"
fi
echo ""

echo "=== System resources ==="
df -h / | awk 'NR==2 {print "  Disk  : " $3 " / " $2 " (" $5 " used)"}'
free -h | awk 'NR==2 {print "  Memory: " $3 " / " $2}'
echo ""

echo "=== Summary ==="
if [[ $HEALTH_FAILED -eq 0 ]]; then
    echo "All critical checks passed."
    exit 0
fi
echo "One or more critical checks failed."
exit 1
