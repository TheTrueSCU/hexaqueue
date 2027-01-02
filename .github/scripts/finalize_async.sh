#!/usr/bin/env bash
set -euo pipefail

REPO="${GITHUB_REPOSITORY:-}"
if [ -z "$REPO" ]; then
  echo "::error::Missing GITHUB_REPOSITORY."
  exit 1
fi

if [ -z "${HEAD_SHA:-}" ]; then
  echo "::error::Missing head-sha for Commit Status reporting."
  exit 1
fi

skip_cancelled() {
  local reason="$1"
  echo "⏭️ ${reason}; skipping ${STATUS_CONTEXT} status update and PR comment."
  echo "final_state=skipped" >> "$GITHUB_OUTPUT"
  echo "final-state=skipped" >> "$GITHUB_OUTPUT"
  echo "failed_jobs=0" >> "$GITHUB_OUTPUT"
  echo "failed-jobs=0" >> "$GITHUB_OUTPUT"
  {
    echo "### Async CI Finalization (ADR-009)"
    echo ""
    echo "- **CI Run**: \`${GH_RUN_ID:-n/a}\`"
    echo "- **Hexaqueue Run**: \`${HQ_RUN_ID:-n/a}\` (\`${HQ_STATUS}\`)"
    echo "- **Status Context**: \`${STATUS_CONTEXT}\` → \`skipped\` (${reason})"
  } >> "$GITHUB_STEP_SUMMARY"
  exit 0
}

if [ "${HQ_STATUS:-}" = "CANCELLED" ]; then
  skip_cancelled "Hexaqueue run was cancelled"
fi

failed_jobs=0
in_progress_jobs=0
timed_out="false"
if [ "${VERIFY_PART1:-true}" = "true" ]; then
  if [ -z "${GH_RUN_ID:-}" ]; then
    echo "::error::Missing gh-run-id while verify-part1-jobs=true."
    exit 1
  fi

  run_meta=$(gh api "repos/${REPO}/actions/runs/${GH_RUN_ID}" --jq '[(.conclusion // ""), (.pull_requests[0].number // "" | tostring)] | "\(.[0]) \(.[1])"')
  read -r run_conclusion run_pr_num <<< "$run_meta"
  if [ "$run_conclusion" = "cancelled" ]; then
    skip_cancelled "Originating GitHub Actions run ${GH_RUN_ID} was cancelled/superseded"
  fi

  pr_num="${INPUT_PR:-${run_pr_num:-}}"
  if [ -n "$pr_num" ]; then
    current_pr_sha=$(gh api "repos/${REPO}/pulls/${pr_num}" --jq '.head.sha // ""' 2>/dev/null || true)
    if [ -n "$current_pr_sha" ] && [ "$current_pr_sha" != "$HEAD_SHA" ]; then
      skip_cancelled "Commit ${HEAD_SHA:0:7} was superseded by ${current_pr_sha:0:7} on PR #${pr_num}"
    fi
  fi

  poll_interval="${POLL_INTERVAL_SECONDS:-15}"
  poll_timeout="${POLL_TIMEOUT_SECONDS:-900}"
  elapsed=0

  while true; do
    counts=$(gh api --paginate --slurp "repos/${REPO}/actions/runs/${GH_RUN_ID}/jobs?per_page=100" \
      | jq -r '[
        ([.[].jobs[] | select(.name != "CI Success (All Required Checks)" and .name != "ci-success" and .status != "completed")] | length),
        ([.[].jobs[] | select(.name != "CI Success (All Required Checks)" and .name != "ci-success" and .conclusion != "success" and .conclusion != "skipped" and .conclusion != null)] | length)
      ] | "\(.[0]) \(.[1])"')
    read -r in_progress_jobs failed_jobs <<< "$counts"
    if [ "${in_progress_jobs:-0}" -eq 0 ]; then
      break
    fi
    if [ "$elapsed" -ge "$poll_timeout" ]; then
      timed_out="true"
      echo "::warning::Timed out after ${elapsed}s waiting for ${in_progress_jobs} sibling job(s) in run ${GH_RUN_ID}."
      break
    fi
    echo "⏳ Waiting ${poll_interval}s for ${in_progress_jobs} in-progress sibling job(s) in run ${GH_RUN_ID}..."
    sleep "$poll_interval"
    elapsed=$((elapsed + poll_interval))
  done

  if [ "${failed_jobs:-0}" -gt 0 ]; then
    run_conclusion=$(gh api "repos/${REPO}/actions/runs/${GH_RUN_ID}" --jq '.conclusion // ""')
    if [ "$run_conclusion" = "cancelled" ]; then
      skip_cancelled "Originating GitHub Actions run ${GH_RUN_ID} was cancelled/superseded"
    fi
  fi
