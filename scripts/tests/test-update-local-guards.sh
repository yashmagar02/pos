#!/bin/bash
# Failure-path checks for update-local.sh (no Docker, no database needed).
#
# Each case injects one failing stage via fake git/docker/curl on PATH and
# asserts that code rollback is attempted and the recovery message says whether
# a migration may have changed the database.
#
# Run from the repo root: bash scripts/tests/test-update-local-guards.sh

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

CURRENT_COMMIT="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
TARGET_COMMIT="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
CALL_LOG="$TMP/calls.log"
export CALL_LOG CURRENT_COMMIT TARGET_COMMIT

mkdir -p "$TMP/repo/certs" "$TMP/repo/back/uploads" "$TMP/bin"
cp "$REPO_ROOT/update-local.sh" "$TMP/repo/update-local.sh"
printf 'POSTGRES_USER=pos\nPOSTGRES_DB=pos\n' > "$TMP/repo/config.env"
: > "$TMP/repo/certs/rootCA.pem"

cat > "$TMP/bin/git" <<'GIT'
#!/bin/bash
echo "git $*" >> "$CALL_LOG"
case "$*" in
  "status --porcelain") exit 0 ;;
  "rev-parse HEAD") echo "$CURRENT_COMMIT" ;;
  "fetch origin --tags") exit 0 ;;
  "rev-parse --verify"*) exit 0 ;;
  "rev-parse "*) echo "$TARGET_COMMIT" ;;
  *) exit 0 ;;
esac
GIT

cat > "$TMP/bin/docker" <<'DOCKER'
#!/bin/bash
args="$*"
case "$args" in
  *"exec -T db pg_isready"*)
    [[ "${FAIL_AT:-}" == "dbready" ]] && exit 1
    exit 0 ;;
  *"exec -T db pg_dump"*)
    echo "-- fake database dump"
    exit 0 ;;
  *"build"*)
    [[ "${FAIL_AT:-}" == "build" ]] && exit 1
    exit 0 ;;
  *"run --rm --no-deps back python -m app.migrate"*)
    [[ "${FAIL_AT:-}" == "migrate" ]] && exit 1
    exit 0 ;;
  *"up -d db redis"*)
    [[ "${FAIL_AT:-}" == "dbup" ]] && exit 1
    exit 0 ;;
  *"up -d"*)
    [[ "${FAIL_AT:-}" == "up" ]] && exit 1
    exit 0 ;;
  *) exit 0 ;;
esac
DOCKER

cat > "$TMP/bin/curl" <<'CURL'
#!/bin/bash
[[ "${CURL_OK:-0}" == "1" ]] && { echo '{"status":"ok"}'; exit 0; }
exit 7
CURL

cat > "$TMP/bin/sleep" <<'SLEEP'
#!/bin/bash
exit 0
SLEEP

chmod +x "$TMP/bin/"*

FAILURES=0
check() {
    local name="$1" file="$2" pattern="$3"
    if grep -qF -- "$pattern" "$file"; then
        echo "  ok   $name"
    else
        echo "  FAIL $name (missing: $pattern)"
        FAILURES=$((FAILURES + 1))
    fi
}

run_case() {
    local name="$1" fail_at="$2" curl_ok="$3" expected_exit="$4"
    : > "$CALL_LOG"
    FAIL_AT="$fail_at" CURL_OK="$curl_ok" PATH="$TMP/bin:$PATH" \
        bash "$TMP/repo/update-local.sh" <<< "origin/india-pos-development" \
        > "$TMP/out.log" 2>&1
    local code=$?
    if [[ $code -ne $expected_exit ]]; then
        echo "  FAIL $name (exit $code, expected $expected_exit)"
        cat "$TMP/out.log"
        FAILURES=$((FAILURES + 1))
    else
        echo "  ok   $name (exit $code)"
    fi
}

echo "=== update-local.sh failure-path checks ==="

run_case "image build failure" build 0 1
check "build failure" "$TMP/out.log" "Failed stage: image build"
check "build failure rollback" "$TMP/out.log" "Rolling code back to $CURRENT_COMMIT"
check "build failure database unchanged" "$TMP/out.log" "No migration was started"
check "build failure checkout" "$CALL_LOG" "git checkout --detach $CURRENT_COMMIT"

run_case "database not ready" dbready 0 1
check "db readiness stage" "$TMP/out.log" "Failed stage: database readiness (migrations NOT started)"
check "db readiness database unchanged" "$TMP/out.log" "No migration was started"
check "db readiness rollback" "$CALL_LOG" "git checkout --detach $CURRENT_COMMIT"

run_case "migration failure" migrate 0 1
check "migration stage" "$TMP/out.log" "Failed stage: migration execution"
check "migration may be partial" "$TMP/out.log" "MAY have been"
check "migration backup preserved" "$TMP/out.log" "Pre-update backup (kept):"
check "migration rollback" "$CALL_LOG" "git checkout --detach $CURRENT_COMMIT"

run_case "service startup failure" up 0 1
check "startup stage" "$TMP/out.log" "Failed stage: service startup"
check "startup database migrated" "$TMP/out.log" "Database migrations COMPLETED"
check "startup rollback" "$CALL_LOG" "git checkout --detach $CURRENT_COMMIT"

run_case "health failure" "" 0 1
check "health stage" "$TMP/out.log" "Failed stage: final health verification"
check "health database migrated" "$TMP/out.log" "Database migrations COMPLETED"

run_case "successful update" "" 1 0
check "success message" "$TMP/out.log" "=== Update Complete ==="

echo ""
if [[ $FAILURES -eq 0 ]]; then
    echo "All update guards passed."
    exit 0
fi
echo "$FAILURES check(s) failed."
exit 1
