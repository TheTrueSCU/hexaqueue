"""Default collateral security quarantine scanner factory for hexaqueue-server.

Notes/Architectural Intent:
    Centralizes construction of the server's default ``SecurityQuarantinePort``
    so both the DI bootstrapper and ``HexaqueueCqrsService`` share one
    YARA-X-backed quarantine scanner without circular or lazy imports.
"""

from __future__ import annotations

import os
from pathlib import Path

from hexaqueue_core.adapters.security.noop import NoOpSecurityQuarantineAdapter
from hexaqueue_core.ports.security import SecurityQuarantinePort
from hexaqueue_scanner.adapters.clamav import ClamAvDaemonAdapter
from hexaqueue_scanner.adapters.composite import CompositeQuarantineScannerAdapter
from hexaqueue_scanner.adapters.yara import YaraRuleScannerAdapter
from hexaqueue_scanner.domain.config import ClamAvConfig, YaraRuleConfig
from hexaqueue_scanner.ports.engine import MalwareScannerEnginePort

_DEFAULT_CLAMAV_SOCKET = "/var/run/clamav/clamd.ctl"
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})


def _build_clamav_engine() -> ClamAvDaemonAdapter | None:
    """Build a ``ClamAvDaemonAdapter`` when configured or its socket is present.

    Returns:
        Configured ``ClamAvDaemonAdapter`` instance, or ``None`` when ClamAV is
        neither explicitly configured/required nor available via local socket.
    """
    host = os.environ.get("HEXAQUEUE_CLAMAV_HOST", "").strip()
    port_raw = os.environ.get("HEXAQUEUE_CLAMAV_PORT", "").strip()
    socket_path = (
        os.environ.get("HEXAQUEUE_CLAMAV_SOCKET", "").strip() or _DEFAULT_CLAMAV_SOCKET
    )
    required = (
        os.environ.get("HEXAQUEUE_CLAMAV_REQUIRED", "").strip().lower()
        in _TRUTHY_VALUES
    )

    if host:
        port = int(port_raw) if port_raw else 3310
        return ClamAvDaemonAdapter(
            config=ClamAvConfig(socket_path=None, host=host, port=port)
        )
    if required or Path(socket_path).exists():
        return ClamAvDaemonAdapter(config=ClamAvConfig(socket_path=socket_path))
    return None


def build_default_security_port() -> SecurityQuarantinePort:
    """Construct the default collateral quarantine scanner port.

    Reads:
    - ``HEXAQUEUE_SECURITY_SCANNER``: set to ``noop`` to explicitly disable scanning.
    - ``HEXAQUEUE_YARA_RULES_DIR``: optional directory containing ``.yar`` / ``.yara`` files.
    - ``HEXAQUEUE_CLAMAV_HOST`` / ``HEXAQUEUE_CLAMAV_PORT``: optional TCP ``clamd`` endpoint.
    - ``HEXAQUEUE_CLAMAV_SOCKET``: UNIX socket path (default ``/var/run/clamav/clamd.ctl``).
    - ``HEXAQUEUE_CLAMAV_REQUIRED``: when truthy, always attach ``ClamAvDaemonAdapter``
      so scans fail closed if ``clamd`` is unreachable.

    Returns:
        Configured ``SecurityQuarantinePort`` defaulting to
        ``CompositeQuarantineScannerAdapter`` backed by ``YaraRuleScannerAdapter``
        and (when configured or present) ``ClamAvDaemonAdapter``.

    Notes/Architectural Intent:
        Combines fast raw-byte YARA-X rules with ClamAV deep archive unpacking
        (``.tar.gz``, ``.zip``, ``.whl``) inside a single fail-closed composite port.
    """
    mode = os.environ.get("HEXAQUEUE_SECURITY_SCANNER", "").strip().lower()
    if mode == "noop":
        return NoOpSecurityQuarantineAdapter()

    rule_paths: list[str] = []
    rules_dir_raw = os.environ.get("HEXAQUEUE_YARA_RULES_DIR", "").strip()
    if rules_dir_raw:
        rules_dir = Path(rules_dir_raw)
        if rules_dir.is_dir():
            for ext in ("*.yar", "*.yara"):
                rule_paths.extend(str(p) for p in sorted(rules_dir.glob(ext)))

    engines: list[MalwareScannerEnginePort] = [
        YaraRuleScannerAdapter(config=YaraRuleConfig(rule_paths=rule_paths))
    ]
    clamav_engine = _build_clamav_engine()
    if clamav_engine is not None:
        engines.append(clamav_engine)

    return CompositeQuarantineScannerAdapter(engines=engines)


__all__ = [
    "build_default_security_port",
]
