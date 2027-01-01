#!/bin/bash
set -euo pipefail

# Build an immutable OCI Custom Image worker golden-image candidate using a
# temporary Compute instance + cloud-init user_data + serial-console protocol
# (zero SSH/bastion needed). Never modifies the active image pointer or live pools.
#
# Required env vars:
#   OCI_COMPARTMENT_OCID, OCI_SUBNET_OCID, OCI_AVAILABILITY_DOMAIN,
#   OCI_SOURCE_IMAGE_OCID, OCI_SHAPE, OCI_ARCH (arm64|amd64),
#   ROLE, TRIGGER, GIT_REF, MAX_CRITICAL, BUILD_DATE_LABEL
# Optional env vars:
#   OCI_OCPUS (default: 2), OCI_MEMORY_GBS (default: 12),
#   OCI_REGION (default: us-phoenix-1), OCI_NSG_ID (optional NSG OCID),
#   PROVISION_SCRIPT (default: deploy/scripts/provision_worker.sh),
#   GITHUB_OUTPUT, SERIAL_LOG (default: /tmp/hq-oci-serial.log),
#   SUMMARY_JSON (default: /tmp/oci-image-scan-summary.json),
#   POLL_ATTEMPTS (default: 90), POLL_INTERVAL_SECONDS (default: 10),
#   SKIP_IMAGE_CAPTURE (default: false)

PROVISION_SCRIPT="${PROVISION_SCRIPT:-deploy/scripts/provision_worker.sh}"
OCI_OCPUS="${OCI_OCPUS:-2}"
OCI_MEMORY_GBS="${OCI_MEMORY_GBS:-12}"
OCI_REGION="${OCI_REGION:-us-phoenix-1}"
OCI_NSG_ID="${OCI_NSG_ID:-}"
SERIAL_LOG="${SERIAL_LOG:-/tmp/hq-oci-serial.log}"
SUMMARY_JSON="${SUMMARY_JSON:-/tmp/oci-image-scan-summary.json}"
POLL_ATTEMPTS="${POLL_ATTEMPTS:-90}"
POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-10}"
SKIP_IMAGE_CAPTURE="${SKIP_IMAGE_CAPTURE:-false}"
GITHUB_OUTPUT_FILE="${GITHUB_OUTPUT:-/dev/null}"
WRAPPER_SCRIPT="/tmp/hq-oci-startup-wrapper.sh"
TEMP_VM_NAME="hq-img-build-${OCI_ARCH}-${BUILD_DATE_LABEL}"
TEMP_INSTANCE_OCID=""

