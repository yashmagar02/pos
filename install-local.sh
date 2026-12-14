#!/bin/bash
# India POS - one-time local LAN installation for a single restaurant.
#
# Tested target: Ubuntu 24.04 LTS, Docker Engine + Compose v2, mkcert.
# Run from the repository root:
#   git clone https://github.com/yashmagar02/pos.git /opt/pos
#   cd /opt/pos && sudo ./install-local.sh
#
# The installer is idempotent for config and certificates: re-running it keeps
# an existing config.env and existing certificate pair.

set -euo pipefail

cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"
# Installation target. Pin a release tag or commit SHA for production installs:
#   POS_INSTALL_REF=v1.0.0-india ./install-local.sh
POS_INSTALL_REF="${POS_INSTALL_REF:-origin/india-pos-development}"

COMPOSE=(docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml)

info() { echo "  $*"; }
fail() { echo "  ERROR: $*" >&2; exit 1; }

echo "=== India POS Local LAN Installation ==="
echo ""

# -----------------------------------------------------------------------------
# 1. Prerequisites
# -----------------------------------------------------------------------------
echo "[1/7] Checking system requirements..."
if [[ $EUID -ne 0 ]]; then
    fail "run with sudo: sudo ./install-local.sh"
fi

if ! grep -q "Ubuntu 24.04" /etc/os-release 2>/dev/null; then
    info "WARNING: this script is tested on Ubuntu 24.04 LTS only."
    info "Detected: $(grep PRETTY_NAME /etc/os-release | cut -d= -f2 | tr -d '"')"
    read -r -p "  Continue anyway? (y/N): " REPLY
    [[ $REPLY =~ ^[Yy]$ ]] || exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
    info "Installing Docker Engine..."
    curl -fsSL https://get.docker.com | sh
    # Allow the invoking (non-root) user to run compose without sudo later.
    usermod -aG docker "${SUDO_USER:-$USER}" || true
    info "Added ${SUDO_USER:-$USER} to the docker group; log out and back in for it to apply."
else
    info "Docker: $(docker --version)"
fi

if ! docker compose version >/dev/null 2>&1; then
    info "Installing Docker Compose plugin..."
    apt-get update && apt-get install -y docker-compose-plugin
else
    info "Compose: $(docker compose version)"
fi

if ! command -v python3 >/dev/null 2>&1; then
    info "Installing python3 (used for secret generation)..."
    apt-get update && apt-get install -y python3
fi

if ! command -v curl >/dev/null 2>&1; then
    apt-get update && apt-get install -y curl
fi

if ! command -v age >/dev/null 2>&1; then
    info "Installing age (encrypted backups)..."
    apt-get update && apt-get install -y age
fi

if ! command -v mkcert >/dev/null 2>&1; then
    info "Installing mkcert..."
    case "$(uname -m)" in
        x86_64) MKCERT_URL="https://dl.filippo.io/mkcert/latest?for=linux/amd64" ;;
        aarch64) MKCERT_URL="https://dl.filippo.io/mkcert/latest?for=linux/arm64" ;;
        *) fail "unsupported architecture $(uname -m); install mkcert manually" ;;
    esac
    curl -JLO "$MKCERT_URL"
    install mkcert-v*-linux-* /usr/local/bin/mkcert
    rm -f mkcert-v*-linux-*
else
    info "mkcert: $(mkcert -version 2>&1 | head -1)"
fi

# -----------------------------------------------------------------------------
# 2. Pin the installation target
# -----------------------------------------------------------------------------
echo ""
echo "[2/7] Selecting installation target..."
if [[ -d .git ]]; then
    git fetch origin --tags
    if ! git rev-parse --verify "$POS_INSTALL_REF^{commit}" >/dev/null 2>&1; then
        fail "unknown install target '$POS_INSTALL_REF'. Use a tag or commit present on origin."
    fi
    if ! git show-ref --verify --quiet "refs/tags/$POS_INSTALL_REF" \
            && [[ ! "$POS_INSTALL_REF" =~ ^[0-9a-f]{7,40}$ ]]; then
        info "WARNING: installing a moving ref ($POS_INSTALL_REF)."
        info "WARNING: set POS_INSTALL_REF to a release tag or commit SHA for production."
    fi
    info "Checking out $POS_INSTALL_REF"
    git checkout --detach "$POS_INSTALL_REF"
    info "Installed commit: $(git rev-parse HEAD)"
    # Root checkout can leave root-owned files; hand the tree back to the operator
    # so later non-root lifecycle scripts (docker group) can run git and compose.
    if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
        chown -R "$SUDO_USER" "$PROJECT_DIR"
    fi
else
    info "Not a git checkout; using files in $PROJECT_DIR as-is."
fi

