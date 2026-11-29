#!/usr/bin/env bash
# Ship the current commit to the GCP VM and (re)start the production stack.
#   deploy/push.sh [--seed]        --seed loads/resets the demo data after start
# First run creates /opt/metamob-memory/.env on the VM from your local .env, with:
#   fresh JWT_SECRET and GITHUB_WEBHOOK_SECRET, SITE_HOST=<ip>.sslip.io, a generated site password.
# Later runs keep the VM's .env. Secrets travel only over SSH; nothing is committed.
set -euo pipefail
cd "$(dirname "$0")/.."

NAME=metamob-memory
[ -f deploy/.host ] || { echo "run deploy/provision-gcp.sh first"; exit 1; }
IP=$(sed -n 1p deploy/.host); ZONE=$(sed -n 2p deploy/.host)
SITE_HOST="${IP//./-}.sslip.io"
DIR=/opt/metamob-memory
COMPOSE="sudo docker compose -f docker-compose.yml -f docker-compose.prod.yml"
SSH_OPTS=(--zone "$ZONE" --quiet -- -o ServerAliveInterval=30 -o ServerAliveCountMax=6)
# remote: no stdin (so ssh never waits on it); remote_in: forwards stdin (for piping files).
remote()    { gcloud compute ssh "$NAME" --command "$1" "${SSH_OPTS[@]}" < /dev/null; }
remote_in() { gcloud compute ssh "$NAME" --command "$1" "${SSH_OPTS[@]}"; }

echo "Waiting for the VM to finish first-boot setup (Docker install)..."
for i in $(seq 1 60); do remote "test -f /var/local/metamob-bootstrap-done" 2>/dev/null && break; sleep 10; done
remote "test -f /var/local/metamob-bootstrap-done" || { echo "VM not ready"; exit 1; }

echo "Shipping commit $(git rev-parse --short HEAD) (tracked files only; local .env is never included)..."
git archive --format=tar HEAD | remote_in "sudo mkdir -p $DIR && sudo tar -x -C $DIR"

if ! remote "sudo test -f $DIR/.env"; then
  echo "Creating the VM's .env (first deploy)..."
  PASSWORD=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
  HASH=$(.venv/bin/python -c 'import sys; from argon2 import PasswordHasher; print(PasswordHasher().hash(sys.argv[1]))' "$PASSWORD")
  python3 - "$SITE_HOST" "$HASH" <<'EOF' | remote_in "sudo sh -c 'umask 077 && cat > $DIR/.env'"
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
    "SITE_PASSWORD_HASH": f"'{pw_hash}'",  # argon2; single quotes: compose must not expand its $
    "WEB_ORIGIN": f"https://{site}",
    "API_BASE_URL": "http://api:8000",
    "DEMO_AUTH": "true",                     # demo role switcher, protected by the site password
})
for k in ("DATABASE_URL", "APP_DATABASE_URL", "EMBEDDING_URL", "CONFLICT_THRESHOLD"):
    env.pop(k, None)                         # compose sets the in-network values
print("\n".join(f"{k}={v}" for k, v in env.items()))
EOF
  (umask 077 && printf 'site: https://%s\npassword: %s\n' "$SITE_HOST" "$PASSWORD" > deploy/.site-login)
  echo "Site password saved locally in deploy/.site-login (not committed)."
fi

echo "Building and starting (first build takes several minutes; BGE-M3 downloads on first start)..."
remote "cd $DIR && $COMPOSE up -d --build --remove-orphans"
if [ "${1:-}" = "--seed" ]; then
  remote "cd $DIR && $COMPOSE run --rm -T seed" | tail -3
fi
remote "cd $DIR && $COMPOSE ps --format '{{.Service}}\t{{.Status}}'"
echo
echo "Portal : https://$SITE_HOST   (site login in deploy/.site-login, then demo users: password demo1234)"
echo "MCP    : https://$SITE_HOST/mcp"
echo "Webhook: https://$SITE_HOST/v1/webhooks/github"
