#!/bin/bash
set -euo pipefail

export HOME=/root
export DEBIAN_FRONTEND=noninteractive

# OpenTofu templatefile() substitutes cloud_provider, controller_ip, controller_port,
# worker_ocpus, worker_memory_mb, tailscale_auth_key, and oci_logging_enabled at render time.
# shellcheck disable=SC2154
CLOUD_PROVIDER="${cloud_provider}"
GOLDEN_IMAGE=false
if [ -f /etc/hexaqueue/golden-image.env ]; then
  GOLDEN_IMAGE=true
fi

echo "==> Bootstrapping Hexaqueue Worker node (provider=$CLOUD_PROVIDER, golden_image=$GOLDEN_IMAGE)..."

# Fallback installation path for stock Ubuntu images (skipped on golden images
# built by deploy/scripts/provision_worker.sh).
TAILSCALE_INSTALL_PID=""
# shellcheck disable=SC2154
if [ -n "${tailscale_auth_key}" ] && ! command -v tailscale &>/dev/null; then
  echo "==> Installing Tailscale from signed apt repository (background)..."
  (
    # shellcheck source=/dev/null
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

if [ ! -d "/opt/hexaqueue/.git" ]; then
  echo "==> Cloning hexaqueue repository (shallow)..."
  git clone --depth 1 https://github.com/TheTrueSCU/hexaqueue.git /opt/hexaqueue
fi

# On golden images, skip git fetch / uv sync by default for instant reproducible boots.
# Set HEXAQUEUE_REFRESH_ON_BOOT=true to force an incremental refresh on boot.
# shellcheck disable=SC2193
if [ "$GOLDEN_IMAGE" = "false" ] || [ "$${HEXAQUEUE_REFRESH_ON_BOOT:-false}" = "true" ]; then
  echo "==> Refreshing hexaqueue repository and syncing hexaqueue-worker..."
  cd /opt/hexaqueue
  git fetch --depth 1 origin main && git reset --hard origin/main
  /usr/local/bin/uv sync --locked --package hexaqueue-worker
  # TODO(hexaqueue#509): remove once TheTrueSCU/hexastack#391 lazy-loads hexastack_core.testing.
  /usr/local/bin/uv pip install --python /opt/hexaqueue/.venv/bin/python pytest
fi

# Boot-time step 1: join cross-cloud Tailscale mesh with ephemeral single-use key.
# Prefers controller-injected per-scale-up instance metadata over template fallback.
TS_AUTH_KEY=""
case "$CLOUD_PROVIDER" in
  gcp)
    TS_AUTH_KEY=$(curl -sf -H "Metadata-Flavor: Google" \
      http://metadata.google.internal/computeMetadata/v1/instance/attributes/hq-tailscale-auth-key || true)
    ;;
  oci)
    TS_AUTH_KEY=$(curl -sf -H "Authorization: Bearer Oracle" \
      http://169.254.169.254/opc/v2/instance/metadata/hq_tailscale_auth_key || true)
    ;;
esac
# shellcheck disable=SC2154
if [ -z "$TS_AUTH_KEY" ]; then
  TS_AUTH_KEY="${tailscale_auth_key}"
fi
if [ -n "$TS_AUTH_KEY" ]; then
  if [ -n "$TAILSCALE_INSTALL_PID" ]; then
    wait "$TAILSCALE_INSTALL_PID"
  fi
  tailscale up --authkey="$TS_AUTH_KEY" --advertise-tags=tag:hq-worker --accept-routes --ssh=false || true
  unset TS_AUTH_KEY
fi

# Boot-time step 2: resolve private IP from provider metadata server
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

# Boot-time step 3: write runtime environment file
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

# Boot-time step 4: install unit file only if not already baked into the golden image
if [ ! -f /etc/systemd/system/hexaqueue-worker.service ]; then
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
fi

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

echo "==> Hexaqueue worker bootstrap complete (provider=$CLOUD_PROVIDER, golden_image=$GOLDEN_IMAGE). Service active."
