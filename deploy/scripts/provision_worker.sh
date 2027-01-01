#!/bin/bash
set -euo pipefail

# Shared, idempotent worker golden-image provisioner for Hexaqueue.
# Runs on a temporary build VM (e.g. GCP/OCI) before capturing a native regional
# custom image. Never joins a tailnet, never bakes auth keys or credentials,
# and leaves hexaqueue-worker.service installed but disabled until boot time.
#
# Usage:
#   provision_worker.sh [--role worker] [--repo-url URL] [--git-ref REF]
#                       [--max-critical N] [--skip-trivy] [--summary-out PATH]

export HOME=/root
export DEBIAN_FRONTEND=noninteractive

ROLE="worker"
REPO_URL="https://github.com/TheTrueSCU/hexaqueue.git"
GIT_REF="main"
MAX_CRITICAL=0
SKIP_TRIVY=false
SUMMARY_OUT="/etc/hexaqueue/image-scan-summary.json"
UV_VERSION="0.13.12"
HEXAQUEUE_DIR="/opt/hexaqueue"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --role)
      ROLE="$2"
      shift 2
      ;;
    --repo-url)
      REPO_URL="$2"
      shift 2
      ;;
    --git-ref)
      GIT_REF="$2"
      shift 2
      ;;
    --max-critical)
      MAX_CRITICAL="$2"
      shift 2
      ;;
    --skip-trivy)
      SKIP_TRIVY=true
      shift
      ;;
    --summary-out)
      SUMMARY_OUT="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '3,12p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ "$ROLE" != "worker" ]; then
  echo "Unsupported --role '$ROLE'. Only 'worker' is currently supported (controller DR image is deferred)." >&2
  exit 2
fi

if ! [[ "$MAX_CRITICAL" =~ ^[0-9]+$ ]]; then
  echo "--max-critical must be a non-negative integer, got '$MAX_CRITICAL'" >&2
  exit 2
fi

echo "==> Provisioning Hexaqueue golden image (role=$ROLE, ref=$GIT_REF)..."

# 1. OS security updates & base packages
echo "==> Applying OS security updates and installing base packages..."
# Switch Ubuntu mirrors from http:// to https:// so strict 443-only NSGs (e.g. OCI hq-worker-nsg) work cleanly.
for apt_file in /etc/apt/sources.list /etc/apt/sources.list.d/ubuntu.sources; do
  if [ -f "$apt_file" ]; then
    sed -i 's|http://\([a-z0-9.-]*ubuntu\.com\)|https://\1|g' "$apt_file"
  fi
done
# Helper: retry apt-get cleanly when unattended-upgrades/needrestart briefly holds locks.
wait_and_apt() {
  local attempt
  for attempt in $(seq 1 20); do
    if apt-get -o DPkg::Lock::Timeout=120 "$@"; then
      return 0
    fi
    echo "WARN: apt-get $* failed (attempt ${attempt}/20); waiting 5s for apt lock release..." >&2
    sleep 5
  done
  echo "ERROR: apt-get $* failed after 20 attempts." >&2
  return 1
}

wait_and_apt update -qq
wait_and_apt dist-upgrade -y -qq
wait_and_apt autoremove --purge -y -qq
wait_and_apt install -y -qq --no-install-recommends \
  ca-certificates \
  curl \
  git \
  gnupg \
  jq \
  lsb-release \
  python3

# 2. Install Tailscale from signed apt repository (do NOT run `tailscale up`)
if ! command -v tailscale &>/dev/null; then
  echo "==> Installing Tailscale from signed apt repository..."
  # shellcheck source=/dev/null
  . /etc/os-release
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${VERSION_CODENAME}.noarmor.gpg" \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${VERSION_CODENAME}.tailscale-keyring.list" \
    -o /etc/apt/sources.list.d/tailscale.list
  wait_and_apt update -qq
  wait_and_apt install -y -qq tailscale
fi
# Ensure no auto-generated machine key / tailnet state is baked into the golden image
systemctl stop tailscaled >/dev/null 2>&1 || true
rm -f /var/lib/tailscale/tailscaled.state

