"""Binary MessagePack payload codec and typed control-plane structs.

Notes/Architectural Intent:
    Provides compact, zero-pickle binary serialization for high-throughput
    worker registration, heartbeats, and slice result reporting.
"""

from __future__ import annotations

import msgspec

from hexaqueue_core.domain.codec import PayloadContentType
from hexaqueue_core.ports.codec import PayloadCodecPort


class WorkerHeartbeatStruct(msgspec.Struct, frozen=True):
    """Compact typed heartbeat frame sent from pull-workers to controller."""

    worker_id: str
    active_slices: int = 0
    cpu_percent: float = 0.0
    memory_percent: float = 0.0
    timestamp_unix_ms: int = 0


class SliceResultStruct(msgspec.Struct, frozen=True):
    """Compact typed execution result frame emitted by workers."""

    lease_id: str
    job_id: str
    exit_code: int
    duration_ms: float
    outcome: str = "passed"
    summary: str = ""
    artifacts: tuple[str, ...] = ()


class WorkerRegisterStruct(msgspec.Struct, frozen=True):
    """Compact typed worker registration frame."""

    worker_id: str
    hostname: str
    ocpus: int
    memory_gb: float
    trust_tier: str = "SHARED"
    team_id: str | None = None
    capabilities: tuple[str, ...] = ()


_ENCODER = msgspec.msgpack.Encoder()
_DECODER = msgspec.msgpack.Decoder()


class MsgpackPayloadCodec(PayloadCodecPort):
    """High-throughput binary MessagePack codec powered by ``msgspec``."""

    @property
    def content_type(self) -> PayloadContentType:
        """Canonical MessagePack media type."""
        return PayloadContentType.MSGPACK

    def encode(self, payload: object) -> bytes:
        """Encode payload into binary MessagePack wire bytes.

        Args:
            payload: MessagePack-compatible object or ``msgspec.Struct``.

        Returns:
            Binary MessagePack wire bytes.
        """
        return _ENCODER.encode(payload)

    def decode(self, data: bytes) -> object:
        """Decode binary MessagePack wire bytes.

        Args:
            data: Raw MessagePack byte buffer.

        Returns:
            Decoded Python value.
        """
        return _DECODER.decode(data)

    def decode_as[T](self, data: bytes, target_type: type[T]) -> T:
        """Decode and schema-validate MessagePack bytes into a typed struct.

        Args:
            data: Raw MessagePack byte buffer.
            target_type: Expected ``msgspec.Struct`` or typed container class.

        Returns:
            Validated instance of ``target_type``.
        """
        return msgspec.msgpack.decode(data, type=target_type)


__all__ = [
    "MsgpackPayloadCodec",
    "SliceResultStruct",
    "WorkerHeartbeatStruct",
    "WorkerRegisterStruct",
]
