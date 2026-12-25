"""Hypothesis round-trip property tests for safe binary payload codecs."""

from __future__ import annotations

import pyarrow as pa
from hypothesis import given, settings
from hypothesis import strategies as st

from hexaqueue_core.adapters.codec import (
    ArrowIpcPayloadCodec,
    CodecRegistry,
    JsonPayloadCodec,
    MsgpackPayloadCodec,
    compress_payload,
    decompress_payload,
)
from hexaqueue_core.domain.codec import ContentEncoding

_SIMPLE_JSON = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(min_value=-1_000_000, max_value=1_000_000)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=32),
    lambda children: (
        st.lists(children, max_size=5)
        | st.dictionaries(st.text(min_size=1, max_size=12), children, max_size=5)
    ),
    max_leaves=12,
)


@given(payload=_SIMPLE_JSON)
@settings(max_examples=50, deadline=None)
def test_json_and_msgpack_semantic_equivalence(payload: object) -> None:
    """JSON and MessagePack codecs produce semantically identical decoded values."""
    json_codec = JsonPayloadCodec()
    mp_codec = MsgpackPayloadCodec()

    assert json_codec.decode(json_codec.encode(payload)) == payload
    assert mp_codec.decode(mp_codec.encode(payload)) == payload


@given(
    payload=_SIMPLE_JSON,
    threshold=st.integers(min_value=0, max_value=1024),
)
@settings(max_examples=40, deadline=None)
def test_gzip_framing_roundtrip(payload: object, threshold: int) -> None:
    """Threshold-gated gzip framing always round-trips through CodecRegistry."""
    registry = CodecRegistry(compression_threshold_bytes=threshold)
    encoded = registry.encode_for_accept(
        payload,
        accept="application/msgpack",
        accept_encoding="gzip",
    )
    decoded = registry.decode_request(
        encoded.data,
        content_type=encoded.content_type.value,
        content_encoding=encoded.content_encoding.value,
    )
    assert decoded == payload

    raw = MsgpackPayloadCodec().encode(payload)
    framed, applied = compress_payload(raw, ContentEncoding.GZIP, min_bytes=threshold)
    assert decompress_payload(framed, applied) == raw


@given(
    ids=st.lists(st.integers(min_value=0, max_value=100_000), min_size=0, max_size=20),
    scores=st.lists(
        st.floats(allow_nan=False, allow_infinity=False), min_size=0, max_size=20
    ),
)
@settings(max_examples=30, deadline=None)
def test_arrow_ipc_roundtrip(ids: list[int], scores: list[float]) -> None:
    """Arrow IPC stream codec faithfully round-trips arbitrary numeric Tables."""
    n = min(len(ids), len(scores))
    table = pa.table(
        {
            "id": pa.array(ids[:n], type=pa.int64()),
            "score": pa.array(scores[:n], type=pa.float64()),
        }
    )
    codec = ArrowIpcPayloadCodec()
    restored = codec.decode(codec.encode(table))
    assert restored.equals(table)