# 3. Install uv (SHA-256 verified)
if ! command -v uv &>/dev/null; then
  echo "==> Installing uv ${UV_VERSION} (SHA-256 verified)..."
  ARCH="$(uname -m)"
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
  UV_TARBALL="/tmp/${UV_TARGET}.tar.gz"
  curl -fsSL "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_TARGET}.tar.gz" -o "$UV_TARBALL"
  echo "${UV_SHA256}  ${UV_TARBALL}" | sha256sum -c -
  tar -xzf "$UV_TARBALL" -C /tmp
  install -m 0755 "/tmp/${UV_TARGET}/uv" /usr/local/bin/uv
  install -m 0755 "/tmp/${UV_TARGET}/uvx" /usr/local/bin/uvx
  rm -rf "$UV_TARBALL" "/tmp/${UV_TARGET}"
fi

# 4. Shallow clone or update hexaqueue repository and sync worker package only
if [ ! -d "${HEXAQUEUE_DIR}/.git" ]; then
  echo "==> Cloning ${REPO_URL} (shallow)..."
  git clone --depth 1 "$REPO_URL" "$HEXAQUEUE_DIR"
fi

echo "==> Checking out ref ${GIT_REF}..."
cd "$HEXAQUEUE_DIR"
git fetch --depth 1 origin "$GIT_REF"
git checkout --force FETCH_HEAD
RESOLVED_SHA="$(git rev-parse HEAD)"
echo "==> Resolved commit SHA: ${RESOLVED_SHA}"

echo "==> Syncing worker environment via uv..."
/usr/local/bin/uv sync --locked --package hexaqueue-worker
# TODO(hexaqueue#509): remove once TheTrueSCU/hexastack#391 lazy-loads hexastack_core.testing.
/usr/local/bin/uv pip install --python "${HEXAQUEUE_DIR}/.venv/bin/python" pytest

# 5. Install disabled hexaqueue-worker.service unit file (boot script supplies worker.env)
echo "==> Installing disabled hexaqueue-worker.service unit file..."
mkdir -p /etc/hexaqueue
cat <<'EOF' > /etc/systemd/system/hexaqueue-worker.service
[Unit]
Description=Hexaqueue Burst Worker Agent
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
systemctl disable hexaqueue-worker.service >/dev/null 2>&1 || true

# 6. Write golden-image marker metadata (boot script reads this for fast-path decisions)
BUILD_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
cat <<EOF > /etc/hexaqueue/golden-image.env
HEXAQUEUE_IMAGE_ROLE=${ROLE}
HEXAQUEUE_IMAGE_GIT_SHA=${RESOLVED_SHA}
HEXAQUEUE_IMAGE_BUILD_DATE=${BUILD_DATE}
EOF

# 7. In-place smoke checks
echo "==> Running in-place smoke checks..."
tailscale --version
/usr/local/bin/uv --version
"${HEXAQUEUE_DIR}/.venv/bin/python" -c "import hexaqueue_worker; print('hexaqueue_worker import OK')"
systemd-analyze verify /etc/systemd/system/hexaqueue-worker.service 2>&1 || true
# Verify no Tailscale state/auth keys were baked into the image
if [ -s /var/lib/tailscale/tailscaled.state ]; then
  echo "ERROR: /var/lib/tailscale/tailscaled.state is non-empty; refusing to capture image." >&2
  exit 1
fi

# 8. In-place Trivy vulnerability scan (OS packages + uv.lock)
CRITICAL_COUNT=0
HIGH_COUNT=0
TRIVY_STATUS="skipped"

