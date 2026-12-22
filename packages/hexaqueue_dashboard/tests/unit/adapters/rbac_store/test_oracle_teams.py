"""Unit test for _OracleTeamsMixin abstract hooks."""

from __future__ import annotations

import pytest

from hexaqueue_core.domain.rbac import TeamSpec
from hexaqueue_dashboard.adapters.rbac_store.oracle_teams import _OracleTeamsMixin


def test_oracle_teams_mixin_requires_connect_hook() -> None:
    """Verify mixin raises NotImplementedError without subclass hooks."""
    mixin = _OracleTeamsMixin()
    with pytest.raises(NotImplementedError):
        mixin.create_team(TeamSpec(team_id="platform", name="Platform"))
