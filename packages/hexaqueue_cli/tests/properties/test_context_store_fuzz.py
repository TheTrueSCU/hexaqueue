"""Property-based invariant fuzzing tests for hexaqueue_cli context storage.

Notes/Architectural Intent:
    Verifies TOML serialization round-trip fidelity (including quotes, backslashes,
    and Unicode), strict ``0600``/``0700`` file permissions, active-context invariants,
    and behavioral parity between ``InMemoryContextStoreAdapter`` and
    ``TomlContextStoreAdapter``.
"""

from __future__ import annotations

import stat
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import SecretStr, ValidationError

from hexaqueue_cli.adapters.context_store import (
    InMemoryContextStoreAdapter,
    TomlContextStoreAdapter,
)
from hexaqueue_cli.domain.contexts import ClusterContext, ContextsConfig

_NON_BLANK_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)),
    min_size=1,
    max_size=32,
).filter(lambda s: s.strip() != "")
_BLANK_TEXT = st.text(alphabet=" \t\n\r", max_size=12)
_AUTH_TYPES = st.sampled_from(["token", "oidc", "none"])


def _cluster_context_strategy() -> st.SearchStrategy[ClusterContext]:
    """Generate valid ClusterContext instances with arbitrary safe strings."""
    return st.builds(
        ClusterContext,
        name=_NON_BLANK_TEXT,
        controller_url=_NON_BLANK_TEXT.map(
            lambda s: f"https://{s.strip().rstrip('/').strip()}"
        ).filter(lambda u: u != "https://"),
        user_id=_NON_BLANK_TEXT,
        auth_type=_AUTH_TYPES,
        token=st.one_of(st.none(), _NON_BLANK_TEXT.map(SecretStr)),
        dashboard_url=st.one_of(
            st.none(),
            _NON_BLANK_TEXT.map(
                lambda s: f"https://ui.{s.strip().rstrip('/').strip()}"
            ),
        ),
    )


@given(name=_BLANK_TEXT, controller_url=st.just("https://example.com"))
def test_cluster_context_rejects_blank_name(name: str, controller_url: str) -> None:
    """Blank or whitespace-only context names are always rejected."""
    with pytest.raises(ValidationError):
        ClusterContext(name=name, controller_url=controller_url)


@given(
    contexts_list=st.lists(
        _cluster_context_strategy(), min_size=0, max_size=5, unique_by=lambda c: c.name
    ),
    pick_active=st.booleans(),
)
@settings(max_examples=50)
def test_toml_context_store_round_trip_and_permissions(
    contexts_list: list[ClusterContext],
    pick_active: bool,
) -> None:
    """TomlContextStoreAdapter preserves all fields and enforces 0600/0700 modes."""
    contexts_map = {ctx.name: ctx for ctx in contexts_list}
    active = contexts_list[0].name if (pick_active and contexts_list) else None
    config = ContextsConfig(active_context=active, contexts=contexts_map)

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "cfg" / "contexts.toml"
        store = TomlContextStoreAdapter(path=target)
        store.save(config)

        # Verify strict permissions on both directory and TOML file
        dir_mode = stat.S_IMODE(target.parent.stat().st_mode)
        file_mode = stat.S_IMODE(target.stat().st_mode)
        assert dir_mode == 0o700
        assert file_mode == 0o600

        loaded = store.load()
        assert loaded.active_context == config.active_context
        assert set(loaded.contexts.keys()) == set(config.contexts.keys())
        for name, expected in config.contexts.items():
            actual = loaded.contexts[name]
            assert actual.name == expected.name
            assert actual.controller_url == expected.controller_url
            assert actual.user_id == expected.user_id
            assert actual.auth_type == expected.auth_type
            assert actual.dashboard_url == expected.dashboard_url
            expected_tok = expected.token.get_secret_value() if expected.token else None
            actual_tok = actual.token.get_secret_value() if actual.token else None
            assert actual_tok == expected_tok


@given(
    ctx=_cluster_context_strategy(),
    missing_name=_NON_BLANK_TEXT,
)
@settings(max_examples=50)
def test_in_memory_and_toml_context_store_parity(
    ctx: ClusterContext,
    missing_name: str,
) -> None:
    """InMemoryContextStoreAdapter and TomlContextStoreAdapter match on core ops."""
    with tempfile.TemporaryDirectory() as tmp:
        stores = (
            InMemoryContextStoreAdapter(),
            TomlContextStoreAdapter(path=Path(tmp) / "contexts.toml"),
        )
        for store in stores:
            store.set_context(ctx, activate=True)
            assert store.get_context(ctx.name) is not None
            assert store.load().active_context == ctx.name

            if missing_name != ctx.name:
                assert store.remove_context(missing_name) is False
                with pytest.raises(KeyError):
                    store.set_active_context(missing_name)

            assert store.remove_context(ctx.name) is True
            assert store.get_context(ctx.name) is None
            assert store.load().active_context is None
