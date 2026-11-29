#!/usr/bin/env bash
# Dev mode: code changes reload in seconds, no image rebuilds.
#   scripts/dev.sh            start (or switch to) dev mode
#   scripts/dev.sh logs       follow api + workers + web logs
#   scripts/dev.sh prod       switch back to the normal production images
set -euo pipefail
cd "$(dirname "$0")/.."
DEV=(-f docker-compose.yml -f docker-compose.dev.yml)
case "${1:-up}" in
  up)   docker compose "${DEV[@]}" up -d
        echo "Dev mode: portal http://localhost:3000 (first start runs npm ci, ~1 min), API http://localhost:8000" ;;
  logs) docker compose "${DEV[@]}" logs -f api workers web ;;
  prod) docker compose up -d --build ;;
  *)    echo "usage: scripts/dev.sh [up|logs|prod]"; exit 1 ;;
esac
