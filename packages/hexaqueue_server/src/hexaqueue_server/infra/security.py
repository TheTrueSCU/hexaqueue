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
from hexaqueue_scanner.adapters.composite import CompositeQuarantineScannerAdapter
from hexaqueue_scanner.adapters.yara import YaraRuleScannerAdapter
from hexaqueue_scanner.domain.config import YaraRuleConfig


def build_default_security_port() -> SecurityQuarantinePort:
    """Construct the default collateral quarantine scanner port.

    Reads ``HEXAQUEUE_SECURITY_SCANNER`` (set to ``noop`` to explicitly disable
    scanning) and ``HEXAQUEUE_YARA_RULES_DIR`` (optional directory containing
    ``.yar`` / ``.yara`` rule files).

    Returns:
        Configured ``SecurityQuarantinePort`` defaulting to
        ``CompositeQuarantineScannerAdapter`` backed by ``YaraRuleScannerAdapter``.

    Notes/Architectural Intent:
        Replaces the legacy unconditional ``NoOpSecurityQuarantineAdapter`` so
        staged collateral bundles are scanned with YARA-X (or its pure-Python
        heuristic fallback when ``yara-x`` is not installed) by default.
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

    yara_engine = YaraRuleScannerAdapter(config=YaraRuleConfig(rule_paths=rule_paths))
    return CompositeQuarantineScannerAdapter(engines=[yara_engine])


__all__ = [
    "build_default_security_port",
]
