#!/usr/bin/env bash
# Create (or reuse) the Google Cloud resources for MetaMob Memory. Safe to re-run.
#   gcloud config set project <PROJECT_ID>
#   gcloud config set compute/zone <ZONE>      e.g. asia-south1-a (Mumbai), europe-west2-a, us-central1-a
#   deploy/provision-gcp.sh
# Resources (all named metamob-memory*):
#   reserved static external IP
#   firewall: 80 + 443 from anywhere; 22 only from YOUR current IP (to VMs tagged metamob-memory)
#   e2-medium VM (2 vCPU, 4 GB), Ubuntu 24.04, 40 GB balanced disk, Docker via deploy/user-data.sh
set -euo pipefail
cd "$(dirname "$0")/.."

NAME=metamob-memory
TYPE="${MACHINE_TYPE:-e2-medium}"
PROJECT="$(gcloud config get-value project 2>/dev/null)"; PROJECT="${PROJECT:?gcloud config set project <PROJECT_ID>}"
ZONE="${ZONE:-$(gcloud config get-value compute/zone 2>/dev/null)}"; ZONE="${ZONE:?gcloud config set compute/zone <ZONE>}"
REGION="${ZONE%-*}"
echo "Project: $PROJECT   Zone: $ZONE   Machine: $TYPE"

gcloud services enable compute.googleapis.com --project "$PROJECT"

# Static external IP
if ! gcloud compute addresses describe "$NAME" --region "$REGION" >/dev/null 2>&1; then
  gcloud compute addresses create "$NAME" --region "$REGION"
fi
IP=$(gcloud compute addresses describe "$NAME" --region "$REGION" --format='value(address)')

# Firewall
if ! gcloud compute firewall-rules describe "$NAME-web" >/dev/null 2>&1; then
  gcloud compute firewall-rules create "$NAME-web" --allow tcp:80,tcp:443 --source-ranges 0.0.0.0/0 \
    --target-tags "$NAME" --description "MetaMob Memory: HTTP/HTTPS (Caddy)"
fi
MYIP=$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')
if gcloud compute firewall-rules describe "$NAME-ssh" >/dev/null 2>&1; then
  gcloud compute firewall-rules update "$NAME-ssh" --source-ranges "$MYIP/32"
else
  gcloud compute firewall-rules create "$NAME-ssh" --allow tcp:22 --source-ranges "$MYIP/32" \
    --target-tags "$NAME" --description "MetaMob Memory: SSH from admin IP only"
fi
echo "SSH allowed from $MYIP only"

# VM
if ! gcloud compute instances describe "$NAME" --zone "$ZONE" >/dev/null 2>&1; then
  gcloud compute instances create "$NAME" --zone "$ZONE" --machine-type "$TYPE" \
    --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
    --boot-disk-size 40GB --boot-disk-type pd-balanced \
    --address "$IP" --tags "$NAME" \
    --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
    --metadata-from-file startup-script=deploy/user-data.sh
else
  gcloud compute instances start "$NAME" --zone "$ZONE" >/dev/null 2>&1 || true
fi

echo
echo "VM       : $NAME ($TYPE, $ZONE)"
echo "Public IP: $IP (static)"
echo "Site     : https://${IP//./-}.sslip.io"
echo "SSH      : gcloud compute ssh $NAME --zone $ZONE"
printf '%s\n%s\n' "$IP" "$ZONE" > deploy/.host
