#!/bin/bash
set -euo pipefail

export HOME=/root
export DEBIAN_FRONTEND=noninteractive

# OpenTofu templatefile() substitutes cloud_provider, controller_ip, controller_port,
# worker_ocpus, worker_memory_mb, tailscale_auth_key, and oci_logging_enabled at render time.
# shellcheck disable=SC2154
CLOUD_PROVIDER="${cloud_provider}"

echo "==> Bootstrapping Hexaqueue Worker node (provider=$CLOUD_PROVIDER)..."

# Start optional Tailscale apt install concurrently with uv/clone/sync
# Uses Tailscale's signed apt repository instead of `curl | sh`.
TAILSCALE_INSTALL_PID=""
# shellcheck disable=SC2154
if [ -n "${tailscale_auth_key}" ] && ! command -v tailscale &>/dev/null; then
  echo "==> Installing Tailscale from signed apt repository (background)..."
  (
    . /etc/os-release
    curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$${VERSION_CODENAME}.noarmor.gpg" \
      -o /usr/share/keyrings/tailscale-archive-keyring.gpg
    curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$${VERSION_CODENAME}.tailscale-keyring.list" \
      -o /etc/apt/sources.list.d/tailscale.list
    apt-get update -qq
    apt-get install -y -qq tailscale
  ) &
  TAILSCALE_INSTALL_PID=$!
fi

# Install uv (SHA-256 verified) if missing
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

# Clone or update hexaqueue repository (shallow to minimize boot time)
if [ ! -d "/opt/hexaqueue" ]; then
  echo "==> Cloning hexaqueue repository (shallow)..."
  git clone --depth 1 https://github.com/TheTrueSCU/hexaqueue.git /opt/hexaqueue
else
  echo "==> Updating hexaqueue repository (shallow)..."
  cd /opt/hexaqueue && git fetch --depth 1 origin main && git reset --hard origin/main
fi

# Sync only worker daemon dependencies; CI/test/mutation tasks provision their own
# workspace venv inside the extracted collateral directory via uv run --project.
echo "==> Syncing worker environment via uv..."
cd /opt/hexaqueue
/usr/local/bin/uv sync --locked --package hexaqueue-worker

# Wait for background Tailscale install (if started) and join cross-cloud mesh
# shellcheck disable=SC2154
if [ -n "${tailscale_auth_key}" ]; then
  if [ -n "$TAILSCALE_INSTALL_PID" ]; then
    wait "$TAILSCALE_INSTALL_PID"
  fi
  tailscale up --authkey="${tailscale_auth_key}" --advertise-tags=tag:hq-worker --accept-routes --ssh=false || true
fi

# Resolve private IP from provider metadata server
mkdir -p /etc/hexaqueue
case "$CLOUD_PROVIDER" in
  gcp)
    PRIVATE_IP=$(curl -sf -H "Metadata-Flavor: Google" \
      http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/ip || true)
    ;;
  oci)
    VNICS_JSON=$(curl -sf -H "Authorization: Bearer Oracle" \
      http://169.254.169.254/opc/v2/vnics/ || true)
    if [ -n "$VNICS_JSON" ]; then
      PRIVATE_IP=$(python3 -c 'import json, sys; d = json.loads(sys.argv[1]); print(d[0].get("privateIp", "") if d else "")' "$VNICS_JSON" || true)
    else
      PRIVATE_IP=""
    fi
    ;;
  *)
    PRIVATE_IP=$(hostname -I | awk '{print $1}' || true)
    ;;
esac

WORKER_HOSTNAME=$(hostname)
IP_SUFFIX="$${PRIVATE_IP//./-}"
if [ -n "$IP_SUFFIX" ]; then
  WORKER_ID="$WORKER_HOSTNAME-$IP_SUFFIX"
else
  WORKER_ID="$WORKER_HOSTNAME-$(date +%s)"
fi

# shellcheck disable=SC2154
cat <<EOF > /etc/hexaqueue/worker.env
HEXAQUEUE_CONTROLLER_URL=http://${controller_ip}:${controller_port}
HEXAQUEUE_WORKER_ID=$WORKER_ID
HEXAQUEUE_WORKER_IP=$PRIVATE_IP
HEXAQUEUE_WORKER_PROVIDER=$CLOUD_PROVIDER
HEXAQUEUE_WORKER_OCPUS=${worker_ocpus}
HEXAQUEUE_WORKER_MEMORY_MB=${worker_memory_mb}
HEXAQUEUE_AGENT_IDLE_TIMEOUT=900.0
HEXAQUEUE_SLICE_TIMEOUT_SECONDS=2400.0
EOF

# Create and enable systemd service for worker agent
cat <<EOF > /etc/systemd/system/hexaqueue-worker.service
[Unit]
Description=Hexaqueue Burst Worker Agent ($CLOUD_PROVIDER)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/hexaqueue
EnvironmentFile=/etc/hexaqueue/worker.env
Environment=VIRTUAL_ENV=/opt/hexaqueue/.venv
Environment=PATH=/opt/hexaqueue/.venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/opt/hexaqueue/.venv/bin/python -m hexaqueue_worker.adapters.agent
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now hexaqueue-worker.service

# Optional OCI Unified Monitoring Agent log shipper (for when OCI adopts this template)
# shellcheck disable=SC2154
if [ "${oci_logging_enabled}" = "true" ]; then
  echo "==> Configuring filtered worker journal shipper for OCI Logging..."
  touch /var/log/hexaqueue-worker.log
  chmod 0640 /var/log/hexaqueue-worker.log

  cat <<'EOF' > /etc/systemd/system/hexaqueue-worker-log-shipper.service
[Unit]
Description=Filter hexaqueue-worker INFO+ journald entries to /var/log/hexaqueue-worker.log for OCI Logging
After=hexaqueue-worker.service
PartOf=hexaqueue-worker.service

[Service]
Type=simple
ExecStart=/bin/sh -c 'exec /usr/bin/journalctl -u hexaqueue-worker.service -p info -f --no-pager -o short-iso >> /var/log/hexaqueue-worker.log'
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

  cat <<'EOF' > /etc/logrotate.d/hexaqueue-worker
/var/log/hexaqueue-worker.log {
    daily
    rotate 3
    maxsize 50M
    missingok
    notifempty
    copytruncate
}
EOF

  systemctl daemon-reload
  systemctl enable --now hexaqueue-worker-log-shipper.service

  if grep -q '^snap.oracle-cloud-agent.oracle-cloud-agent.service' < <(systemctl list-unit-files); then
    systemctl enable --now snap.oracle-cloud-agent.oracle-cloud-agent.service || true
  elif grep -q '^oracle-cloud-agent.service' < <(systemctl list-unit-files); then
    systemctl enable --now oracle-cloud-agent.service || true
  fi
fi

echo "==> Hexaqueue worker bootstrap complete (provider=$CLOUD_PROVIDER). Service active."
