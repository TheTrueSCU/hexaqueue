"""Automated daily log anomaly & performance digest for Hexaqueue services.

Notes/Architectural Intent:
    Pure-stdlib two-stage SRE helper for ``hq-primary-vnic``:
    1. Deterministically collects ``journalctl`` output across ``hexaqueue``,
       ``hexaqueue-dashboard``, and ``hexaqueue-worker``, redacts secrets/IPs,
       and computes status counts, latency percentiles, reconnect rates, and
       deduplicated error templates.
    2. Fast-exits with zero API calls when all metrics stay within thresholds
       and ``--weekly`` is not set. Otherwise calls Gemini Flash (via
       ``GEMINI_API_KEY`` and configurable ``--model`` / ``HEXAQUEUE_DIGEST_MODEL``)
       to correlate cross-service anomalies and updates a single rolling
       ``--state open`` GitHub issue.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import urllib.request
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_UNITS = ("hexaqueue", "hexaqueue-dashboard", "hexaqueue-worker")
DEFAULT_REPO = "TheTrueSCU/hexaqueue"
DEFAULT_ISSUE_TITLE = "ops(digest): live controller log anomaly & performance digest"
DEFAULT_MODEL = "gemini-3.8-flash"

_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*")
_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(authorization|x-hexaqueue-admin-token|x-hexaqueue-token|"
    r"x-hub-signature-256|x-gitlab-token|cookie|set-cookie)\s*[:=]\s*[^\s,;\"']+"
)
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|code|secret|sig|signature|password|api_key)=)[^&\s\"']+"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)
_LONG_HEX_RE = re.compile(r"\b[0-9a-f]{32,}\b", re.IGNORECASE)
_TIMESTAMP_PREFIX_RE = re.compile(
    r"^[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\S+\s+\S+?:\s*"
)
_HTTP_STATUS_RE = re.compile(
    r'"\s*(\d{3})\s+(?:OK|Unauthorized|Not Found|Forbidden|'
    r"Internal Server Error|Bad Gateway|Service Unavailable|[A-Za-z ]+)\b"
)
_LATENCY_PAREN_RE = re.compile(r"->\s*\d{3}\s*\((\d+(?:\.\d+)?)ms\)")
_DURATION_MS_RE = re.compile(r'"duration_ms"\s*:\s*(\d+(?:\.\d+)?)')
_ERROR_LINE_RE = re.compile(
    r"\b(ERROR|CRITICAL|Traceback|Exception|InterfaceError|TimeoutError|"
    r"RuntimeError|500 Internal Server Error|Client has been deleted|"
    r"not ready after)\b"
)
_WS_CONNECT_RE = re.compile(r"WebSocket /_nicegui_ws/socket\.io/")


@dataclass(frozen=True)
class DigestThresholds:
    """Deterministic anomaly thresholds triggering a Gemini Flash digest.

    Notes/Architectural Intent:
        Encodes conservative SRE defaults as an immutable value object so
        routine zero-anomaly days fast-exit with zero outbound LLM API calls.
    """

    max_5xx: int = 0
    max_401: int = 5
    max_errors: int = 0
    max_ws_reconnects: int = 12
    max_p95_ms: float = 500.0
    max_p99_ms: float = 1500.0


def redact_line(line: str) -> str:
    """Scrub tokens, auth headers, query secrets, long hex digests, and IPv4 addresses.

    Args:
        line: Raw log line from ``journalctl``.

    Returns:
        Redacted log line safe for external LLM summarization.

    Notes/Architectural Intent:
        Applies deterministic regex sanitization before any log template leaves
        the controller host for external LLM summarization.
    """
    cleaned = _BEARER_RE.sub(r"\1 [REDACTED]", line)
    cleaned = _HEADER_SECRET_RE.sub(r"\1: [REDACTED]", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _LONG_HEX_RE.sub("[HEX]", cleaned)
    return _IPV4_RE.sub("[IP]", cleaned)


def normalize_template(line: str) -> str:
    """Collapse variable tokens (timestamps, UUIDs, numbers) into a deduplication key.

    Args:
        line: Raw or redacted log line.

    Returns:
        Normalized template string suitable for frequency counting.

    Notes/Architectural Intent:
        Redacts before collapsing variable fields and caps output at 220 chars
        to keep deduplication keys idempotent and bounded for LLM prompts.
    """
    text = redact_line(line.strip())
    text = _TIMESTAMP_PREFIX_RE.sub("", text)
    text = _UUID_RE.sub("<UUID>", text)
    text = re.sub(r"\b\d+(?:\.\d+)?ms\b", "<MS>", text)
    text = re.sub(r"\b\d+\b", "<N>", text)
    return text[:220]


def percentile(values: Sequence[float], pct: float) -> float:
    """Compute nearest-rank percentile for a numeric sequence.

    Args:
        values: Sample measurements (e.g., request latencies in ms).
        pct: Percentile in ``[0.0, 100.0]``.

    Returns:
        Computed percentile value, or ``0.0`` when ``values`` is empty.

    Notes/Architectural Intent:
        Uses pure-stdlib nearest-rank indexing to avoid pulling NumPy into the
        lightweight systemd SRE helper script.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil((pct / 100.0) * len(ordered)))
    return round(ordered[min(rank, len(ordered)) - 1], 2)


