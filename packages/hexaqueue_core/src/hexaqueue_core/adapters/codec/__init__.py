"""Safe binary and JSON payload codec adapters."""

from hexaqueue_core.adapters.codec.arrow_ipc import ArrowIpcPayloadCodec
from hexaqueue_core.adapters.codec.framing import (
    compress_payload,
    decompress_payload,
    is_encoding_available,
)
from hexaqueue_core.adapters.codec.json import JsonPayloadCodec
from hexaqueue_core.adapters.codec.msgpack import (
    MsgpackPayloadCodec,
    SliceResultStruct,
    WorkerHeartbeatStruct,
    WorkerRegisterStruct,
)
from hexaqueue_core.adapters.codec.registry import CodecRegistry

__all__ = [
    "ArrowIpcPayloadCodec",
    "CodecRegistry",
    "compress_payload",
    "decompress_payload",
    "is_encoding_available",
    "JsonPayloadCodec",
    "MsgpackPayloadCodec",
    "SliceResultStruct",
    "WorkerHeartbeatStruct",
    "WorkerRegisterStruct",
]
