#!/usr/bin/env bash
# Ship the current commit to the EC2 host and (re)start the production stack.
#   deploy/push.sh [--seed]        --seed loads/resets the demo data after start
# First run creates /opt/metamob-memory/.env on the server from your local .env, with:
#   fresh JWT_SECRET and GITHUB_WEBHOOK_SECRET, SITE_HOST=<ip>.sslip.io, a generated site password.
# Later runs keep the server's .env. Secrets travel only over SSH; nothing is committed.
set -euo pipefail
cd "$(dirname "$0")/.."

IP="${DEPLOY_HOST:-$(cat deploy/.host 2>/dev/null || true)}"; IP="${IP:?run deploy/provision-ec2.sh first}"
KEY="$HOME/.ssh/metamob-memory.pem"
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 "ubuntu@$IP")
SITE_HOST="${IP//./-}.sslip.io"
DIR=/opt/metamob-memory
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"

echo "Waiting for the server to finish first-boot setup (Docker install)..."
for i in $(seq 1 60); do "${SSH[@]}" test -f /var/local/metamob-bootstrap-done 2>/dev/null && break; sleep 10; done
"${SSH[@]}" test -f /var/local/metamob-bootstrap-done || { echo "server not ready"; exit 1; }

echo "Shipping commit $(git rev-parse --short HEAD) (tracked files only; local .env is never included)..."
git archive --format=tar HEAD | "${SSH[@]}" "mkdir -p $DIR && tar -x -C $DIR"

if ! "${SSH[@]}" test -f "$DIR/.env"; then
  echo "Creating the server's .env (first deploy)..."
  PASSWORD=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
  HASH=$(docker run --rm caddy:2.10.2-alpine caddy hash-password --plaintext "$PASSWORD")
  python3 - "$SITE_HOST" "$HASH" <<'EOF' | "${SSH[@]}" "umask 077 && cat > $DIR/.env"
import re, secrets, sys
from pathlib import Path
site, pw_hash = sys.argv[1], sys.argv[2]
env = {}
for line in Path(".env").read_text().splitlines():
    m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
    if m:
        env[m.group(1)] = m.group(2)
env.update({
    "JWT_SECRET": secrets.token_urlsafe(48),
    "GITHUB_WEBHOOK_SECRET": secrets.token_hex(32),
    "SITE_HOST": site,
    "SITE_USER": "metamob",
    "SITE_PASSWORD_HASH": f"'{pw_hash}'",  # single quotes: compose must not expand the $ in bcrypt
    "WEB_ORIGIN": f"https://{site}",
    "API_BASE_URL": "http://api:8000",
    "DEMO_AUTH": "true",                     # demo role switcher, protected by the site password
})
for k in ("DATABASE_URL", "APP_DATABASE_URL", "EMBEDDING_URL", "CONFLICT_THRESHOLD"):
    env.pop(k, None)                         # compose sets the in-network values
print("\n".join(f"{k}={v}" for k, v in env.items()))
EOF
  mkdir -p deploy && umask 077 && printf 'site: https://%s\nuser: metamob\npassword: %s\n' "$SITE_HOST" "$PASSWORD" > deploy/.site-login
  echo "Site password saved locally in deploy/.site-login (not committed)."
fi

echo "Building and starting (first build takes a few minutes; BGE-M3 downloads on first start)..."
"${SSH[@]}" "cd $DIR && $COMPOSE up -d --build --remove-orphans"
if [ "${1:-}" = "--seed" ]; then
  "${SSH[@]}" "cd $DIR && $COMPOSE run --rm seed" | tail -3
fi
"${SSH[@]}" "cd $DIR && $COMPOSE ps --format '{{.Service}}\t{{.Status}}'"
echo
echo "Portal : https://$SITE_HOST   (site login in deploy/.site-login, then demo users: password demo1234)"
echo "MCP    : https://$SITE_HOST/mcp"
echo "Webhook: https://$SITE_HOST/v1/webhooks/github"
