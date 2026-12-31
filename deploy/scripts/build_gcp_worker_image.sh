#!/bin/bash
set -euo pipefail

# Build an immutable GCP Compute Engine worker golden image candidate using a
# temporary VM + startup-script + serial-console protocol (zero SSH/IAP needed).
# Never modifies the active image pointer or live MIG.
#
# Required env vars:
#   GCP_PROJECT_ID, GCP_REGION, GCP_ZONE, GCP_MACHINE_TYPE, TEMP_VM_NAME,
#   ROLE, TRIGGER, GIT_REF, MAX_CRITICAL, BUILD_DATE_LABEL
# Optional env vars:
#   GCP_SUBNET, PROVISION_SCRIPT (default: deploy/scripts/provision_worker.sh),
#   GITHUB_OUTPUT, SERIAL_LOG (default: /tmp/hq-serial.log),
#   SUMMARY_JSON (default: /tmp/image-scan-summary.json),
#   POLL_ATTEMPTS (default: 90), POLL_INTERVAL_SECONDS (default: 10),
#   SKIP_IMAGE_CAPTURE (default: false)

PROVISION_SCRIPT="${PROVISION_SCRIPT:-deploy/scripts/provision_worker.sh}"
SERIAL_LOG="${SERIAL_LOG:-/tmp/hq-serial.log}"
SUMMARY_JSON="${SUMMARY_JSON:-/tmp/image-scan-summary.json}"
POLL_ATTEMPTS="${POLL_ATTEMPTS:-90}"
POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-10}"
SKIP_IMAGE_CAPTURE="${SKIP_IMAGE_CAPTURE:-false}"
GITHUB_OUTPUT_FILE="${GITHUB_OUTPUT:-/dev/null}"
WRAPPER_SCRIPT="/tmp/hq-startup-wrapper.sh"

PROVISION_B64="$(base64 -w0 "$PROVISION_SCRIPT")"
cat <<EOF > "$WRAPPER_SCRIPT"
#!/bin/bash
set -uo pipefail
STATUS="failed"
echo "${PROVISION_B64}" | base64 -d > /tmp/provision_worker.sh
if /bin/bash /tmp/provision_worker.sh --role '${ROLE}' --git-ref '${GIT_REF}' --max-critical '${MAX_CRITICAL}' > /tmp/provision.log 2>&1; then
  STATUS="ok"
else
  echo "=== HQ_PROVISION_LOG_TAIL_START ===" > /dev/ttyS0 || true
  tail -n 60 /tmp/provision.log > /dev/ttyS0 || true
  echo "=== HQ_PROVISION_LOG_TAIL_END ===" > /dev/ttyS0 || true
fi
rm -f /tmp/provision_worker.sh /tmp/provision.log
if [ -f /etc/hexaqueue/image-scan-summary.json ]; then
  SUMMARY_COMPACT="\$(tr -d '\n ' < /etc/hexaqueue/image-scan-summary.json)"
  echo "HQ_BUILD_SUMMARY=\${SUMMARY_COMPACT}" | tee /dev/ttyS0 || true
fi
echo "HQ_BUILD_STATUS=\${STATUS}" | tee /dev/ttyS0 || true
# Give the runner poll loop time to capture final serial output before poweroff
sync
sleep 20
poweroff
EOF

SUBNET_ARGS=()
if [ -n "${GCP_SUBNET:-}" ]; then
  SUBNET_ARGS+=(--subnet="${GCP_SUBNET}")
fi

echo "==> Launching temporary build VM ${TEMP_VM_NAME} (${GCP_ZONE}, ${GCP_MACHINE_TYPE})..."
gcloud compute instances create "$TEMP_VM_NAME" \
  --project="$GCP_PROJECT_ID" \
  --zone="$GCP_ZONE" \
  --machine-type="$GCP_MACHINE_TYPE" \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=40GB \
  --boot-disk-type=pd-balanced \
  --no-service-account \
  --no-scopes \
  --shielded-secure-boot \
  --metadata=block-project-ssh-keys=TRUE \
  --metadata-from-file="startup-script=${WRAPPER_SCRIPT}" \
  --labels="hq-state=building,hq-trigger=${TRIGGER},hq-role=${ROLE}" \
  "${SUBNET_ARGS[@]}"

