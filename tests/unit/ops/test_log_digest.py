"""Unit tests for deploy/scripts/log_digest.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[3] / "deploy" / "scripts" / "log_digest.py"
)
_SPEC = importlib.util.spec_from_file_location("log_digest", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
log_digest = importlib.util.module_from_spec(_SPEC)
sys.modules["log_digest"] = log_digest
_SPEC.loader.exec_module(log_digest)


def test_default_model_is_gemini_38_flash() -> None:
    assert log_digest.DEFAULT_MODEL == "gemini-3.8-flash"


def test_redact_line_scrubs_secrets_and_ips() -> None:
    raw = (
        "10.0.3.62 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc "
        "X-Hexaqueue-Admin-Token=supersecret "
        "https://example.com/cb?code=oauth123&token=tok456 "
        "sha256=" + "a" * 64
    )
    redacted = log_digest.redact_line(raw)
    assert "10.0.3.62" not in redacted
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "supersecret" not in redacted
    assert "oauth123" not in redacted
    assert "tok456" not in redacted
    assert "a" * 64 not in redacted
    assert "[IP]" in redacted
    assert "[REDACTED]" in redacted
    assert "[HEX]" in redacted


def test_normalize_template_collapses_dynamic_fields() -> None:
    a = "Dec 28 04:51:26 hq uv[1]: GET /v1/jobs/550e8400-e29b-41d4-a716-446655440000 -> 200 (12.4ms)"
    b = "Dec 28 04:52:01 hq uv[2]: GET /v1/jobs/123e4567-e89b-12d3-a456-426614174000 -> 200 (48.9ms)"
    assert log_digest.normalize_template(a) == log_digest.normalize_template(b)


def test_percentile_math() -> None:
    assert log_digest.percentile([], 95.0) == 0.0
    samples = [10.0, 20.0, 30.0, 40.0, 100.0]
    assert log_digest.percentile(samples, 50.0) == 30.0
    assert log_digest.percentile(samples, 95.0) == 100.0


def test_analyze_logs_clean_has_no_anomalies() -> None:
    logs = {
        "hexaqueue": (
            'INFO: 127.0.0.1:42960 - "GET /health HTTP/1.1" 200 OK\n'
            "INFO POST /worker/node-1/heartbeat HTTP/1.1 -> 200 (28.5ms)\n"
        )
    }
    digest = log_digest.analyze_logs(logs)
    assert digest["anomalies"] == []
    assert digest["units"]["hexaqueue"]["latency_ms"]["p50"] == 28.5


def test_analyze_logs_detects_anomalies() -> None:
    logs = {
        "hexaqueue-dashboard": (
            'INFO: 100.93.157.52:0 - "GET /dashboard/events HTTP/1.1" 401 Unauthorized\n'
            * 6
            + 'INFO: 100.93.157.52:0 - "GET /dashboard/ui HTTP/1.1" 500 Internal Server Error\n'
            + "Client has been deleted but is still being used.\n"
            + "INFO WebSocket /_nicegui_ws/socket.io/?client_id=abc\n" * 13
        )
    }
    digest = log_digest.analyze_logs(logs)
    anomalies = "\n".join(digest["anomalies"])
    assert "HTTP 5xx" in anomalies
    assert "HTTP 401" in anomalies
    assert "deleted-client" in anomalies
    assert "WebSocket" in anomalies


def test_main_fast_exits_without_gemini_when_clean(tmp_path: Path, capsys: Any) -> None:
    sample = tmp_path / "clean.log"
    sample.write_text('INFO: 127.0.0.1:1 - "GET /health HTTP/1.1" 200 OK\n')
    with patch.object(log_digest, "call_gemini_flash") as mock_gemini:
        rc = log_digest.main(["--input-file", str(sample)])
    assert rc == 0
    assert not mock_gemini.called
    assert "No anomalies detected" in capsys.readouterr().out


def test_upsert_rolling_issue_comments_on_existing() -> None:
    list_proc = MagicMock(
        stdout=json.dumps(
            [
                {
                    "number": 99,
                    "title": "ops(digest): test",
                    "url": "https://github.com/org/repo/issues/99",
                }
            ]
        )
    )
    with patch(
        "log_digest.subprocess.run", side_effect=[list_proc, MagicMock()]
    ) as run:
        url = log_digest.upsert_rolling_issue("org/repo", "ops(digest): test", "body")
    assert url == "https://github.com/org/repo/issues/99"
    assert run.call_args_list[1].args[0][:4] == ["gh", "issue", "comment", "99"]


def test_upsert_rolling_issue_creates_when_missing() -> None:
    list_proc = MagicMock(stdout="[]")
    create_proc = MagicMock(stdout="https://github.com/org/repo/issues/100\n")
    with patch(
        "log_digest.subprocess.run", side_effect=[list_proc, create_proc]
    ) as run:
        url = log_digest.upsert_rolling_issue("org/repo", "ops(digest): test", "body")
    assert url == "https://github.com/org/repo/issues/100"
    assert run.call_args_list[1].args[0][:3] == ["gh", "issue", "create"]


def test_redact_line_property_and_redos_guard() -> None:
    """Property test secret/IP redaction and verify linear-time behavior."""
    import time

    from hypothesis import given, settings
    from hypothesis import strategies as st

    @given(
        token=st.text(
            alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~",
            min_size=8,
            max_size=40,
        ),
        octets=st.tuples(
            st.integers(min_value=0, max_value=255),
            st.integers(min_value=0, max_value=255),
            st.integers(min_value=0, max_value=255),
            st.integers(min_value=0, max_value=255),
        ),
    )
    @settings(max_examples=50, deadline=None)
    def _check(token: str, octets: tuple[int, int, int, int]) -> None:
        ip = ".".join(str(o) for o in octets)
        raw = f"{ip} Authorization: Bearer {token} ?api_key={token}"
        redacted = log_digest.redact_line(raw)
        assert ip not in redacted
        assert token not in redacted
        assert not log_digest._IPV4_RE.search(redacted)

    _check()

    # Pathological input latency check (ReDoS guard)
    nasty = "Bearer " + ("a" * 5000) + " " + ("0" * 5000) + " ?token=" + ("x" * 2000)
    t0 = time.perf_counter()
    _ = log_digest.redact_line(nasty)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25


def test_percentile_and_normalize_template_properties() -> None:
    """Verify percentile bounds/monotonicity and normalize_template idempotency."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    @given(
        vals=st.lists(
            st.floats(
                min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False
            ),
            min_size=1,
            max_size=40,
        ),
        p1=st.floats(min_value=0.0, max_value=100.0),
        p2=st.floats(min_value=0.0, max_value=100.0),
    )
    @settings(max_examples=50, deadline=None)
    def _check_pct(vals: list[float], p1: float, p2: float) -> None:
        lo, hi = sorted((p1, p2))
        r_lo = log_digest.percentile(vals, lo)
        r_hi = log_digest.percentile(vals, hi)
        assert round(min(vals), 2) <= r_lo <= r_hi <= round(max(vals), 2)

    @given(line=st.text(max_size=400))
    @settings(max_examples=50, deadline=None)
    def _check_norm(line: str) -> None:
        once = log_digest.normalize_template(line)
        twice = log_digest.normalize_template(once)
        assert len(once) <= 220
        assert once == twice

    _check_pct()
    _check_norm()


