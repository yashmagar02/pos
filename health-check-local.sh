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

echo "=== TLS ==="
if [[ -f certs/pos.local-bundle.pem && -f certs/pos.local.pem && -f certs/pos.local-key.pem ]]; then
    if openssl x509 -in certs/pos.local.pem -noout 2>/dev/null \
            && diff <(openssl x509 -in certs/pos.local.pem -noout -pubkey) \
                    <(openssl pkey -in certs/pos.local-key.pem -pubout) >/dev/null \
            && grep -q "PRIVATE KEY" certs/pos.local-bundle.pem; then
        pass "HAProxy TLS bundle (certificate matches key)"
    else
        bad "HAProxy TLS bundle is invalid (re-run ./install-local.sh)"
    fi
else
    bad "HAProxy TLS bundle files missing (re-run ./install-local.sh)"
fi
echo ""

echo "=== Print agent ==="
TOKEN="$(read_env PRINT_AGENT_TOKEN)"
if [[ -z "$TOKEN" ]]; then
    warn "PRINT_AGENT_TOKEN not configured (Settings -> Printing)"
else
    if [[ "$("${COMPOSE[@]}" ps --status running --services 2>/dev/null | grep -c '^print-agent$')" == "1" ]]; then
        pass "print-agent container running"
    else
        bad "print-agent container not running"
    fi

    AGENT_ONLINE_COUNT="$("${COMPOSE[@]}" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c \
        "SELECT count(*) FROM print_agent WHERE revoked_at IS NULL AND last_seen_at > now() - interval '60 seconds';" \
        2>/dev/null | tr -d '[:space:]' || true)"
    if [[ "${AGENT_ONLINE_COUNT:-0}" =~ ^[0-9]+$ ]] && (( AGENT_ONLINE_COUNT > 0 )); then
        pass "agent authenticated (heartbeat within 60s)"
    else
        bad "no authenticated agent heartbeat in the last 60s"
    fi

    REPORT="$("${COMPOSE[@]}" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c \
        "SELECT coalesce(last_report::text, '') FROM print_agent WHERE revoked_at IS NULL AND last_seen_at IS NOT NULL ORDER BY last_seen_at DESC LIMIT 1;" \
        2>/dev/null | tr -d '\r' || true)"
    if [[ -n "$REPORT" ]]; then
        PRINTER_STATE="$(python3 - "$REPORT" <<'PY'
import json
import sys

raw = json.loads(sys.argv[1] or "{}")
rows = [r for r in (raw.get("printers") or []) if isinstance(r, dict)]
if raw.get("dry_run"):
    print("dry-run")
    sys.exit(4)
configured = [r for r in rows if "default 127.0.0.1" not in str(r.get("source") or "")]
if not configured:
    print("unconfigured")
    sys.exit(3)
down = [r for r in configured if r.get("reachable") is False]
if down:
    print("down " + ", ".join(f"{r.get('role')} {r.get('host')}:{r.get('port')}" for r in down))
    sys.exit(2)
if all(r.get("reachable") is True for r in configured):
    print("up " + ", ".join(f"{r.get('role')}={r.get('host')}:{r.get('port')}" for r in configured))
    sys.exit(0)
print("unknown")
sys.exit(3)
PY
)" || PRINTER_RC=$?
        case "${PRINTER_RC:-0}" in
            0) pass "printers reachable ($PRINTER_STATE)" ;;
            4) warn "print agent is in dry-run mode; no printer reachability known" ;;
            2) bad "printer unreachable ($PRINTER_STATE)" ;;
            3) warn "printer reachability unknown or no printer configured" ;;
            *) warn "could not read printer report" ;;
        esac
    else
        warn "no printer report received from the agent yet"
    fi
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
