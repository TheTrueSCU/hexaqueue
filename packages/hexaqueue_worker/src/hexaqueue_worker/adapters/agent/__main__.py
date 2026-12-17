"""Module entrypoint for ``python -m hexaqueue_worker.adapters.agent``.

Notes/Architectural Intent:
    Preserves ``python -m hexaqueue_worker.adapters.agent`` execution for systemd
    and OCI burst worker units after splitting ``agent.py`` into a subpackage.
"""

from __future__ import annotations

from hexaqueue_worker.adapters.agent.worker import main

if __name__ == "__main__":
    main()
