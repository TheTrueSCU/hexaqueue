"""Unit tests for GcpManagedInstanceGroupAdapter."""

import logging
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.credentials import GcpCredentialsConfig
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.pool import InstancePoolState, PoolScaleRequest
from hexaqueue_server.adapters.cloud import gcp as gcp_mod
from hexaqueue_server.adapters.cloud.gcp import (
    GcpInstancePoolAdapter,
    GcpManagedInstanceGroupAdapter,
)


@pytest.mark.asyncio
async def test_gcp_mig_local_simulation() -> None:
    """Verify local pool registration, listing, and scaling."""
    adapter = GcpManagedInstanceGroupAdapter()
    pool = InstancePoolState(
        pool_id="mig-test-local",
        provider=CspProvider.GCP,
        min_nodes=0,
        max_nodes=10,
        desired_nodes=2,
        current_nodes=2,
    )
    adapter.register_mock_pool(pool)

    pools = await adapter.list_pools()
    count = len(pools)
    assert count == 1

    state = await adapter.get_pool_state("mig-test-local")
    nodes = state.current_nodes
    assert nodes == 2

    scale_res = await adapter.scale_pool(
        PoolScaleRequest(pool_id="mig-test-local", target_nodes=6, reason="Batch load")
    )
    ok = scale_res.success
    assert ok is True
    target = scale_res.target_nodes
    assert target == 6

    updated = await adapter.get_pool_state("mig-test-local")
    updated_nodes = updated.current_nodes
    assert updated_nodes == 6


@pytest.mark.asyncio
async def test_gcp_mig_with_client() -> None:
    """Verify GCP adapter interactions with injected compute client."""
    mock_client = MagicMock()
    mock_mig = MagicMock()
    mock_mig.target_size = 4
    mock_mig.name = "mig-prod"
    mock_client.get.return_value = mock_mig
    mock_client.list.return_value = [mock_mig]

    adapter = GcpManagedInstanceGroupAdapter(
        compute_client=mock_client,
        project="my-proj",
        zone="europe-west1-b",
    )
    pools = await adapter.list_pools()
    assert len(pools) == 1
    assert pools[0].pool_id == "mig-prod"

    state = await adapter.get_pool_state("mig-prod")
    p_id = state.pool_id
    assert p_id == "mig-prod"
    curr = state.current_nodes
    assert curr == 4

    res = await adapter.scale_pool(
        PoolScaleRequest(pool_id="mig-prod", target_nodes=8, reason="Scale out")
    )
    ok = res.success
    assert ok is True
    mock_client.resize.assert_called_once_with(
        project="my-proj",
        zone="europe-west1-b",
        instance_group_manager="mig-prod",
        size=8,
    )


@pytest.mark.asyncio
async def test_gcp_mig_not_found() -> None:
    """Verify error when MIG is missing."""
    adapter = GcpManagedInstanceGroupAdapter()
    with pytest.raises(HexaqueueError, match="not found"):
        await adapter.get_pool_state("nonexistent-mig")


@pytest.mark.asyncio
async def test_gcp_instance_pool_local_simulation_and_bounds() -> None:
    """Verify GcpInstancePoolAdapter Always-Free e2-micro lifecycle and max=1 bound."""
    adapter = GcpInstancePoolAdapter(zone="us-central1-a")
    pool = InstancePoolState(
        pool_id="hq-gcp-e2-micro",
        provider=CspProvider.GCP,
        min_nodes=0,
        max_nodes=1,
        desired_nodes=0,
        current_nodes=0,
    )
    adapter.register_mock_pool(pool)

    listed = await adapter.list_pools()
    list_len = len(listed)
    assert list_len == 1

    up_res = await adapter.scale_pool(
        PoolScaleRequest(
            pool_id="hq-gcp-e2-micro",
            target_nodes=1,
            reason="x86_64 spillover",
        )
    )
    up_ok = up_res.success
    assert up_ok is True
    up_target = up_res.target_nodes
    assert up_target == 1

    state_up = await adapter.get_pool_state("hq-gcp-e2-micro")
    curr_up = state_up.current_nodes
    assert curr_up == 1

    with pytest.raises(HexaqueueError, match="Always-Free"):
        await adapter.scale_pool(
            PoolScaleRequest(
                pool_id="hq-gcp-e2-micro",
                target_nodes=2,
                reason="Exceed Always-Free limit",
            )
        )


