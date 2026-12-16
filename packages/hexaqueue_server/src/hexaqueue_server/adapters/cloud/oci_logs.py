"""Oracle Cloud Infrastructure (OCI) Logging Search adapter for infra logs.

Notes/Architectural Intent:
    Implements InfraLogQueryPort using ``oci.loggingsearch.LogSearchClient``
    for read-only post-termination inspection of worker systemd journal entries
    and worker subnet VCN flow logs. Degrades gracefully when unconfigured or
    when the optional ``oci`` SDK extra is not installed.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.infra_logs import (
    InfraLogEntry,
    InfraLogQuery,
    InfraLogQueryResult,
    InfraLogSource,
)
from hexaqueue_core.ports.infra_logs import InfraLogQueryPort
from hexaqueue_core.utils.imports import optional_dependency

__all__ = [
    "NoOpInfraLogQueryAdapter",
    "OciInfraLogQueryAdapter",
]


def _sanitize_query_literal(value: str) -> str:
    """Strip quote and control characters from user-supplied filter values."""
    cleaned = value.replace("\\", "").replace('"', "").replace("'", "")
    return " ".join(cleaned.splitlines()).strip()


def _parse_oci_timestamp(raw: Any) -> datetime:
    """Parse an OCI Logging Search timestamp string or epoch into UTC datetime."""
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    if isinstance(raw, (int, float)):
        seconds = raw / 1000.0 if raw > 1e12 else float(raw)
        return datetime.fromtimestamp(seconds, tz=UTC)
    if isinstance(raw, str) and raw.strip():
        normalized = raw.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def _normalize_oci_record(item: Any) -> InfraLogEntry:
    """Convert an OCI SearchResult object or dict into an InfraLogEntry."""
    raw_data = getattr(item, "data", item)
    if not isinstance(raw_data, dict):
        raw_data = {}

    log_content = raw_data.get("logContent")
    if not isinstance(log_content, dict):
        log_content = raw_data

    inner_data = log_content.get("data")
    if not isinstance(inner_data, dict):
        inner_data = {}

    source_name = str(log_content.get("source") or raw_data.get("source") or "").lower()
    if "flow" in source_name or "srcaddr" in inner_data or "dstaddr" in inner_data:
        source = InfraLogSource.FLOW_LOG
    else:
        source = InfraLogSource.WORKER_JOURNAL

    message = (
        inner_data.get("message")
        or inner_data.get("MESSAGE")
        or log_content.get("message")
        or raw_data.get("message")
        or ""
    )
    if not message and inner_data:
        message = " ".join(f"{k}={v}" for k, v in sorted(inner_data.items()))

    node_id = (
        inner_data.get("hostname")
        or inner_data.get("_HOSTNAME")
        or inner_data.get("host")
        or log_content.get("subject")
    )
    ip_address = inner_data.get("srcaddr") or inner_data.get("ip")
    level = inner_data.get("level") or inner_data.get("action")
    raw_id = log_content.get("id") or raw_data.get("id")
    ts = _parse_oci_timestamp(
        log_content.get("time") or raw_data.get("time") or inner_data.get("timestamp")
    )

    return InfraLogEntry(
        timestamp=ts,
        source=source,
        message=str(message),
        node_id=str(node_id) if node_id else None,
        ip_address=str(ip_address) if ip_address else None,
        level=str(level) if level else None,
        raw_id=str(raw_id) if raw_id else None,
    )


class NoOpInfraLogQueryAdapter(InfraLogQueryPort):
    """Disabled fallback adapter when no cloud logging backend is configured.

    Notes/Architectural Intent:
        Allows local and hermetic deployments to mount ``/v1/cluster/infra-logs``
        and return an explicit ``enabled=False`` status without errors.
    """

    def is_enabled(self) -> bool:
        """Return False because no cloud logging backend is configured.

        Returns:
            Always ``False``.

        Notes/Architectural Intent:
            Signals to callers that infrastructure log search is inactive.
        """
        return False

    async def query_logs(self, query: InfraLogQuery) -> InfraLogQueryResult:
        """Return an empty disabled InfraLogQueryResult.

        Args:
            query: Unused InfraLogQuery filter specification.

        Returns:
            InfraLogQueryResult with ``enabled=False``.

        Notes/Architectural Intent:
            Preserves uniform API response structure when logging is off.
        """
        _ = query
        return InfraLogQueryResult(
            entries=(),
            enabled=False,
            provider="none",
            status_message="Infrastructure log search is not configured.",
        )


class OciInfraLogQueryAdapter(InfraLogQueryPort):
    """OCI Logging Search adapter implementing InfraLogQueryPort.

    Notes/Architectural Intent:
        Queries the ``hq-infra-logs`` log group (``hq-worker-systemd-journal``
        and ``hq-worker-subnet-flow-logs``) using read-only OCI Logging Search
        permissions scoped to the controller dynamic group.
    """

    def __init__(
        self,
        *,
        compartment_id: str | None = None,
        log_group_id: str | None = None,
        search_client: Any | None = None,
    ) -> None:
        """Initialize the OCI Logging Search adapter.

        Args:
            compartment_id: Optional OCI compartment OCID override.
            log_group_id: Optional OCI log group OCID override.
            search_client: Optional pre-built ``LogSearchClient`` for testing.

        Notes/Architectural Intent:
            Falls back to ``HEXAQUEUE_OCI_COMPARTMENT_ID`` / ``OCI_COMPARTMENT_ID``
            and ``HEXAQUEUE_OCI_LOG_GROUP_ID`` environment variables.
        """
        self._compartment_id = (
            compartment_id
            or os.environ.get("HEXAQUEUE_OCI_COMPARTMENT_ID", "").strip()
            or os.environ.get("OCI_COMPARTMENT_ID", "").strip()
        )
        self._log_group_id = (
            log_group_id
            or os.environ.get("HEXAQUEUE_OCI_LOG_GROUP_ID", "").strip()
            or os.environ.get("OCI_LOG_GROUP_ID", "").strip()
        )
        self._search_client = search_client

    def is_enabled(self) -> bool:
        """Return True if OCI compartment is configured and SDK/client is ready.

        Returns:
            Boolean indicating whether OCI Logging Search can execute queries.

        Notes/Architectural Intent:
            Avoids importing ``oci`` eagerly unless needed.
        """
        if not self._compartment_id:
            return False
        if self._search_client is not None:
            return True
        return optional_dependency("oci") is not None

    def _get_client(self) -> Any:
        """Resolve or instantiate the OCI LogSearchClient."""
        if self._search_client is not None:
            return self._search_client
        oci = optional_dependency("oci")
        if oci is None:
            msg = "oci package is required for OCI Logging Search"
            raise HexaqueueError(msg)
        signer_type = os.environ.get("HEXAQUEUE_OCI_AUTH", "auto").strip().lower()
        if signer_type == "instance_principal":
            signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
            return oci.loggingsearch.LogSearchClient(config={}, signer=signer)
        try:
            config = oci.config.from_file()
            return oci.loggingsearch.LogSearchClient(config=config)
        except Exception:
            signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
            return oci.loggingsearch.LogSearchClient(config={}, signer=signer)

    def _build_search_query(self, query: InfraLogQuery) -> str:
        """Build an OCI Logging Search DSL query string from InfraLogQuery."""
        scope = (
            f'"{self._compartment_id}/{self._log_group_id}"'
            if self._log_group_id
            else f'"{self._compartment_id}"'
        )
        clauses: list[str] = [f"search {scope}"]
        if query.source == InfraLogSource.WORKER_JOURNAL:
            clauses.append('source="hq-worker-systemd-journal"')
        elif query.source == InfraLogSource.FLOW_LOG:
            clauses.append('source="hq-worker-subnet-flow-logs"')

        if query.node_id:
            safe_node = _sanitize_query_literal(query.node_id)
            if safe_node:
                clauses.append(f"*{safe_node}*")
        if query.ip_address:
            safe_ip = _sanitize_query_literal(query.ip_address)
            if safe_ip:
                clauses.append(f"*{safe_ip}*")
        if query.text:
            safe_text = _sanitize_query_literal(query.text)
            if safe_text:
                clauses.append(f'"{safe_text}"')

        return " | where ".join(clauses) if len(clauses) > 1 else clauses[0]

    def _execute_search(self, query: InfraLogQuery) -> list[InfraLogEntry]:
        """Execute synchronous OCI search_logs call and normalize results."""
        oci = optional_dependency("oci")
        client = self._get_client()
        now = datetime.now(UTC)
        time_end = query.until or now
        time_start = query.since or (time_end - timedelta(hours=1))
        search_query = self._build_search_query(query)

        if oci is not None and hasattr(oci, "loggingsearch"):
            details = oci.loggingsearch.models.SearchLogsDetails(
                time_start=time_start,
                time_end=time_end,
                search_query=search_query,
                is_return_field_info=False,
            )
            response = client.search_logs(
                search_logs_details=details,
                limit=query.limit,
            )
        else:
            response = client.search_logs(
                search_logs_details={
                    "time_start": time_start,
                    "time_end": time_end,
                    "search_query": search_query,
                    "is_return_field_info": False,
                },
                limit=query.limit,
            )

        data = getattr(response, "data", None)
        results = getattr(data, "results", None) or []
        entries = [_normalize_oci_record(item) for item in results[: query.limit]]
        entries.sort(key=lambda entry: entry.timestamp)
        return entries

    async def query_logs(self, query: InfraLogQuery) -> InfraLogQueryResult:
        """Query OCI Logging Search asynchronously.

        Args:
            query: Typed InfraLogQuery filter specification.

        Returns:
            InfraLogQueryResult with normalized entries or disabled status.

        Raises:
            HexaqueueError: If the OCI Logging Search request fails.

        Notes/Architectural Intent:
            Runs the blocking OCI SDK call inside ``asyncio.to_thread`` so the
            FastAPI event loop is never blocked.
        """
        if not self.is_enabled():
            return InfraLogQueryResult(
                entries=(),
                enabled=False,
                provider="oci",
                status_message="OCI Logging is not configured or oci SDK is unavailable.",
            )
        try:
            entries = await asyncio.to_thread(self._execute_search, query)
        except HexaqueueError:
            raise
        except Exception as exc:
            msg = f"OCI Logging Search query failed: {exc}"
            raise HexaqueueError(msg) from exc

        return InfraLogQueryResult(
            entries=tuple(entries),
            enabled=True,
            provider="oci",
            status_message=f"Returned {len(entries)} entry/entries from OCI Logging.",
        )
