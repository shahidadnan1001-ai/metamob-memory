#!/bin/bash
# VM startup script (Ubuntu 24.04): Docker Engine + Compose plugin, 4 GB swap, unattended upgrades.
# GCP runs startup scripts on EVERY boot, so this is a no-op once it has completed.
set -euxo pipefail
[ -f /var/local/metamob-bootstrap-done ] && exit 0

# 4 GB swap: headroom for BGE-M3 + image builds on a 4 GB VM.
if [ ! -f /swapfile ]; then
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl vm.swappiness=10 && echo 'vm.swappiness=10' > /etc/sysctl.d/99-swappiness.conf
fi

# Docker from Docker's official apt repository.
apt-get update
apt-get install -y ca-certificates curl unattended-upgrades
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

mkdir -p /opt/metamob-memory
touch /var/local/metamob-bootstrap-done
