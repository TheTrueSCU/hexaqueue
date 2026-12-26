# `hexaqueue-client` Usage

```python
from hexaqueue_client import ClientConfig, HttpHexaqueueClient, JobSubmitRequest

with HttpHexaqueueClient(ClientConfig(base_url="http://localhost:8000")) as client:
    job_id = client.submit_job(JobSubmitRequest(task_id="t-1", callable_name="mod.fn"))
    print(client.get_job(job_id))
```