@pytest.mark.asyncio
async def test_gcp_instance_pool_with_client_start_stop() -> None:
    """Verify GcpInstancePoolAdapter delegates start/stop to Compute InstancesClient."""
    mock_client = MagicMock()
    stopped_inst = MagicMock()
    stopped_inst.name = "hq-gcp-e2-micro"
    stopped_inst.status = "TERMINATED"
    mock_client.get.return_value = stopped_inst
    mock_client.list.return_value = [stopped_inst]

    adapter = GcpInstancePoolAdapter(
        instances_client=mock_client,
        project="hexaqueue-free",
        zone="us-west1-b",
    )
    pools = await adapter.list_pools()
    pool_count = len(pools)
    assert pool_count == 1
    assert pools[0].current_nodes == 0

    start_res = await adapter.scale_pool(
        PoolScaleRequest(
            pool_id="hq-gcp-e2-micro",
            target_nodes=1,
            reason="Start subordinate e2-micro",
        )
    )
    assert start_res.success is True
    mock_client.start.assert_called_once_with(
        project="hexaqueue-free",
        zone="us-west1-b",
        instance="hq-gcp-e2-micro",
    )

    running_inst = MagicMock()
    running_inst.name = "hq-gcp-e2-micro"
    running_inst.status = "RUNNING"
    mock_client.get.return_value = running_inst

    stop_res = await adapter.scale_pool(
        PoolScaleRequest(
            pool_id="hq-gcp-e2-micro",
            target_nodes=0,
            reason="Scale to zero",
        )
    )
    assert stop_res.success is True
    mock_client.stop.assert_called_once_with(
        project="hexaqueue-free",
        zone="us-west1-b",
        instance="hq-gcp-e2-micro",
    )


def test_from_credentials_service_account_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify service_account_file is passed explicitly to the compute client."""
    fake_creds = object()
    fake_client = object()
    mock_sa_mod = MagicMock()
    mock_sa_mod.Credentials.from_service_account_file.return_value = fake_creds
    mock_compute_mod = MagicMock()
    mock_compute_mod.InstanceGroupManagersClient.return_value = fake_client

    def fake_opt_dep(name: str) -> MagicMock | None:
        if name == "google.cloud.compute_v1":
            return mock_compute_mod
        if name == "google.oauth2.service_account":
            return mock_sa_mod
        return None

    monkeypatch.setattr(gcp_mod, "optional_dependency", fake_opt_dep)
    creds = GcpCredentialsConfig(
        project_id="hexaqueue-gcp-poc",
        zone="us-west4-a",
        service_account_file="/tmp/fake-sa.json",
    )
    adapter = GcpManagedInstanceGroupAdapter.from_credentials(credentials=creds)

    mock_sa_mod.Credentials.from_service_account_file.assert_called_once_with(
        "/tmp/fake-sa.json"
    )
    mock_compute_mod.InstanceGroupManagersClient.assert_called_once_with(
        credentials=fake_creds
    )
    attached = adapter._client is fake_client
    assert attached is True


def test_from_credentials_service_account_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify inline service_account_json is parsed and passed to the client."""
    fake_creds = object()
    fake_client = object()
    mock_sa_mod = MagicMock()
    mock_sa_mod.Credentials.from_service_account_info.return_value = fake_creds
    mock_compute_mod = MagicMock()
    mock_compute_mod.InstancesClient.return_value = fake_client

    def fake_opt_dep(name: str) -> MagicMock | None:
        if name == "google.cloud.compute_v1":
            return mock_compute_mod
        if name == "google.oauth2.service_account":
            return mock_sa_mod
        return None

    monkeypatch.setattr(gcp_mod, "optional_dependency", fake_opt_dep)
    creds = GcpCredentialsConfig(
        project_id="hexaqueue-gcp-poc",
        zone="us-west4-a",
        service_account_json=SecretStr('{"type":"service_account","project_id":"p"}'),
    )
    adapter = GcpInstancePoolAdapter.from_credentials(credentials=creds)

    mock_sa_mod.Credentials.from_service_account_info.assert_called_once_with(
        {"type": "service_account", "project_id": "p"}
    )
    mock_compute_mod.InstancesClient.assert_called_once_with(credentials=fake_creds)
    attached = adapter._client is fake_client
    assert attached is True


