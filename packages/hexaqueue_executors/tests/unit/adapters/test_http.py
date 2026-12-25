"""Unit tests for hexaqueue_executors.adapters.http."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hexaqueue_executors.adapters.http import HttpExecutorTransport
from hexaqueue_executors.domain.models import (
    ExecutorConfig,
    ExecutorSubmissionError,
    ExecutorTaskRequest,
    ExecutorTaskState,
)


class _StubHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path == "/v1/jobs":
            payload = {"job_id": "remote-123"}
        elif self.path.endswith("/cancel"):
            payload = {"cancelled": True}
        else:
            payload = {}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        payload = {"state": "COMPLETED", "result": {"ok": True}}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_http_transport_submit_poll_cancel() -> None:
    """HttpExecutorTransport talks JSON to submit, poll, and cancel endpoints."""
    server = HTTPServer(("127.0.0.1", 0), _StubHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        transport = HttpExecutorTransport(
            ExecutorConfig(cluster_url=f"http://127.0.0.1:{port}", pool="shared")
        )
        req = ExecutorTaskRequest(
            task_id="t-1",
            callable_name="mod.fn",
            payload_json=b'{"args":[1],"kwargs":{}}',
        )
        job_id = transport.submit_task(req, lambda x: x, (1,), {})
        assert job_id == "remote-123"

        snap = transport.poll_task(job_id)
        assert snap.state is ExecutorTaskState.COMPLETED
        assert json.loads((snap.result_json or b"null").decode("utf-8")) == {"ok": True}

        assert transport.cancel_task(job_id) is True
        transport.close()
    finally:
        server.shutdown()
        server.server_close()


def test_http_transport_connection_error() -> None:
    """Unreachable controller raises ExecutorSubmissionError."""
    transport = HttpExecutorTransport(
        ExecutorConfig(cluster_url="http://127.0.0.1:1", request_timeout_seconds=1.0)
    )
    with pytest.raises(ExecutorSubmissionError):
        transport.poll_task("missing")
