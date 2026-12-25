# `hexaqueue-executors` Usage

## Quickstart

```python
from hexaqueue_executors import HexaqueueExecutor, InMemoryExecutorTransport

# Hermetic local mode
with HexaqueueExecutor(transport=InMemoryExecutorTransport(max_workers=2)) as executor:
    future = executor.submit(sum, [1, 2, 3, 4])
    assert future.result() == 10

# Remote Hexaqueue controller mode
with HexaqueueExecutor(cluster_url="http://localhost:8000", pool="shared") as executor:
    results = list(executor.map(lambda x: x * 2, [1, 2, 3]))
```
