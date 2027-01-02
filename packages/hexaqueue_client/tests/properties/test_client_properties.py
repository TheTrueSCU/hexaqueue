"""Property-based tests for hexaqueue-client configuration, framing, and parsing."""

from __future__ import annotations

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from hexaqueue_client.adapters.http_base import HttpClientCore
from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientResponseError,
    JobSubmitRequest,
    RunSubmitRequest,
)

_safe_text = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs", "Cc"),
        blacklist_characters=("\x00",),
    ),
    min_size=0,
    max_size=40,
)
_non_empty_text = st.text(
    alphabet=st.characters(
        whitelist_categories=("Ll", "Lu", "Nd"),
        whitelist_characters=("_", "-"),
    ),
    min_size=1,
    max_size=24,
)
_json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1_000_000, max_value=1_000_000),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    _safe_text,
)
_json_payloads = st.dictionaries(
    keys=_non_empty_text,
    values=_json_scalars,
    max_size=8,
)


@given(
    timeout=st.floats(max_value=0.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=40)
def test_client_config_rejects_non_positive_timeout(timeout: float) -> None:
    """ClientConfig always rejects zero or negative timeouts."""
    with pytest.raises(ValueError, match="timeout_seconds"):
        ClientConfig(timeout_seconds=timeout)


@given(
    scheme=st.sampled_from(["ftp://", "ws://", "file://", ""]),
    host=_non_empty_text,
)
@settings(max_examples=40)
def test_client_config_rejects_non_http_schemes(scheme: str, host: str) -> None:
    """ClientConfig rejects base URLs without an http:// or https:// prefix."""
    with pytest.raises(ValueError, match="base_url"):
        ClientConfig(base_url=f"{scheme}{host}")


@given(
    scheme=st.sampled_from(["http://", "https://"]),
    host=_non_empty_text,
    slashes=st.text(alphabet="/", min_size=0, max_size=4),
)
@settings(max_examples=40)
def test_http_client_core_normalizes_trailing_slashes(
    scheme: str, host: str, slashes: str
) -> None:
    """HttpClientCore strips arbitrary trailing slashes from base_url."""
    core = HttpClientCore(ClientConfig(base_url=f"{scheme}{host}{slashes}"))
    assert core._base_url == f"{scheme}{host}"


@given(
    prefer_msgpack=st.booleans(),
    enable_compression=st.booleans(),
    task_id=_non_empty_text,
    callable_name=_non_empty_text,
    payload=_json_payloads,
    tags=st.lists(_non_empty_text, max_size=5),
)
@settings(max_examples=50)
def test_prepare_and_decode_round_trip(
    prefer_msgpack: bool,
    enable_compression: bool,
    task_id: str,
    callable_name: str,
    payload: dict[str, object],
    tags: list[str],
) -> None:
    """CodecRegistry framing round-trips JobSubmitRequest across JSON/msgpack and gzip."""
    core = HttpClientCore(
        ClientConfig(
            prefer_msgpack=prefer_msgpack,
            enable_compression=enable_compression,
        )
    )
    req = JobSubmitRequest(
        task_id=task_id,
        callable_name=callable_name,
        payload=payload,
        tags=tuple(tags),
    )
    body, headers = core._prepare_request(req.to_dict())
    assert body is not None
    resp = httpx.Response(
        status_code=200,
        content=body,
        headers={
            "content-type": headers.get("Content-Type", "application/json"),
            **(
                {"content-encoding": headers["Content-Encoding"]}
                if "Content-Encoding" in headers
                else {}
            ),
        },
    )
    decoded = core._decode_response(resp)
    assert decoded["task_id"] == task_id
    assert decoded["callable"] == callable_name
    assert decoded["tags"] == tags


@given(
    status_code=st.integers(min_value=400, max_value=599),
    message=_safe_text,
)
@settings(max_examples=40)
def test_decode_response_maps_errors(status_code: int, message: str) -> None:
    """All HTTP 4xx/5xx responses raise ClientResponseError preserving status and body."""
    core = HttpClientCore()
    resp = httpx.Response(status_code=status_code, text=message)
    with pytest.raises(ClientResponseError) as exc_info:
        core._decode_response(resp)
    assert exc_info.value.status_code == status_code
    assert exc_info.value.message == message


@given(
    fallback=_non_empty_text,
    state=_non_empty_text,
    items=st.lists(_json_payloads, max_size=5),
)
@settings(max_examples=40)
def test_parsers_are_total_and_normalize_state(
    fallback: str,
    state: str,
    items: list[dict[str, object]],
) -> None:
    """DTO parsers handle arbitrary shapes and always uppercase status states."""
    assert HttpClientCore._parse_job_id(None, fallback) == fallback
    assert HttpClientCore._parse_run_id({}, fallback) == fallback

    job_status = HttpClientCore._parse_job_status(fallback, {"state": state})
    assert job_status.job_id == fallback
    assert job_status.state == state.upper()

    run_status = HttpClientCore._parse_run_status(fallback, {"state": state})
    assert run_status.run_id == fallback
    assert run_status.state == state.upper()

    assert HttpClientCore._parse_teams(items) == items
    assert HttpClientCore._parse_teams({"teams": items}) == items
    assert HttpClientCore._parse_teams("invalid") == []


@given(
    run_id=_non_empty_text,
    name=_non_empty_text,
    tags=st.lists(_non_empty_text, max_size=4),
)
@settings(max_examples=30)
def test_run_submit_request_to_dict_preserves_fields(
    run_id: str,
    name: str,
    tags: list[str],
) -> None:
    """RunSubmitRequest.to_dict preserves core fields and converts tags to list."""
    req = RunSubmitRequest(run_id=run_id, name=name, tags=tuple(tags))
    data = req.to_dict()
    assert data["run_id"] == run_id
    assert data["name"] == name
    assert data["tags"] == tags
