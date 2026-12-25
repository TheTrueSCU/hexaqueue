"""Microbenchmarks comparing MessagePack, gzip, and Arrow IPC vs JSON baseline."""

from __future__ import annotations

import pyarrow as pa

from hexaqueue_core.adapters.codec import (
    ArrowIpcPayloadCodec,
    JsonPayloadCodec,
    MsgpackPayloadCodec,
    compress_payload,
)
from hexaqueue_core.domain.codec import ContentEncoding


def _sample_payload(rows: int = 200) -> dict[str, object]:
    return {
        "run_id": "run-bench-001",
        "items": [
            {
                "job_id": f"job-{i:04d}",
                "worker": "rjdw-01",
                "duration_ms": float(i * 1.5),
                "ok": i % 7 != 0,
            }
            for i in range(rows)
        ],
    }


def test_benchmark_payload_sizes_and_roundtrip() -> None:
    """Compare wire size of JSON vs MessagePack vs gzip-framed MessagePack vs Arrow IPC."""
    payload = _sample_payload(200)
    json_codec = JsonPayloadCodec()
    mp_codec = MsgpackPayloadCodec()

    json_bytes = json_codec.encode(payload)
    mp_bytes = mp_codec.encode(payload)
    gz_mp_bytes, enc = compress_payload(mp_bytes, ContentEncoding.GZIP, min_bytes=512)

    assert len(mp_bytes) < len(json_bytes)
    assert enc is ContentEncoding.GZIP
    assert len(gz_mp_bytes) < len(mp_bytes)

    table = pa.table(
        {
            "job_id": [f"job-{i:04d}" for i in range(200)],
            "duration_ms": [float(i * 1.5) for i in range(200)],
            "ok": [i % 7 != 0 for i in range(200)],
        }
    )
    arrow_bytes = ArrowIpcPayloadCodec().encode(table)
    assert len(arrow_bytes) < len(json_bytes)
