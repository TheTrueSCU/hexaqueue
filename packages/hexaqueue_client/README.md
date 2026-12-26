# `hexaqueue-client`

> Typed Python HTTP client SDK for submitting and monitoring Hexaqueue jobs, runs, and teams.

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Part of Hexaqueue](https://img.shields.io/badge/part%20of-hexaqueue-blue.svg)](https://dopplereffect.us/hexaqueue/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](../../LICENSE)

## Quickstart

```python
from hexaqueue_client import ClientConfig, HttpHexaqueueClient, JobSubmitRequest

config = ClientConfig(
    base_url="http://localhost:8000",
    api_token="hxq_...",
    prefer_msgpack=True,
    enable_compression=True,
)
with HttpHexaqueueClient(config) as client:
    job_id = client.submit_job(
        JobSubmitRequest(task_id="t-1", callable_name="pkg.fn", payload={"args": [1]})
    )
    status = client.get_job(job_id)
    print(status.state, status.result)
```

## Architecture

- **`domain/`**: `ClientConfig`, `JobSubmitRequest`, `JobStatusResponse`, `RunSubmitRequest`, `RunStatusResponse`, and typed errors.
- **`ports/`**: `HexaqueueClientPort` ABC.
- **`adapters/`**: `HttpHexaqueueClient` (`httpx` + `hexaqueue_core.adapters.codec.CodecRegistry`) and `InMemoryHexaqueueClient`.