echo "==> Waiting for startup provisioner to complete and power off ${TEMP_VM_NAME}..."
: > "$SERIAL_LOG"
OLD_BYTES=0
VM_STATUS=""
for i in $(seq 1 "$POLL_ATTEMPTS"); do
  VM_STATUS="$(gcloud compute instances describe "$TEMP_VM_NAME" \
    --project="$GCP_PROJECT_ID" \
    --zone="$GCP_ZONE" \
    --format="value(status)")"
  if [ "$VM_STATUS" = "RUNNING" ]; then
    if gcloud compute instances get-serial-port-output "$TEMP_VM_NAME" \
      --project="$GCP_PROJECT_ID" \
      --zone="$GCP_ZONE" \
      --port=1 > "${SERIAL_LOG}.tmp" 2> "${SERIAL_LOG}.err"; then
      NEW_BYTES="$(wc -c < "${SERIAL_LOG}.tmp")"
      if [ "$NEW_BYTES" -gt 100 ] && [ "$NEW_BYTES" -ge "$OLD_BYTES" ]; then
        mv "${SERIAL_LOG}.tmp" "$SERIAL_LOG"
        OLD_BYTES="$NEW_BYTES"
      else
        rm -f "${SERIAL_LOG}.tmp"
      fi
      echo "Poll ${i}/${POLL_ATTEMPTS}: status=${VM_STATUS}, serial_bytes=${NEW_BYTES} (saved=${OLD_BYTES})"
    else
      echo "Poll ${i}/${POLL_ATTEMPTS}: status=${VM_STATUS}, serial_err=$(tr '\n' ' ' < "${SERIAL_LOG}.err")"
    fi
  else
    echo "Poll ${i}/${POLL_ATTEMPTS}: status=${VM_STATUS} (saved=${OLD_BYTES})"
  fi
  if [ "$VM_STATUS" = "TERMINATED" ]; then
    break
  fi
  sleep "$POLL_INTERVAL_SECONDS"
done

if [ "$VM_STATUS" != "TERMINATED" ]; then
  echo "ERROR: Timed out waiting for ${TEMP_VM_NAME} to power off (last status=${VM_STATUS})." >&2
  tail -n 120 "$SERIAL_LOG" || true
  exit 1
fi

BUILD_STATUS="$(grep -oE 'HQ_BUILD_STATUS=(ok|failed)' "$SERIAL_LOG" | tail -n 1 | cut -d= -f2 || true)"
SUMMARY_LINE="$(grep -oE 'HQ_BUILD_SUMMARY=\{[^}]+\}' "$SERIAL_LOG" | tail -n 1 | sed 's/^HQ_BUILD_SUMMARY=//' || true)"

if [ -n "$SUMMARY_LINE" ]; then
  echo "$SUMMARY_LINE" > "$SUMMARY_JSON"
  RESOLVED_SHA="$(jq -r '.git_sha // ""' "$SUMMARY_JSON")"
  GIT_SHA_SHORT="${RESOLVED_SHA:0:12}"
  TRIVY_STATUS="$(jq -r '.trivy_status // "unknown"' "$SUMMARY_JSON")"
  TRIVY_CRITICAL="$(jq -r '.critical // 0' "$SUMMARY_JSON")"
  TRIVY_HIGH="$(jq -r '.high // 0' "$SUMMARY_JSON")"
  {
    echo "resolved_sha=${RESOLVED_SHA}"
    echo "git_sha_short=${GIT_SHA_SHORT}"
    echo "trivy_status=${TRIVY_STATUS}"
    echo "trivy_critical=${TRIVY_CRITICAL}"
    echo "trivy_high=${TRIVY_HIGH}"
  } >> "$GITHUB_OUTPUT_FILE"
fi

if [ "$BUILD_STATUS" != "ok" ] || [ -z "$SUMMARY_LINE" ]; then
  echo "ERROR: Golden image provisioning failed (HQ_BUILD_STATUS=${BUILD_STATUS:-missing})." >&2
  tail -n 120 "$SERIAL_LOG" || true
  exit 1
fi

echo "==> Provisioning succeeded: $(cat "$SUMMARY_JSON")"

if [ "$SKIP_IMAGE_CAPTURE" = "true" ]; then
  echo "==> SKIP_IMAGE_CAPTURE=true; skipping custom image creation."
  exit 0
fi

IMAGE_NAME="hq-${ROLE}-${GIT_SHA_SHORT}-${BUILD_DATE_LABEL}"
echo "==> Capturing immutable GCP candidate image ${IMAGE_NAME}..."
gcloud compute images create "$IMAGE_NAME" \
  --project="$GCP_PROJECT_ID" \
  --source-disk="$TEMP_VM_NAME" \
  --source-disk-zone="$GCP_ZONE" \
  --storage-location="$GCP_REGION" \
  --description="Hexaqueue ${ROLE} golden image candidate (${GIT_SHA_SHORT}, trigger=${TRIGGER}, trivy=${TRIVY_STATUS})" \
  --labels="hq-state=candidate,hq-trigger=${TRIGGER},hq-role=${ROLE},git-sha=${GIT_SHA_SHORT},build-date=${BUILD_DATE_LABEL},trivy-status=${TRIVY_STATUS},trivy-critical=${TRIVY_CRITICAL},trivy-high=${TRIVY_HIGH}"

echo "image_name=${IMAGE_NAME}" >> "$GITHUB_OUTPUT_FILE"
echo "==> Created candidate image ${IMAGE_NAME}."
