"""Apache Arrow IPC stream payload codec for tabular/numeric executor payloads.

Notes/Architectural Intent:
    Streams Apache Arrow Tables and RecordBatches over HTTP/IPC without JSON
    row serialization or pickle deserialization risks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hexaqueue_core.domain.codec import PayloadContentType
from hexaqueue_core.ports.codec import PayloadCodecPort

if TYPE_CHECKING:
    import pyarrow as pa


class ArrowIpcPayloadCodec(PayloadCodecPort):
    """Zero-pickle Apache Arrow IPC stream codec."""

    @property
    def content_type(self) -> PayloadContentType:
        """Canonical Arrow IPC stream media type."""
        return PayloadContentType.ARROW_IPC

    def encode(self, payload: object) -> bytes:
        """Serialize a PyArrow Table or RecordBatch into Arrow IPC stream bytes.

        Args:
            payload: ``pyarrow.Table`` or ``pyarrow.RecordBatch`` instance.

        Returns:
            Arrow IPC stream bytes.

        Raises:
            TypeError: If payload is not an Arrow Table or RecordBatch.
        """
        import pyarrow as pa

        if isinstance(payload, pa.RecordBatch):
            table = pa.Table.from_batches([payload])
        elif isinstance(payload, pa.Table):
            table = payload
        else:
            raise TypeError(
                f"ArrowIpcPayloadCodec expects pyarrow.Table or RecordBatch, got {type(payload).__name__}"
            )

        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)
        return sink.getvalue().to_pybytes()

    def decode(self, data: bytes) -> pa.Table:
        """Deserialize Arrow IPC stream bytes into a PyArrow Table.

        Args:
            data: Raw Arrow IPC stream byte buffer.

        Returns:
            Reconstructed ``pyarrow.Table``.
        """
        import pyarrow as pa

        reader = pa.ipc.open_stream(pa.py_buffer(data))
        return reader.read_all()


__all__ = [
    "ArrowIpcPayloadCodec",
]