cleanup() {
  if [ -n "$TEMP_INSTANCE_OCID" ]; then
    echo "==> Terminating temporary OCI build instance ${TEMP_INSTANCE_OCID}..."
    oci compute instance terminate \
      --instance-id "$TEMP_INSTANCE_OCID" \
      --preserve-boot-volume false \
      --force >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

PROVISION_B64="$(base64 -w0 "$PROVISION_SCRIPT")"
cat <<EOF > "$WRAPPER_SCRIPT"
#!/bin/bash
set -uo pipefail
SERIAL_DEV="/dev/ttyS0"
if [ -e /dev/ttyAMA0 ]; then
  SERIAL_DEV="/dev/ttyAMA0"
fi
STATUS="failed"
echo "${PROVISION_B64}" | base64 -d > /tmp/provision_worker.sh
if /bin/bash /tmp/provision_worker.sh --role '${ROLE}' --git-ref '${GIT_REF}' --max-critical '${MAX_CRITICAL}' > /tmp/provision.log 2>&1; then
  STATUS="ok"
else
  {
    echo "=== HQ_PROVISION_LOG_TAIL_START ==="
    tail -n 60 /tmp/provision.log || true
    echo "=== HQ_PROVISION_LOG_TAIL_END ==="
  } | tee "\$SERIAL_DEV" || true
fi
rm -f /tmp/provision_worker.sh /tmp/provision.log
if [ -f /etc/hexaqueue/image-scan-summary.json ]; then
  SUMMARY_COMPACT="\$(tr -d '\n ' < /etc/hexaqueue/image-scan-summary.json)"
  echo "HQ_BUILD_SUMMARY=\${SUMMARY_COMPACT}" | tee "\$SERIAL_DEV" || true
fi
echo "HQ_BUILD_STATUS=\${STATUS}" | tee "\$SERIAL_DEV" || true
sync
sleep 10
poweroff
EOF

echo "==> Launching temporary OCI build instance ${TEMP_VM_NAME} (${OCI_SHAPE}, ${OCI_ARCH})..."
LAUNCH_ARGS=(
  --compartment-id "$OCI_COMPARTMENT_OCID"
  --availability-domain "$OCI_AVAILABILITY_DOMAIN"
  --subnet-id "$OCI_SUBNET_OCID"
  --image-id "$OCI_SOURCE_IMAGE_OCID"
  --shape "$OCI_SHAPE"
  --shape-config "{\"ocpus\":${OCI_OCPUS},\"memoryInGBs\":${OCI_MEMORY_GBS}}"
  --display-name "$TEMP_VM_NAME"
  --assign-public-ip true
  --user-data-file "$WRAPPER_SCRIPT"
  --freeform-tags "{\"hq-state\":\"building\",\"hq-trigger\":\"${TRIGGER}\",\"hq-role\":\"${ROLE}\",\"hq-arch\":\"${OCI_ARCH}\"}"
  --query 'data.id'
  --raw-output
)
if [ -n "$OCI_NSG_ID" ]; then
  LAUNCH_ARGS+=(--nsg-ids "[\"${OCI_NSG_ID}\"]")
fi
TEMP_INSTANCE_OCID="$(oci compute instance launch "${LAUNCH_ARGS[@]}")"
echo "temp_instance_ocid=${TEMP_INSTANCE_OCID}" >> "$GITHUB_OUTPUT_FILE"
echo "==> Launched instance ${TEMP_INSTANCE_OCID}"

echo "==> Waiting for startup provisioner to complete (polling lifecycle & console)..."
VM_STATE=""
BUILD_STATUS=""
SUMMARY_LINE=""
fetch_console_log() {
  local ch_id ch_state
  ch_id="$(oci compute console-history capture \
    --instance-id "$TEMP_INSTANCE_OCID" \
    --display-name "${TEMP_VM_NAME}-console-${1:-final}" \
    --query 'data.id' \
    --raw-output 2>/dev/null || true)"
  [ -z "$ch_id" ] && return 0
  for _ in $(seq 1 15); do
    ch_state="$(oci compute console-history get \
      --instance-console-history-id "$ch_id" \
      --query 'data."lifecycle-state"' \
      --raw-output 2>/dev/null || true)"
    [ "$ch_state" = "SUCCEEDED" ] && break
    sleep 3
  done
  oci compute console-history get-content \
    --instance-console-history-id "$ch_id" \
    --length 1000000 \
    --file "$SERIAL_LOG" >/dev/null 2>&1 || true
  BUILD_STATUS="$(grep -oE 'HQ_BUILD_STATUS=(ok|failed)' "$SERIAL_LOG" | tail -n 1 | cut -d= -f2 || true)"
  SUMMARY_LINE="$(grep -oE 'HQ_BUILD_SUMMARY=\{[^}]+\}' "$SERIAL_LOG" | tail -n 1 | sed 's/^HQ_BUILD_SUMMARY=//' || true)"
}

for i in $(seq 1 "$POLL_ATTEMPTS"); do
  VM_STATE="$(oci compute instance get \
    --instance-id "$TEMP_INSTANCE_OCID" \
    --query 'data."lifecycle-state"' \
    --raw-output)"
  echo "Poll ${i}/${POLL_ATTEMPTS}: state=${VM_STATE}"
  if [ "$VM_STATE" = "STOPPED" ]; then
    break
  fi
  if [ "$VM_STATE" = "TERMINATED" ] || [ "$VM_STATE" = "TERMINATING" ]; then
    echo "ERROR: Temporary instance entered unexpected state '${VM_STATE}'." >&2
    exit 1
  fi
  # Guest OS poweroff on OCI leaves lifecycle-state=RUNNING; check console every 3 polls.
  if [ "$VM_STATE" = "RUNNING" ] && [ $((i % 3)) -eq 0 ]; then
    fetch_console_log "$i"
    if [ -n "$BUILD_STATUS" ] || grep -q "reboot: Power down" "$SERIAL_LOG" 2>/dev/null; then
      echo "==> Detected completion marker in console (status=${BUILD_STATUS:-powered-off}); stopping instance..."
      oci compute instance action \
        --instance-id "$TEMP_INSTANCE_OCID" \
        --action STOP \
        --wait-for-state STOPPED >/dev/null 2>&1 || true
      VM_STATE="$(oci compute instance get \
        --instance-id "$TEMP_INSTANCE_OCID" \
        --query 'data."lifecycle-state"' \
        --raw-output)"
      break
    fi
  fi
  sleep "$POLL_INTERVAL_SECONDS"
done

if [ "$VM_STATE" != "STOPPED" ]; then
  echo "ERROR: Timed out waiting for ${TEMP_INSTANCE_OCID} to stop (last state=${VM_STATE})." >&2
  exit 1
fi

if [ -z "$BUILD_STATUS" ]; then
  echo "==> Capturing final OCI console history output..."
  fetch_console_log "final"
fi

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
  echo "ERROR: OCI golden image provisioning failed (HQ_BUILD_STATUS=${BUILD_STATUS:-missing})." >&2
  tail -n 120 "$SERIAL_LOG" || true
  exit 1
fi

echo "==> Provisioning succeeded: $(cat "$SUMMARY_JSON")"

if [ "$SKIP_IMAGE_CAPTURE" = "true" ]; then
  echo "==> SKIP_IMAGE_CAPTURE=true; skipping OCI custom image creation."
  exit 0
fi

IMAGE_NAME="hq-${ROLE}-${OCI_ARCH}-${GIT_SHA_SHORT}-${BUILD_DATE_LABEL}"
echo "==> Capturing immutable OCI custom image ${IMAGE_NAME}..."
IMAGE_OCID="$(oci compute image create \
  --compartment-id "$OCI_COMPARTMENT_OCID" \
  --instance-id "$TEMP_INSTANCE_OCID" \
  --display-name "$IMAGE_NAME" \
  --freeform-tags "{\"hq-state\":\"candidate\",\"hq-trigger\":\"${TRIGGER}\",\"hq-role\":\"${ROLE}\",\"hq-arch\":\"${OCI_ARCH}\",\"git-sha\":\"${GIT_SHA_SHORT}\",\"build-date\":\"${BUILD_DATE_LABEL}\",\"trivy-status\":\"${TRIVY_STATUS}\",\"trivy-critical\":\"${TRIVY_CRITICAL}\",\"trivy-high\":\"${TRIVY_HIGH}\",\"hq-region\":\"${OCI_REGION}\"}" \
  --wait-for-state AVAILABLE \
  --query 'data.id' \
  --raw-output)"

{
  echo "image_name=${IMAGE_NAME}"
  echo "image_ocid=${IMAGE_OCID}"
} >> "$GITHUB_OUTPUT_FILE"
echo "==> Created OCI candidate image ${IMAGE_NAME} (${IMAGE_OCID})."