fi

final_state="success"
status_desc="CI + Hexaqueue (${HQ_STATUS})"
if [ "$failed_jobs" -gt 0 ] || { [ "${HQ_STATUS:-}" != "COMPLETED" ] && [ "${HQ_STATUS:-}" != "SUCCEEDED" ]; }; then
  final_state="failure"
  fail_detail=""
  if [ -n "${HQ_RESULTS_JSON:-}" ] && command -v jq >/dev/null 2>&1; then
    fail_detail=$(printf '%s' "$HQ_RESULTS_JSON" | jq -r '
      if type == "array" then
        (map(select((.status // "" | ascii_upcase) | IN("FAILED","FAILURE","ERROR","TIMED_OUT","CANCELLED","CANCELED"))) | first)
        | if . == null then "" else ((.id // .slice_id // "slice") + (if (.error // "") != "" then ": " + .error else "" end)) end
      else "" end
    ' 2>/dev/null || true)
  fi
  if [ -z "$fail_detail" ] && [ -n "${HQ_SUMMARY:-}" ]; then
    fail_detail="$HQ_SUMMARY"
  fi
  if [ -n "$fail_detail" ]; then
    status_desc="CI + Hexaqueue (${HQ_STATUS}) - ${fail_detail}"
  fi
elif [ "$timed_out" = "true" ] && [ "${in_progress_jobs:-0}" -gt 0 ]; then
  final_state="pending"
  status_desc="Timed out waiting for ${in_progress_jobs} sibling job(s) in run ${GH_RUN_ID}"
fi
status_desc="${status_desc:0:140}"

target_url="${HQ_DETAILS_URL:-}"
if [ -z "$target_url" ] && [ -n "${GITHUB_RUN_ID:-}" ]; then
  target_url="${GITHUB_SERVER_URL:-https://github.com}/${REPO}/actions/runs/${GITHUB_RUN_ID}"
fi

echo "final_state=${final_state}" >> "$GITHUB_OUTPUT"
echo "final-state=${final_state}" >> "$GITHUB_OUTPUT"
echo "failed_jobs=${failed_jobs}" >> "$GITHUB_OUTPUT"
echo "failed-jobs=${failed_jobs}" >> "$GITHUB_OUTPUT"
echo "timed_out=${timed_out}" >> "$GITHUB_OUTPUT"

status_args=(
  "repos/${REPO}/statuses/${HEAD_SHA}"
  -f state="$final_state"
  -f context="$STATUS_CONTEXT"
  -f description="$status_desc"
)
if [ -n "$target_url" ]; then
  status_args+=(-f target_url="$target_url")
fi
gh api "${status_args[@]}"

{
  echo "### Async CI Finalization (ADR-009)"
  echo ""
  echo "- **CI Run**: \`${GH_RUN_ID:-n/a}\` (failed jobs: \`${failed_jobs}\`, in-progress: \`${in_progress_jobs}\`, timed out: \`${timed_out}\`)"
  echo "- **Hexaqueue Run**: \`${HQ_RUN_ID:-n/a}\` (\`${HQ_STATUS}\`)"
  if [ -n "${HQ_SUMMARY:-}" ]; then
    echo "- **Summary**: ${HQ_SUMMARY}"
  fi
  if [ -n "$target_url" ]; then
    echo "- **Details**: ${target_url}"
  fi
  echo "- **Status Context**: \`${STATUS_CONTEXT}\` → \`${final_state}\` (${status_desc})"
} >> "$GITHUB_STEP_SUMMARY"

if [ "$final_state" = "failure" ]; then
  exit 1
fi
