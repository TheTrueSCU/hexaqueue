"""Unit tests for shared HttpClientCore request/response and parsing helpers."""

from __future__ import annotations

import httpx
import pytest

from hexaqueue_client.adapters.http_base import HttpClientCore
from hexaqueue_client.domain.models import ClientConfig, ClientResponseError


def test_default_and_accept_headers_with_auth_and_msgpack() -> None:
    """Verify default auth headers and codec negotiation headers match config."""
    core = HttpClientCore(
        ClientConfig(
            base_url="https://api.example.com/",
            api_token="tok-123",
            user_id="alice",
            elevate=True,
            prefer_msgpack=True,
            enable_compression=True,
        )
    )
    defaults = core._build_default_headers()
    assert defaults["Authorization"] == "Bearer tok-123"
    assert defaults["X-Hexaqueue-User"] == "alice"
    assert defaults["X-Hexaqueue-Elevate"] == "true"

    content, headers = core._prepare_request(None)
    assert content is None
    assert "application/msgpack" in headers["Accept"]
    assert "gzip" in headers["Accept-Encoding"]


def test_prepare_and_decode_json_response() -> None:
    """Verify JSON request encoding and response decoding round-trip."""
    core = HttpClientCore(ClientConfig(prefer_msgpack=False, enable_compression=False))
    content, headers = core._prepare_request({"hello": "world"})
    assert content is not None
    assert "application/json" in headers["Content-Type"]

    ok_resp = httpx.Response(
        200,
        content=b'{"ok": true}',
        headers={"content-type": "application/json"},
    )
    decoded = core._decode_response(ok_resp)
    assert decoded == {"ok": True}

    empty_resp = httpx.Response(204, content=b"")
    assert core._decode_response(empty_resp) == {}


def test_decode_response_raises_on_http_error() -> None:
    """Verify status codes >= 400 raise ClientResponseError."""
    core = HttpClientCore()
    err_resp = httpx.Response(404, text="not found")
    with pytest.raises(ClientResponseError) as exc_info:
        core._decode_response(err_resp)
    assert exc_info.value.status_code == 404


def test_response_parsers_handle_expected_and_fallback_shapes() -> None:
    """Verify DTO and list parsers handle both canonical and fallback payloads."""
    assert HttpClientCore._parse_job_id({"job_id": "j-1"}, "fb") == "j-1"
    assert HttpClientCore._parse_job_id({"task_id": "t-1"}, "fb") == "t-1"
    assert HttpClientCore._parse_job_id("raw", "fb") == "fb"

    job = HttpClientCore._parse_job_status(
        "j-1", {"state": "failed", "error_type": "Boom", "error_message": "bad"}
    )
    assert job.state == "FAILED"
    assert job.error_type == "Boom"
    assert job.error_message == "bad"

    assert HttpClientCore._parse_cancelled({"cancelled": False}) is False
    assert HttpClientCore._parse_cancelled("raw") is True
    assert HttpClientCore._parse_run_id({"run_id": "r-1"}, "fb") == "r-1"
    assert HttpClientCore._parse_run_id(None, "fb") == "fb"

    run = HttpClientCore._parse_run_status(
        "r-1", {"state": "completed", "outcome": "ok"}
    )
    assert run.state == "COMPLETED"
    assert run.outcome == "ok"

    assert HttpClientCore._parse_teams([{"id": "t1"}]) == [{"id": "t1"}]
    assert HttpClientCore._parse_teams({"teams": [{"id": "t2"}]}) == [{"id": "t2"}]
    assert HttpClientCore._parse_teams("unexpected") == []
    assert HttpClientCore._as_dict("unexpected") == {}