# -----------------------------------------------------------------------------
# 3. Configuration and secrets
# -----------------------------------------------------------------------------
echo ""
echo "[3/7] Configuring environment..."
if [[ ! -f config.env ]]; then
    python3 back/scripts/generate_local_config.py \
        --template config.env.local.example --output config.env
else
    info "config.env already exists; keeping it."
fi
chmod 600 config.env
# The backend container runs as DOCKER_UID/DOCKER_GID; it must read config.env
# and write uploaded files. Root keeps the directory ownership.
DOCKER_UID="$(sed -n 's/^DOCKER_UID=//p' config.env | head -1)"; DOCKER_UID="${DOCKER_UID:-1000}"
DOCKER_GID="$(sed -n 's/^DOCKER_GID=//p' config.env | head -1)"; DOCKER_GID="${DOCKER_GID:-1000}"
chown "$DOCKER_UID:$DOCKER_GID" config.env
mkdir -p back/uploads
chown -R "$DOCKER_UID:$DOCKER_GID" back/uploads
# Host backup directory, mounted read-only into the API container as /backups.
# Policy (M10.1.2, scripts/backup-permissions.sh): operator-owned, group = the
# backend GID, dirs 2750, artifacts 0640. The API can read and never write.
source scripts/backup-permissions.sh
mkdir -p backups/daily
BACKUP_GROUP_GID="$DOCKER_GID"
if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
    chown "$SUDO_USER:$DOCKER_GID" backups backups/daily
fi
backup_apply_dir_policy backups backups/daily \
    || fail "could not apply backup directory permissions"

# Refuse placeholder secrets: PRODUCTION=true means the app would not boot anyway.
if grep -q '^SECRET_KEY=CHANGE_THIS' config.env || grep -q '^POSTGRES_PASSWORD=CHANGE_THIS' config.env; then
    fail "config.env still contains placeholder secrets. Delete it and re-run the installer."
fi
if ! grep -q '^AGE_PUBLIC_KEY=age1' config.env; then
    info "WARN: AGE_PUBLIC_KEY is not set in config.env; encrypted backups will refuse to run until it is."
fi

read_env() { sed -n "s/^$1=//p" config.env | head -1; }

info "IMPORTANT: edit config.env after installation for printers and SMTP."
info "  (Do not put secrets in shell history; use: sudoedit config.env)"

# -----------------------------------------------------------------------------
# 4. TLS certificate
# -----------------------------------------------------------------------------
echo ""
echo "[4/7] Setting up local TLS certificates..."
mkdir -p certs
chmod 700 certs

LAN_IP="$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}')"
[[ -n "$LAN_IP" ]] || fail "could not detect the LAN IP; connect the server to the restaurant LAN first"
info "Server LAN IP: $LAN_IP"

CERT_FILE="certs/pos.local.pem"
KEY_FILE="certs/pos.local-key.pem"
BUNDLE_FILE="certs/pos.local-bundle.pem"

if [[ -f "$CERT_FILE" && -f "$KEY_FILE" ]] \
        && openssl x509 -in "$CERT_FILE" -noout -text 2>/dev/null | grep -q "DNS:haproxy"; then
    info "Certificate already exists; keeping it."
    info "If the server IP changed, delete certs/pos.local*.pem and re-run."
else
    info "Generating certificate (existing cert missing or without 'haproxy' SAN)..."
    mkcert -install
    mkcert \
        -cert-file "$CERT_FILE" \
        -key-file "$KEY_FILE" \
        pos.local "*.pos.local" haproxy "$LAN_IP" 127.0.0.1 localhost
    info "Certificate written to $CERT_FILE (SAN: pos.local, *.pos.local, haproxy, $LAN_IP, 127.0.0.1, localhost)"
fi

# Keep the public CA available for terminal trust and the print-agent TLS check.
# This is the only certificate material copied to client devices.
cp "$(mkcert -CAROOT)/rootCA.pem" certs/rootCA.pem
chmod 644 "$CERT_FILE" certs/rootCA.pem
chmod 600 "$KEY_FILE"

# HAProxy needs certificate and matching private key in one PEM (`crt`).
umask 077
cat "$CERT_FILE" "$KEY_FILE" > "$BUNDLE_FILE"
umask 022
chmod 600 "$BUNDLE_FILE"

info "Validating certificate, private key and bundle..."
openssl x509 -in "$CERT_FILE" -noout 2>/dev/null || fail "$CERT_FILE is not a valid certificate"
openssl pkey -in "$KEY_FILE" -noout 2>/dev/null || fail "$KEY_FILE is not a valid private key"
diff <(openssl x509 -in "$CERT_FILE" -noout -pubkey) \
     <(openssl pkey -in "$KEY_FILE" -pubout) >/dev/null \
    || fail "certificate and private key do not match; delete certs/pos.local*.pem and re-run"
openssl x509 -in "$CERT_FILE" -noout -checkend 0 >/dev/null \
    || fail "certificate is expired or not yet valid"
