#!/bin/bash
# Stop the local LAN deployment. Data volumes are preserved.

set -euo pipefail

cd "$(dirname "$0")"

echo "=== Stopping India POS Local LAN Deployment ==="
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml down --timeout 60

echo "Services stopped. Database volumes preserved."
echo "Start again: ./start-local.sh"
echo "DATA LOSS WARNING: 'docker compose ... down -v' deletes the database volume. Do not use it for a restart."