def analyze_logs(
    unit_logs: Mapping[str, str],
    *,
    thresholds: DigestThresholds | None = None,
    top_templates: int = 10,
) -> dict[str, Any]:
    """Aggregate per-unit logs into a compact redacted JSON digest and anomaly list.

    Args:
        unit_logs: Mapping of systemd unit name to raw ``journalctl`` stdout text.
        thresholds: Optional threshold overrides for anomaly detection.
        top_templates: Maximum number of deduplicated error templates per unit.

    Returns:
        Structured dictionary containing per-unit summaries and ``anomalies``.

    Notes/Architectural Intent:
        Separates deterministic log aggregation from optional LLM summarization
        so callers and tests can inspect exact anomaly triggers without network I/O.
    """
    limits = thresholds or DigestThresholds()
    units_summary: dict[str, Any] = {}
    anomalies: list[str] = []

    for unit, raw_text in sorted(unit_logs.items()):
        status_counts: Counter[str] = Counter()
        error_templates: Counter[str] = Counter()
        latencies_ms: list[float] = []
        ws_connects = 0
        deleted_client_warnings = 0
        error_lines = 0
        total_lines = 0

        for line in raw_text.splitlines():
            if not line.strip():
                continue
            total_lines += 1
            if _WS_CONNECT_RE.search(line):
                ws_connects += 1
            if "Client has been deleted" in line:
                deleted_client_warnings += 1

            status_match = _HTTP_STATUS_RE.search(line)
            if status_match:
                code = status_match.group(1)
                if code in ("401", "404", "500", "502", "503"):
                    status_counts[code] += 1

            lat_match = _LATENCY_PAREN_RE.search(line) or _DURATION_MS_RE.search(line)
            if lat_match:
                latencies_ms.append(float(lat_match.group(1)))

            if _ERROR_LINE_RE.search(line):
                error_lines += 1
                error_templates[normalize_template(line)] += 1

        p50 = percentile(latencies_ms, 50.0)
        p95 = percentile(latencies_ms, 95.0)
        p99 = percentile(latencies_ms, 99.0)
        count_5xx = status_counts["500"] + status_counts["502"] + status_counts["503"]
        count_401 = status_counts["401"]

        if count_5xx > limits.max_5xx:
            anomalies.append(f"{unit}: {count_5xx} HTTP 5xx responses")
        if count_401 > limits.max_401:
            anomalies.append(f"{unit}: {count_401} HTTP 401 responses")
        if error_lines > limits.max_errors:
            anomalies.append(f"{unit}: {error_lines} error/exception log lines")
        if ws_connects > limits.max_ws_reconnects:
            anomalies.append(
                f"{unit}: {ws_connects} WebSocket (re)connections "
                f"(threshold {limits.max_ws_reconnects})"
            )
        if deleted_client_warnings > 0:
            anomalies.append(
                f"{unit}: {deleted_client_warnings} deleted-client warnings"
            )
        if p95 > limits.max_p95_ms:
            anomalies.append(f"{unit}: p95 latency {p95}ms > {limits.max_p95_ms}ms")
        if p99 > limits.max_p99_ms:
            anomalies.append(f"{unit}: p99 latency {p99}ms > {limits.max_p99_ms}ms")

        units_summary[unit] = {
            "total_lines": total_lines,
            "status_counts": dict(sorted(status_counts.items())),
            "latency_ms": {
                "samples": len(latencies_ms),
                "p50": p50,
                "p95": p95,
                "p99": p99,
            },
            "ws_connects": ws_connects,
            "deleted_client_warnings": deleted_client_warnings,
            "error_lines": error_lines,
            "top_error_templates": [
                {"template": tmpl, "count": count}
                for tmpl, count in error_templates.most_common(top_templates)
            ],
        }

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "anomalies": anomalies,
        "units": units_summary,
    }