def test_collect_journald_logs_fails_closed_on_missing_or_timeout() -> None:
    """Verify collect_journald_logs returns empty text on TimeoutExpired/FileNotFoundError."""
    import subprocess

    with patch(
        "log_digest.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="journalctl", timeout=60),
    ):
        timed_out = log_digest.collect_journald_logs(["hexaqueue"])
    assert timed_out == {"hexaqueue": ""}

    with patch(
        "log_digest.subprocess.run", side_effect=FileNotFoundError("no journalctl")
    ):
        missing = log_digest.collect_journald_logs(["hexaqueue"])
    assert missing == {"hexaqueue": ""}


def test_analyze_logs_edge_cases_empty_and_unmapped_status() -> None:
    """Verify analyze_logs handles empty logs and non-standard HTTP status codes."""
    digest = log_digest.analyze_logs(
        {
            "hexaqueue": "",
            "hexaqueue-worker": (
                'INFO: 127.0.0.1:0 - "GET /weird HTTP/1.1" 999 Custom\n'
                'INFO: 127.0.0.1:0 - "GET /teapot HTTP/1.1" 418 Teapot\n'
            ),
        }
    )
    assert digest["anomalies"] == []
    assert digest["units"]["hexaqueue"]["total_lines"] == 0
    assert digest["units"]["hexaqueue-worker"]["status_counts"] == {}
