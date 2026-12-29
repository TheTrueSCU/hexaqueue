"""Unit tests for hexaqueue_server.adapters.api.codec_negotiation."""

from __future__ import annotations

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_server.adapters.api.codec_negotiation import (
    decode_negotiated_request,
    encode_negotiated_response,
)


def _build_app() -> FastAPI:
    app = FastAPI()
    registry = CodecRegistry(compression_threshold_bytes=64)

    @app.post("/echo")
    async def echo(request: Request) -> Response:
        payload = await decode_negotiated_request(request, registry=registry)
        return encode_negotiated_response(payload, request, registry=registry)

    return app


def test_negotiated_json_and_msgpack_roundtrip() -> None:
    """Server helper speaks JSON fallback and MessagePack+gzip seamlessly."""
    client = TestClient(_build_app())
    sample = {"items": [f"job-{i}" for i in range(25)]}

    json_resp = client.post(
        "/echo", json=sample, headers={"Accept": "application/json"}
    )
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"].startswith("application/json")
    assert json_resp.json() == sample

    registry = CodecRegistry(compression_threshold_bytes=64)
    encoded = registry.encode_for_accept(
        sample,
        accept="application/msgpack",
        accept_encoding="gzip",
    )
    mp_resp = client.post(
        "/echo",
        content=encoded.data,
        headers={
            **encoded.headers(),
            "Accept": "application/msgpack",
            "Accept-Encoding": "gzip",
        },
    )
    assert mp_resp.status_code == 200
    assert mp_resp.headers["content-type"].startswith("application/msgpack")
    assert "Accept" in mp_resp.headers["vary"]
    assert mp_resp.content


def test_wildcard_accept_picks_preferred_and_empty_defaults_to_json() -> None:
    """Wildcard Accept picks preferred codec (msgpack); empty Accept defaults to JSON."""
    client = TestClient(_build_app())
    registry = CodecRegistry(compression_threshold_bytes=64)
    sample = {"ok": True}

    wildcard_resp = client.post("/echo", json=sample, headers={"Accept": "*/*"})
    assert wildcard_resp.status_code == 200
    assert wildcard_resp.headers["content-type"].startswith("application/msgpack")
    decoded = registry.decode_request(
        wildcard_resp.content,
        content_type=wildcard_resp.headers["content-type"],
        content_encoding=wildcard_resp.headers.get("content-encoding", "identity"),
    )
    assert decoded == sample

    empty_resp = client.post("/echo", json=sample, headers={"Accept": ""})
    assert empty_resp.status_code == 200
    assert empty_resp.headers["content-type"].startswith("application/json")
    assert empty_resp.json() == sample