def collect_journald_logs(
    units: Sequence[str],
    *,
    since: str = "24 hours ago",
) -> dict[str, str]:
    """Fetch journald text for each systemd unit without raising on empty output.

    Args:
        units: Systemd unit names (with or without ``.service`` suffix).
        since: Value passed to ``journalctl --since``.

    Returns:
        Mapping of unit name to stdout text.

    Notes/Architectural Intent:
        Fails closed to an empty string per unit when ``journalctl`` is missing
        or times out so partial host issues never crash the daily digest timer.
    """
    logs: dict[str, str] = {}
    for unit in units:
        try:
            proc = subprocess.run(
                ["journalctl", "-u", f"{unit}.service", "--since", since, "--no-pager"],
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
            logs[unit] = proc.stdout if proc.returncode == 0 else ""
        except (subprocess.TimeoutExpired, FileNotFoundError):
            logs[unit] = ""
    return logs


def call_gemini_flash(
    digest: Mapping[str, Any],
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
) -> str:
    """Send a redacted JSON digest to Gemini Flash and return markdown triage text.

    Args:
        digest: Redacted summary produced by :func:`analyze_logs`.
        api_key: Gemini API key.
        model: Gemini model identifier.

    Returns:
        Markdown analysis returned by Gemini.
    """
    prompt = (
        "You are an SRE reviewing a redacted daily log digest for Hexaqueue "
        "(controller, NiceGUI dashboard, and worker). Correlate cross-service "
        "anomalies, separate harmless restart noise from real regressions, and "
        "output concise GitHub-flavored markdown with: Summary, Root-Cause "
        "Hypotheses, and Recommended Next Checks.\n\n"
        f"Digest JSON:\n```json\n{json.dumps(digest, indent=2)}\n```"
    )
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8"))
    candidates = payload.get("candidates") or []
    if not candidates:
        return "No analysis returned by Gemini."
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return "\n".join(str(p.get("text", "")) for p in parts).strip()


def upsert_rolling_issue(repo: str, title: str, body: str) -> str:
    """Create or update a single open rolling GitHub issue via ``gh``.

    Args:
        repo: Target ``owner/repo`` slug.
        title: Exact title used to find an existing open rolling issue.
        body: Markdown body content.

    Returns:
        URL or identifier reported by ``gh``.
    """
    list_proc = subprocess.run(
        [
            "gh",
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--search",
            f'in:title "{title}"',
            "--json",
            "number,title,url",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    existing = [
        item
        for item in json.loads(list_proc.stdout or "[]")
        if item.get("title") == title
    ]
    if existing:
        number = str(existing[0]["number"])
        subprocess.run(
            ["gh", "issue", "comment", number, "--repo", repo, "--body", body],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return str(existing[0].get("url", number))

    create_proc = subprocess.run(
        [
            "gh",
            "issue",
            "create",
            "--repo",
            repo,
            "--title",
            title,
            "--body",
            body,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return create_proc.stdout.strip()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for automated daily log anomaly & performance digests."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--unit",
        action="append",
        dest="units",
        help="Systemd unit to scan (repeatable). Defaults to Hexaqueue core units.",
    )
    parser.add_argument("--since", default="24 hours ago")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--title", default=DEFAULT_ISSUE_TITLE)
    parser.add_argument(
        "--model",
        default=os.environ.get("HEXAQUEUE_DIGEST_MODEL", DEFAULT_MODEL),
        help=(
            "Gemini model ID (defaults to HEXAQUEUE_DIGEST_MODEL or "
            f"'{DEFAULT_MODEL}')."
        ),
    )
    parser.add_argument(
        "--weekly",
        action="store_true",
        help="Always call Gemini even when no thresholds were breached.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print redacted digest JSON without calling Gemini or GitHub.",
    )
    parser.add_argument(
        "--input-file",
        type=Path,
        help="Read synthetic logs from a local file instead of journalctl.",
    )
    args = parser.parse_args(argv)

    units = tuple(args.units) if args.units else DEFAULT_UNITS
    if args.input_file is not None:
        unit_logs = {units[0]: args.input_file.read_text(encoding="utf-8")}
    else:
        unit_logs = collect_journald_logs(units, since=args.since)

    digest = analyze_logs(unit_logs)
    if args.dry_run:
        sys.stdout.write(json.dumps(digest, indent=2) + "\n")
        return 0

    if not digest["anomalies"] and not args.weekly:
        sys.stdout.write("No anomalies detected; skipping Gemini call.\n")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        sys.stderr.write("GEMINI_API_KEY is required when anomalies are detected.\n")
        return 1

    analysis = call_gemini_flash(digest, api_key=api_key, model=args.model)
    anomaly_bullets = "\n".join(f"- {a}" for a in digest["anomalies"]) or (
        "- None (weekly digest)"
    )
    body = (
        f"### Automated Log Digest ({digest['generated_at']})\n\n"
        f"**Detected Anomalies:**\n{anomaly_bullets}\n\n"
        f"{analysis}\n"
    )
    url = upsert_rolling_issue(args.repo, args.title, body)
    sys.stdout.write(f"Updated rolling issue: {url}\n")
    return 0


__all__ = [
    "analyze_logs",
    "call_gemini_flash",
    "collect_journald_logs",
    "DigestThresholds",
    "main",
    "normalize_template",
    "percentile",
    "redact_line",
    "upsert_rolling_issue",
]


if __name__ == "__main__":
    raise SystemExit(main())
