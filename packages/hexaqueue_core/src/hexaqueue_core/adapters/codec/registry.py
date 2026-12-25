"""Registry and HTTP negotiation helper for safe Hexaqueue payload codecs."""

from __future__ import annotations

from hexaqueue_core.adapters.codec.arrow_ipc import ArrowIpcPayloadCodec
from hexaqueue_core.adapters.codec.framing import (
    compress_payload,
    decompress_payload,
    is_encoding_available,
)
from hexaqueue_core.adapters.codec.json import JsonPayloadCodec
from hexaqueue_core.adapters.codec.msgpack import MsgpackPayloadCodec
from hexaqueue_core.domain.codec import (
    DEFAULT_COMPRESSION_THRESHOLD_BYTES,
    ContentEncoding,
    EncodedPayload,
    PayloadContentType,
    negotiate_content_encoding,
    negotiate_content_type,
    normalize_media_type,
)
from hexaqueue_core.ports.codec import PayloadCodecPort


class CodecRegistry:
    """Dispatches encoding/decoding across registered ``PayloadCodecPort`` adapters."""

    def __init__(
        self,
        codecs: tuple[PayloadCodecPort, ...] | None = None,
        *,
        compression_threshold_bytes: int = DEFAULT_COMPRESSION_THRESHOLD_BYTES,
    ) -> None:
        """Initialize the registry.

        Args:
            codecs: Ordered tuple of codec adapters (highest preference first).
            compression_threshold_bytes: Minimum wire size before applying compression.
        """
        registered = codecs or (
            MsgpackPayloadCodec(),
            JsonPayloadCodec(),
            ArrowIpcPayloadCodec(),
        )
        self._codecs: dict[PayloadContentType, PayloadCodecPort] = {
            codec.content_type: codec for codec in registered
        }
        self._order: tuple[PayloadContentType, ...] = tuple(
            codec.content_type for codec in registered
        )
        self._compression_threshold_bytes = compression_threshold_bytes

    def get(self, content_type: PayloadContentType) -> PayloadCodecPort:
        """Look up a codec by media type, falling back to JSON when missing."""
        if content_type in self._codecs:
            return self._codecs[content_type]
        return self._codecs[PayloadContentType.JSON]

    def encode_for_accept(
        self,
        payload: object,
        *,
        accept: str | None = None,
        accept_encoding: str | None = None,
        default: PayloadContentType = PayloadContentType.JSON,
    ) -> EncodedPayload:
        """Encode a payload according to HTTP ``Accept`` and ``Accept-Encoding`` headers.

        Args:
            payload: Structured payload to serialize.
            accept: Client HTTP ``Accept`` header value.
            accept_encoding: Client HTTP ``Accept-Encoding`` header value.
            default: Default content type when header is absent.

        Returns:
            ``EncodedPayload`` containing wire bytes and response framing headers.
        """
        chosen_ct = negotiate_content_type(
            accept,
            supported=self._order,
            default=default,
        )
        codec = self.get(chosen_ct)
        raw = codec.encode(payload)

        available_encodings = tuple(
            enc
            for enc in (
                ContentEncoding.ZSTD,
                ContentEncoding.LZ4,
                ContentEncoding.GZIP,
                ContentEncoding.IDENTITY,
            )
            if is_encoding_available(enc)
        )
        requested_enc = negotiate_content_encoding(
            accept_encoding,
            supported=available_encodings,
        )
        framed, actual_enc = compress_payload(
            raw,
            requested_enc,
            min_bytes=self._compression_threshold_bytes,
        )
        return EncodedPayload(
            data=framed,
            content_type=codec.content_type,
            content_encoding=actual_enc,
        )

    def decode_request(
        self,
        data: bytes,
        *,
        content_type: str | None = None,
        content_encoding: str | None = None,
    ) -> object:
        """Decode an incoming HTTP payload according to framing headers.

        Args:
            data: Raw HTTP body bytes.
            content_type: Request ``Content-Type`` header value.
            content_encoding: Request ``Content-Encoding`` header value.

        Returns:
            Decoded Python object or Arrow Table.
        """
        enc_token = (content_encoding or ContentEncoding.IDENTITY.value).strip().lower()
        try:
            enc = ContentEncoding(enc_token)
        except ValueError as exc:
            raise ValueError(f"Unsupported Content-Encoding: '{enc_token}'") from exc

        uncompressed = decompress_payload(data, enc)
        ct_token = normalize_media_type(content_type)
        try:
            ct = PayloadContentType(ct_token)
        except ValueError:
            ct = PayloadContentType.JSON
        return self.get(ct).decode(uncompressed)


__all__ = [
    "CodecRegistry",
]
