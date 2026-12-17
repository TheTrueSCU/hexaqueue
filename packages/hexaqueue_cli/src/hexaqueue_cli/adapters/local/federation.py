"""Federated multi-cluster node discovery for hq CLI."""

import httpx
from hexastack_core.adapters.logging import get_logger

from hexaqueue_cli.adapters.context_store import get_default_context_store
from hexaqueue_cli.adapters.local.client import LocalClientAdapter
from hexaqueue_cli.domain.session import get_default_session
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_LOGGER = get_logger(__name__)


async def list_federated_nodes(
    *,
    include_local: bool = True,
    user_id: str = "default",
    elevate: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[NodeTelemetryPulse]:
    """Query local workers and all configured remote cluster contexts, tagging each node.

    Args:
        include_local: Include in-process local session workers.
        user_id: Fallback requesting user identity when a context has no bound user.
        elevate: Administrative elevation flag.
        transport: Optional custom ``httpx.AsyncBaseTransport`` for hermetic testing.

    Returns:
        Merged list of NodeTelemetryPulse items tagged with ``context:<name>``.
    """
    merged: list[NodeTelemetryPulse] = []

    if include_local:
        local_client = LocalClientAdapter(session=get_default_session())
        for node in await local_client.get_nodes(user_id=user_id, elevate=elevate):
            merged.append(
                node.model_copy(update={"worker_id": f"local:{node.worker_id}"})
            )

    cfg = get_default_context_store().load()
    for name in sorted(cfg.contexts):
        ctx = cfg.contexts[name]
        effective_user = ctx.user_id if user_id == "default" else user_id
        remote_client = LocalClientAdapter(
            controller_url=ctx.controller_url,
            admin_token=ctx.token.get_secret_value() if ctx.token is not None else None,
            transport=transport,
            context_name=name,
        )
        try:
            remote_nodes = await remote_client.get_nodes(
                user_id=effective_user, elevate=elevate
            )
        except Exception as exc:
            _LOGGER.debug(f"Skipping unreachable federated context '{name}': {exc}")
            continue
        for node in remote_nodes:
            merged.append(
                node.model_copy(update={"worker_id": f"{name}:{node.worker_id}"})
            )

    return merged