if [ "$SKIP_TRIVY" = "false" ]; then
  echo "==> Installing Trivy from signed apt repository..."
  if ! command -v trivy &>/dev/null; then
    curl -fsSL "https://aquasecurity.github.io/trivy-repo/deb/public.key" \
      | gpg --dearmor -o /usr/share/keyrings/trivy.gpg
    echo "deb [signed-by=/usr/share/keyrings/trivy.gpg] https://aquasecurity.github.io/trivy-repo/deb generic main" \
      > /etc/apt/sources.list.d/trivy.list
    wait_and_apt update -qq
    wait_and_apt install -y -qq trivy
  fi

  TRIVY_OS_JSON="/tmp/trivy-os.json"
  TRIVY_LOCK_JSON="/tmp/trivy-uvlock.json"

  echo "==> Scanning OS packages with Trivy (fixable only)..."
  trivy rootfs --scanners vuln --pkg-types os --ignore-unfixed --severity HIGH,CRITICAL \
    --format json --output "$TRIVY_OS_JSON" \
    --skip-dirs /opt/hexaqueue \
    --skip-dirs /root/.cache \
    --skip-dirs /var/lib/apt \
    --skip-dirs /snap \
    --skip-dirs /usr/lib/google-cloud-sdk \
    /

  echo "==> Scanning uv.lock with Trivy (fixable only)..."
  trivy fs --scanners vuln --ignore-unfixed --severity HIGH,CRITICAL \
    --format json --output "$TRIVY_LOCK_JSON" \
    "${HEXAQUEUE_DIR}/uv.lock"

  # If dist-upgrade installed a newer kernel ABI for next boot, exclude the
  # currently running (superseded) kernel packages that apt refuses to remove.
  RUNNING_KERNEL="$(uname -r)"
  SUPERSEDED_KERNEL=""
  INSTALLED_KERNELS="$(dpkg-query -W -f='${Package}\n' 'linux-image-[0-9]*' 2>/dev/null | sort -V || true)"
  NEWEST_KERNEL_PKG="$(echo "$INSTALLED_KERNELS" | tail -n 1 || true)"
  if [ -n "$NEWEST_KERNEL_PKG" ] && [ "$NEWEST_KERNEL_PKG" != "linux-image-${RUNNING_KERNEL}" ]; then
    # Strip CSP flavour suffix (e.g. "7.0.0-1013-oracle" -> "7.0.0-1013") so
    # linux-oracle-headers-*, linux-tools-*, etc. for the old ABI are all matched.
    SUPERSEDED_KERNEL="${RUNNING_KERNEL%-*}"
    echo "==> Excluding superseded running kernel ABI '${SUPERSEDED_KERNEL}' (next boot uses '${NEWEST_KERNEL_PKG}')."
  fi

  JQ_SUPERSEDED='select($k == "" or ((.PkgName | test("^linux-.*" + $k + "(-|$)")) | not))'
  OS_CRIT="$(jq --arg k "$SUPERSEDED_KERNEL" "[.Results[]?.Vulnerabilities[]? | select(.Severity == \"CRITICAL\") | ${JQ_SUPERSEDED}] | length" "$TRIVY_OS_JSON")"
  OS_HIGH="$(jq --arg k "$SUPERSEDED_KERNEL" "[.Results[]?.Vulnerabilities[]? | select(.Severity == \"HIGH\") | ${JQ_SUPERSEDED}] | length" "$TRIVY_OS_JSON")"
  LOCK_CRIT="$(jq '[.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL")] | length' "$TRIVY_LOCK_JSON")"
  LOCK_HIGH="$(jq '[.Results[]?.Vulnerabilities[]? | select(.Severity == "HIGH")] | length' "$TRIVY_LOCK_JSON")"

  CRITICAL_COUNT=$((OS_CRIT + LOCK_CRIT))
  HIGH_COUNT=$((OS_HIGH + LOCK_HIGH))

  if [ "$CRITICAL_COUNT" -gt "$MAX_CRITICAL" ]; then
    echo "==> Top CRITICAL fixable vulnerabilities:"
    jq -r '[.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL") | "\(.PkgName) \(.InstalledVersion) -> \(.FixedVersion // "n/a") (\(.VulnerabilityID))"] | unique | .[:15][]' "$TRIVY_OS_JSON" "$TRIVY_LOCK_JSON" || true
    TRIVY_STATUS="blocked"
  else
    TRIVY_STATUS="passed"
  fi

  rm -f "$TRIVY_OS_JSON" "$TRIVY_LOCK_JSON"
fi

mkdir -p "$(dirname "$SUMMARY_OUT")"
cat <<EOF > "$SUMMARY_OUT"
{
  "role": "${ROLE}",
  "git_sha": "${RESOLVED_SHA}",
  "build_date": "${BUILD_DATE}",
  "trivy_status": "${TRIVY_STATUS}",
  "critical": ${CRITICAL_COUNT},
  "high": ${HIGH_COUNT},
  "max_critical": ${MAX_CRITICAL}
}
EOF

echo "==> Image scan summary (${SUMMARY_OUT}):"
cat "$SUMMARY_OUT"

# 9. Clean up caches and temp files prior to snapshot capture
echo "==> Cleaning up apt caches and temporary files..."
apt-get autoremove -y -qq
apt-get clean -qq
rm -rf /var/lib/apt/lists/* /tmp/trivy-*.json /root/.cache/trivy

if [ "$TRIVY_STATUS" = "blocked" ]; then
  echo "ERROR: Trivy scan blocked image capture (critical=${CRITICAL_COUNT} > max_critical=${MAX_CRITICAL})." >&2
  exit 1
fi

echo "==> Golden image provisioning complete (role=${ROLE}, sha=${RESOLVED_SHA}, critical=${CRITICAL_COUNT}, high=${HIGH_COUNT})."
