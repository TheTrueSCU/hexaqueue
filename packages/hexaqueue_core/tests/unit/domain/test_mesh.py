"""Unit tests for MeshAuthKey domain model."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr, ValidationError

from hexaqueue_core.domain.mesh import MeshAuthKey


def test_mesh_auth_key_defaults_and_secret_hygiene() -> None:
    """Verify default least-privilege flags and that raw key is excluded/hidden."""
    expires = datetime.now(UTC) + timedelta(hours=1)
    model = MeshAuthKey(
        key=SecretStr("tskey-auth-super-secret"),
        key_id="k123",
        expires_at=expires,
    )
    assert model.ephemeral is True
    assert model.reusable is False
    assert model.preauthorized is True
    assert model.tags == ("tag:hq-worker",)
    assert "tskey-auth-super-secret" not in repr(model)
    dumped = model.model_dump()
    assert "key" not in dumped
    assert dumped["key_id"] == "k123"


@pytest.mark.parametrize("bad_tags", [(), ("hq-worker",), ("tag:",)])
def test_mesh_auth_key_rejects_invalid_tags(bad_tags: tuple[str, ...]) -> None:
    """Verify empty or unprefixed ACL tags fail validation."""
    with pytest.raises(ValidationError, match="tag"):
        MeshAuthKey(key=SecretStr("k"), key_id="id1", tags=bad_tags)