def test_from_credentials_adc_and_warning_on_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify ADC fallback succeeds and client init errors log a warning."""
    fake_client = object()
    mock_compute_mod = MagicMock()
    mock_compute_mod.InstanceGroupManagersClient.return_value = fake_client
    monkeypatch.setattr(
        gcp_mod,
        "optional_dependency",
        lambda name: mock_compute_mod if name == "google.cloud.compute_v1" else None,
    )

    creds = GcpCredentialsConfig(
        project_id="hexaqueue-gcp-poc",
        zone="us-west4-a",
        use_workload_identity=True,
    )
    adapter = GcpManagedInstanceGroupAdapter.from_credentials(credentials=creds)
    mock_compute_mod.InstanceGroupManagersClient.assert_called_once_with()
    attached = adapter._client is fake_client
    assert attached is True

    mock_compute_mod.InstanceGroupManagersClient.side_effect = RuntimeError("boom")
    with caplog.at_level(logging.WARNING, logger=gcp_mod.__name__):
        fallback_adapter = GcpManagedInstanceGroupAdapter.from_credentials(
            credentials=creds
        )

    is_none = fallback_adapter._client is None
    assert is_none is True
    assert "Failed to initialize GCP compute client" in caplog.text


@pytest.mark.asyncio
async def test_scale_pool_injects_mesh_auth_key_into_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify scale_pool clones the MIG template with hq-tailscale-auth-key before resizing."""
    from types import SimpleNamespace

    from pydantic import SecretStr

    existing_item = SimpleNamespace(key="startup-script", value="#!/bin/bash")
    stale_key_item = SimpleNamespace(key="hq-tailscale-auth-key", value="old-key")
    base_tpl = SimpleNamespace(
        properties=SimpleNamespace(
            metadata=SimpleNamespace(items=[existing_item, stale_key_item])
        )
    )
    mig = SimpleNamespace(
        name="hq-gcp-worker-pool",
        target_size=0,
        instance_template="projects/p/global/instanceTemplates/base-tpl-1",
    )

    mock_mig_client = MagicMock()
    mock_mig_client.get.return_value = mig
    mock_tpl_client = MagicMock()
    mock_tpl_client.get.return_value = base_tpl
    mock_tpl_client.insert.return_value = SimpleNamespace(result=lambda: None)
    mock_mig_client.set_instance_template.return_value = SimpleNamespace(
        result=lambda: None
    )

    monkeypatch.setattr(gcp_mod, "optional_dependency", lambda _: None)
    adapter = GcpManagedInstanceGroupAdapter(
        compute_client=mock_mig_client,
        project="hexaqueue-gcp-poc",
        zone="us-west4-a",
        instance_templates_client=mock_tpl_client,
    )

    res = await adapter.scale_pool(
        PoolScaleRequest(
            pool_id="hq-gcp-worker-pool",
            target_nodes=1,
            mesh_auth_key=SecretStr("tskey-auth-fresh-123"),
        )
    )
    assert res.success is True
    mock_tpl_client.get.assert_called_once_with(
        project="hexaqueue-gcp-poc", instance_template="base-tpl-1"
    )
    mock_tpl_client.insert.assert_called_once()
    inserted_tpl = mock_tpl_client.insert.call_args.kwargs["instance_template_resource"]
    items = inserted_tpl["properties"].metadata.items
    key_items = [
        i
        for i in items
        if (i.get("key") if isinstance(i, dict) else i.key) == "hq-tailscale-auth-key"
    ]
    assert len(key_items) == 1
    assert key_items[0]["value"] == "tskey-auth-fresh-123"
    mock_mig_client.set_instance_template.assert_called_once()
    mock_mig_client.resize.assert_called_once_with(
        project="hexaqueue-gcp-poc",
        zone="us-west4-a",
        instance_group_manager="hq-gcp-worker-pool",
        size=1,
    )


@pytest.mark.asyncio
async def test_scale_pool_mesh_key_validation_and_missing_templates_client() -> None:
    """Verify whitespace keys and missing templates client fail closed before resize."""
    from types import SimpleNamespace

    from pydantic import SecretStr

    mock_mig_client = MagicMock()
    mock_mig_client.get.return_value = SimpleNamespace(
        name="hq-gcp-worker-pool",
        target_size=0,
        instance_template="projects/p/global/instanceTemplates/base-tpl-1",
    )
    adapter = GcpManagedInstanceGroupAdapter(
        compute_client=mock_mig_client,
        project="hexaqueue-gcp-poc",
        zone="us-west4-a",
    )

    with pytest.raises(HexaqueueError, match="InstanceTemplatesClient"):
        await adapter.scale_pool(
            PoolScaleRequest(
                pool_id="hq-gcp-worker-pool",
                target_nodes=1,
                mesh_auth_key=SecretStr("tskey-auth-ok"),
            )
        )
    with pytest.raises(HexaqueueError, match="whitespace"):
        await adapter.scale_pool(
            PoolScaleRequest(
                pool_id="hq-gcp-worker-pool",
                target_nodes=1,
                mesh_auth_key=SecretStr("bad key\nwith newline"),
            )
        )
    mock_mig_client.resize.assert_not_called()
