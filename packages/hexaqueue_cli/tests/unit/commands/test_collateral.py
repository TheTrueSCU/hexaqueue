"""Unit tests for hq collateral CLI commands."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hexaqueue_cli.domain.session import LocalCliSession, set_default_session
from hexaqueue_cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def setup_session() -> None:
    """Hermetic session fixture."""
    session = LocalCliSession(concurrency=2)
    set_default_session(session)


def test_cli_collateral_push_command(tmp_path: Path) -> None:
    """Verify hq collateral push computes digest and stages bundle."""
    test_file = tmp_path / "model_weights.bin"
    test_file.write_bytes(b"mock weight parameters content")

    res = runner.invoke(
        app,
        [
            "collateral",
            "push",
            str(test_file),
            "--name",
            "model_weights.bin",
            "--tier",
            "PERMANENT",
            "--kind",
            "TEST_BINARY",
        ],
    )
    assert res.exit_code == 0
    assert "Collateral staged successfully" in res.stdout
    assert "model_weights.bin" in res.stdout
    assert "PERMANENT" in res.stdout


def test_cli_collateral_full_lifecycle(tmp_path: Path) -> None:
    """Verify list, inspect, pin, unpin, promote, evict, and delete CLI subcommands."""
    test_file = tmp_path / "dataset.bin"
    test_file.write_bytes(b"dataset-bytes-payload")

    push_res = runner.invoke(
        app,
        [
            "collateral",
            "stage",
            str(test_file),
            "--user",
            "alice",
            "--ttl",
            "3600",
        ],
    )
    assert push_res.exit_code == 0

    # List as alice -> sees bundle
    list_res = runner.invoke(
        app, ["collateral", "list", "--user", "alice", "-f", "json"]
    )
    assert list_res.exit_code == 0
    items = json.loads(list_res.stdout)
    assert len(items) == 1
    col_id = items[0]["id"]
    assert items[0]["owner"] == "alice"

    # List as bob without --admin -> isolated empty list
    bob_res = runner.invoke(app, ["collateral", "list", "--user", "bob", "-f", "json"])
    assert bob_res.exit_code == 0
    assert json.loads(bob_res.stdout) == []

    # List as bob with --admin -> sees all
    admin_res = runner.invoke(
        app, ["collateral", "list", "--user", "bob", "--admin", "-f", "table"]
    )
    assert admin_res.exit_code == 0
    assert col_id in admin_res.stdout

    # Inspect
    inspect_res = runner.invoke(
        app, ["collateral", "inspect", col_id, "--user", "alice", "-f", "json"]
    )
    assert inspect_res.exit_code == 0
    inspected = json.loads(inspect_res.stdout)
    assert inspected["id"] == col_id

    # Pin & unpin
    pin_res = runner.invoke(
        app, ["collateral", "pin", col_id, "--user", "alice", "-f", "json"]
    )
    assert pin_res.exit_code == 0
    assert json.loads(pin_res.stdout)["active_pin_count"] == 1

    unpin_res = runner.invoke(
        app, ["collateral", "unpin", col_id, "--user", "alice", "-f", "json"]
    )
    assert unpin_res.exit_code == 0
    assert json.loads(unpin_res.stdout)["active_pin_count"] == 0

    # Promote without --admin -> denied
    promote_denied = runner.invoke(
        app, ["collateral", "promote", col_id, "--user", "alice"]
    )
    assert promote_denied.exit_code == 1

    # Promote with --admin -> succeeds
    promote_ok = runner.invoke(
        app,
        ["collateral", "promote", col_id, "--user", "alice", "--admin", "-f", "json"],
    )
    assert promote_ok.exit_code == 0
    assert json.loads(promote_ok.stdout)["tier"] == "PERMANENT"

    # Evict (non-empty / json mode works cleanly)
    evict_res = runner.invoke(
        app,
        ["collateral", "evict", "--max-age", "10", "--user", "alice", "-f", "json"],
    )
    assert evict_res.exit_code == 0
    assert isinstance(json.loads(evict_res.stdout), list)

    # Delete PERMANENT requires --admin
    del_denied = runner.invoke(app, ["collateral", "delete", col_id, "--user", "alice"])
    assert del_denied.exit_code == 1

    del_ok = runner.invoke(
        app, ["collateral", "delete", col_id, "--user", "alice", "--admin"]
    )
    assert del_ok.exit_code == 0
    assert col_id in del_ok.stdout

    # Purge-unused dry-run & RBAC checks (mine, user, all)
    purge_res = runner.invoke(
        app,
        ["collateral", "purge-unused", "--dry-run", "--user", "alice", "-f", "json"],
    )
    assert purge_res.exit_code == 0
    purge_payload = json.loads(purge_res.stdout)
    assert purge_payload["dry_run"] is True
    assert "reclaimed_bytes" in purge_payload

    purge_all_denied = runner.invoke(
        app,
        ["collateral", "purge-unused", "--all", "--user", "alice"],
    )
    assert purge_all_denied.exit_code == 1

    purge_other_denied = runner.invoke(
        app,
        ["collateral", "purge-unused", "--target-user", "bob", "--user", "alice"],
    )
    assert purge_other_denied.exit_code == 1

    purge_all_ok = runner.invoke(
        app,
        [
            "collateral",
            "purge-unused",
            "--all",
            "--admin",
            "--user",
            "alice",
            "-f",
            "json",
        ],
    )
    assert purge_all_ok.exit_code == 0

    # GC config read (non-admin allowed) & admin write
    gc_read = runner.invoke(app, ["collateral", "gc-config", "-f", "json"])
    assert gc_read.exit_code == 0
    gc_data = json.loads(gc_read.stdout)
    assert gc_data["interval_seconds"] == 300.0

    gc_denied = runner.invoke(
        app, ["collateral", "gc-config", "--interval", "60", "--user", "alice"]
    )
    assert gc_denied.exit_code == 1

    gc_write = runner.invoke(
        app,
        [
            "collateral",
            "gc-config",
            "--interval",
            "90",
            "--max-age",
            "1800",
            "--high-watermark",
            "2048",
            "--admin",
            "--user",
            "alice",
            "-f",
            "json",
        ],
    )
    assert gc_write.exit_code == 0
    gc_updated = json.loads(gc_write.stdout)
    assert gc_updated["interval_seconds"] == 90.0
    assert gc_updated["max_age_seconds"] == 1800
    assert gc_updated["high_watermark_bytes"] == 2048

    gc_clear = runner.invoke(
        app,
        [
            "collateral",
            "gc-config",
            "--disabled",
            "--clear-max-age",
            "--clear-high-watermark",
            "--admin",
            "-f",
            "json",
        ],
    )
    assert gc_clear.exit_code == 0
    gc_cleared = json.loads(gc_clear.stdout)
    assert gc_cleared["enabled"] is False
    assert gc_cleared["max_age_seconds"] is None
    assert gc_cleared["high_watermark_bytes"] is None
