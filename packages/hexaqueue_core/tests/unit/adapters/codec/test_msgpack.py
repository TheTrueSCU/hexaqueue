"""Unit tests for hexaqueue_core.adapters.codec.msgpack."""

from __future__ import annotations

from hexaqueue_core.adapters.codec.json import JsonPayloadCodec
from hexaqueue_core.adapters.codec.msgpack import (
    MsgpackPayloadCodec,
    SliceResultStruct,
    WorkerHeartbeatStruct,
    WorkerRegisterStruct,
)
from hexaqueue_core.domain.codec import PayloadContentType


def test_msgpack_roundtrip_and_compact_size() -> None:
    """MessagePack encodes smaller than JSON and round-trips cleanly."""
    payload = {"job_id": "j-1", "attempt": 2, "ok": True, "tags": ["a", "b"]}
    mp_codec = MsgpackPayloadCodec()
    assert mp_codec.content_type is PayloadContentType.MSGPACK

    mp_bytes = mp_codec.encode(payload)
    json_bytes = JsonPayloadCodec().encode(payload)
    assert len(mp_bytes) < len(json_bytes)
    assert mp_codec.decode(mp_bytes) == payload


def test_msgpack_typed_structs() -> None:
    """Typed control-plane structs round-trip through MsgpackPayloadCodec."""
    codec = MsgpackPayloadCodec()

    hb = WorkerHeartbeatStruct(
        worker_id="w-1", active_slices=3, cpu_percent=42.5, memory_percent=61.0
    )
    assert codec.decode_as(codec.encode(hb), WorkerHeartbeatStruct) == hb

    res = SliceResultStruct(
        lease_id="l-1", job_id="j-9", exit_code=0, duration_ms=123.4
    )
    assert codec.decode_as(codec.encode(res), SliceResultStruct) == res

    reg = WorkerRegisterStruct(
        worker_id="w-1", hostname="rjdw-01", ocpus=8, memory_gb=32.0, team_id="core"
    )
    assert codec.decode_as(codec.encode(reg), WorkerRegisterStruct) == reg
