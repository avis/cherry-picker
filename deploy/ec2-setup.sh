#!/usr/bin/env bash
# One-time EC2 setup (Ubuntu 22.04/24.04). Run from the project folder: bash deploy/ec2-setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v apt-get >/dev/null; then
  echo "This script expects Ubuntu. On another distro, install Docker + the compose plugin, then run: docker compose up -d --build" >&2
  exit 1
fi

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo usermod -aG docker "$USER" || true

# Chromium + two containers are comfortable on 4 GB; add swap as a cushion on small instances
if [ ! -f /swapfile ] && [ "$(free -m | awk '/Mem:/{print $2}')" -lt 6000 ]; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

[ -f .env ] || cp .env.example .env

cat <<'EOF'

Docker is installed. Next:
  1. Fill in .env          nano .env      (MONGO_URL, ADMIN_PASSWORD, VNC_PASSWORD, SMTP_*)
  2. Start everything      sudo docker compose up -d --build
  3. From your laptop      ssh -N -L 8000:localhost:8000 -L 6080:localhost:6080 ubuntu@<elastic-ip>
     Dashboard:     http://localhost:8000
     Live browser:  http://localhost:6080/vnc.html?autoconnect=1&resize=scale   (log in to LinkedIn here once)
EOF
