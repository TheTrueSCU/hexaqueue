#!/bin/bash
set -euo pipefail

export HOME=/root

echo "==> Bootstrapping Hexaqueue Worker node..."

# Ensure non-interactive environment
export DEBIAN_FRONTEND=noninteractive

# Install uv (SHA-256 verified) if missing (uv provisions standalone Python and .venv without apt)
if ! command -v uv &>/dev/null; then
  echo "==> Installing uv 0.13.12 (SHA-256 verified)..."
  ARCH=$(uname -m)
  case "$ARCH" in
    x86_64)
      UV_TARGET="uv-x86_64-unknown-linux-gnu"
      UV_SHA256="0bc2e0afabc7791518b20545e54bc5dec8c401b4063ce4b5060133a73210f8ee"
      ;;
    aarch64|arm64)
      UV_TARGET="uv-aarch64-unknown-linux-gnu"
      UV_SHA256="33566e9a9736a658745e843cae59e9d749c46b370ec1a96394a1bbae4cfc64bc"
      ;;
    *)
      echo "Unsupported architecture: $ARCH" >&2
      exit 1
      ;;
  esac
  UV_TARBALL="/tmp/$UV_TARGET.tar.gz"
  curl -fsSL "https://github.com/astral-sh/uv/releases/download/0.13.12/$UV_TARGET.tar.gz" -o "$UV_TARBALL"
  echo "$UV_SHA256  $UV_TARBALL" | sha256sum -c -
  tar -xzf "$UV_TARBALL" -C /tmp
  install -m 0755 "/tmp/$UV_TARGET/uv" /usr/local/bin/uv
  install -m 0755 "/tmp/$UV_TARGET/uvx" /usr/local/bin/uvx
  rm -rf "$UV_TARBALL" "/tmp/$UV_TARGET"
fi

# Clone hexaqueue repository to /opt/hexaqueue
if [ ! -d "/opt/hexaqueue" ]; then
  echo "==> Cloning hexaqueue repository..."
  git clone https://github.com/TheTrueSCU/hexaqueue.git /opt/hexaqueue
else
  echo "==> Updating hexaqueue repository..."
  cd /opt/hexaqueue && git fetch origin main && git reset --hard origin/main
fi

# Pre-sync worker dependencies (including extras and dev groups for mutation/test execution)
echo "==> Syncing worker environment via uv..."
cd /opt/hexaqueue
/usr/local/bin/uv sync --all-packages --all-extras --all-groups

# Configure worker agent environment
mkdir -p /etc/hexaqueue
PRIVATE_IP=$(curl -s -H "Authorization: Bearer Oracle" http://169.254.169.254/opc/v2/vnics/ | python3 -c 'import json, sys; d = json.load(sys.stdin); print(d[0].get("privateIp", "") if d else "")')
WORKER_HOSTNAME=$(hostname)
IP_SUFFIX="$${PRIVATE_IP//./-}"
if [ -n "$IP_SUFFIX" ]; then
  WORKER_ID="$WORKER_HOSTNAME-$IP_SUFFIX"
else
  WORKER_ID="$WORKER_HOSTNAME-$(date +%s)"
fi
# OpenTofu templatefile() substitutes controller_ip, controller_port, worker_ocpus, worker_memory_mb at render time.
# shellcheck disable=SC2154
cat <<EOF > /etc/hexaqueue/worker.env
HEXAQUEUE_CONTROLLER_URL=http://${controller_ip}:${controller_port}
HEXAQUEUE_WORKER_ID=$WORKER_ID
HEXAQUEUE_WORKER_IP=$PRIVATE_IP
HEXAQUEUE_WORKER_OCPUS=${worker_ocpus}
HEXAQUEUE_WORKER_MEMORY_MB=${worker_memory_mb}
HEXAQUEUE_AGENT_IDLE_TIMEOUT=900.0
HEXAQUEUE_SLICE_TIMEOUT_SECONDS=2400.0
EOF

# Create and enable systemd service for worker agent
cat <<EOF > /etc/systemd/system/hexaqueue-worker.service
[Unit]
Description=Hexaqueue Burst Worker Agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/hexaqueue
EnvironmentFile=/etc/hexaqueue/worker.env
ExecStart=/usr/local/bin/uv run python -m hexaqueue_worker.adapters.agent
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now hexaqueue-worker.service

echo "==> Hexaqueue Worker bootstrap complete. Service active."