openssl x509 -in "$CERT_FILE" -noout -checkhost pos.local | grep -q "does match" \
    || fail "certificate SAN does not include pos.local"
openssl x509 -in "$CERT_FILE" -noout -checkip "$LAN_IP" | grep -q "does match" \
    || fail "certificate SAN does not include the server IP $LAN_IP; delete certs/pos.local*.pem and re-run"
grep -q "BEGIN CERTIFICATE" "$BUNDLE_FILE" || fail "TLS bundle has no certificate"
grep -q "PRIVATE KEY" "$BUNDLE_FILE" || fail "TLS bundle has no private key"

HAPROXY_IMAGE="$("${COMPOSE[@]}" config --images 2>/dev/null | grep -E '(^|/)haproxy:' | head -1 || true)"
HAPROXY_IMAGE="${HAPROXY_IMAGE:-haproxy:2.8-alpine}"
info "Validating HAProxy configuration with $HAPROXY_IMAGE ..."
docker run --rm \
    --add-host pos-back:127.0.0.1 \
    --add-host pos-ws-bridge:127.0.0.1 \
    --add-host pos-front:127.0.0.1 \
    -v "$PROJECT_DIR/haproxy/haproxy.local.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro" \
    -v "$PROJECT_DIR/certs:/certs:ro" \
    "$HAPROXY_IMAGE" haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg \
    || fail "HAProxy rejected the configuration or TLS bundle"

# -----------------------------------------------------------------------------
# 5. Build
# -----------------------------------------------------------------------------
echo ""
echo "[5/7] Building images..."
"${COMPOSE[@]}" build --pull

# -----------------------------------------------------------------------------
# 6. Database first, then migrations, then the app
# -----------------------------------------------------------------------------
echo ""
echo "[6/7] Starting database and applying migrations..."
"${COMPOSE[@]}" up -d db redis

POSTGRES_USER="$(read_env POSTGRES_USER)"
POSTGRES_DB="$(read_env POSTGRES_DB)"
POSTGRES_USER="${POSTGRES_USER:-pos}"
POSTGRES_DB="${POSTGRES_DB:-pos}"

for _ in $(seq 1 30); do
    if "${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
"${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null \
    || fail "PostgreSQL did not become ready. Check: ${COMPOSE[*]} logs db"

info "Running migrations..."
"${COMPOSE[@]}" run --rm --no-deps back python -m app.migrate

info "Starting services..."
"${COMPOSE[@]}" up -d

# -----------------------------------------------------------------------------
# 7. Verification
# -----------------------------------------------------------------------------
echo ""
echo "[7/7] Verifying installation..."
INSTALL_FAILED=0
CURL=(curl -sS --resolve pos.local:443:127.0.0.1)
if [[ -f certs/rootCA.pem ]]; then
    CURL+=(--cacert certs/rootCA.pem)
else
    CURL+=(-k)
    info "WARNING: rootCA.pem missing; TLS verification skipped for checks."
fi

for i in $(seq 1 10); do
    if "${CURL[@]}" https://pos.local/api/health 2>/dev/null | grep -q '"status":"ok"'; then
        info "OK  API health"
        break
    fi
    if [[ $i -eq 10 ]]; then
        info "FAIL API health"
        INSTALL_FAILED=1
    else
        sleep 3
    fi
done

if [[ "$("${CURL[@]}" -o /dev/null -w '%{http_code}' https://pos.local/ 2>/dev/null)" == "200" ]]; then
    info "OK  Frontend (HTTP 200)"
else
    info "FAIL Frontend"
    INSTALL_FAILED=1
fi

if "${COMPOSE[@]}" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
    info "OK  Database"
else
    info "FAIL Database"
    INSTALL_FAILED=1
fi

if [[ -n "$(read_env PRINT_AGENT_TOKEN)" ]]; then
    info "Print agent token configured; check Settings -> Printing for online status."
else
    info "WARN Print agent not configured yet (create it in Settings -> Printing)."
fi

if [[ $INSTALL_FAILED -ne 0 ]]; then
    echo ""
    echo "=== Installation completed with errors ==="
    echo "Logs: ${COMPOSE[*]} logs"
    exit 1
fi

echo ""
echo "=== Installation Complete ==="
echo ""
echo "Server LAN IP : $LAN_IP"
echo "POS URL       : https://pos.local"
echo "1. Point 'pos.local' at $LAN_IP in the restaurant router DNS (or /etc/hosts on each terminal)."
echo "2. Install certs/rootCA.pem as a trusted root CA on every terminal."
echo "3. Open https://pos.local/register and create the first owner account."
echo "4. Settings -> Printing -> Create Agent; paste the token into config.env and restart:"
echo "   ${COMPOSE[*]} restart print-agent"
echo ""
echo "Health : ./health-check-local.sh"
echo "Stop   : ./stop-local.sh"
echo "Update : ./update-local.sh"
