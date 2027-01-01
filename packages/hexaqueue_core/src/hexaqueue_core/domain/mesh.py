"""Domain models for ephemeral mesh network authentication keys.

Notes/Architectural Intent:
    Represents short-lived, single-use, tag-scoped join keys minted on demand
    by the controller for cross-cloud burst workers (e.g. Tailscale auth keys
    with ``tag:hq-worker``). The raw key material is always wrapped in
    ``SecretStr`` so it cannot leak into logs, repr output, or API projections.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class MeshAuthKey(BaseModel):
    """Single-use ephemeral worker join key for a zero-trust mesh overlay.

    Args:
        key: Secret key material wrapped in ``SecretStr``.
        key_id: Non-secret provider identifier for auditing and revocation.
        tags: ACL tags applied to joining nodes (e.g. ``("tag:hq-worker",)``).
        ephemeral: Whether joined devices auto-expire when offline.
        reusable: Whether the key may be used more than once (default ``False``).
        preauthorized: Whether joining devices skip manual approval.
        expires_at: Optional UTC expiration timestamp of the key itself.
        description: Optional human-readable reason or pool label.

    Notes/Architectural Intent:
        Defaults strictly enforce least-privilege burst worker onboarding:
        ``ephemeral=True``, ``reusable=False``, ``preauthorized=True``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    description: str = Field(
        default="hexaqueue-worker",
        description="Human-readable label for auditing",
    )
    ephemeral: bool = Field(
        default=True,
        description="Auto-remove devices when offline",
    )
    expires_at: datetime | None = Field(
        default=None,
        description="UTC expiration timestamp of the auth key",
    )
    key: SecretStr = Field(
        exclude=True,
        repr=False,
        description="Secret auth key material",
    )
    key_id: str = Field(
        min_length=1,
        description="Non-secret key identifier for audit/revocation",
    )
    preauthorized: bool = Field(
        default=True,
        description="Allow immediate tailnet join without manual approval",
    )
    reusable: bool = Field(
        default=False,
        description="Whether key can authenticate more than one device",
    )
    tags: tuple[str, ...] = Field(
        default=("tag:hq-worker",),
        description="ACL tags enforced on joining worker devices",
    )

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Validate that at least one ACL tag is supplied and prefixed with ``tag:``.

        Args:
            value: Tuple of ACL tag strings.

        Returns:
            Validated tuple of tags.

        Raises:
            ValueError: If ``tags`` is empty or contains an invalid tag name.
        """
        if not value:
            msg = "tags must contain at least one ACL tag"
            raise ValueError(msg)
        for tag in value:
            if not tag.startswith("tag:") or len(tag) <= 4:
                msg = f"Invalid mesh ACL tag '{tag}'; expected 'tag:<name>'"
                raise ValueError(msg)
        return value


__all__ = [
    "MeshAuthKey",
]
