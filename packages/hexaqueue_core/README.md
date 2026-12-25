# 🧩 `hexaqueue-core`

> Pure domain models, lifecycle state machines, scheduling algorithms, and hexagonal port interfaces for Hexaqueue.

[![PyPI: hexaqueue-core](https://img.shields.io/pypi/v/hexaqueue-core.svg)](https://pypi.org/project/hexaqueue-core/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Coverage](https://codecov.io/github/TheTrueSCU/hexaqueue/graph/badge.svg?component=hexaqueue_core)](https://codecov.io/github/TheTrueSCU/hexaqueue)
[![Part of Hexaqueue](https://img.shields.io/badge/part%20of-hexaqueue-blue.svg)](https://dopplereffect.us/hexaqueue/)
[![Built with Hexastack](https://img.shields.io/badge/built%20with-hexastack-blueviolet.svg)](https://dopplereffect.us/hexastack/)
[![Governed by Hexaqual](https://img.shields.io/badge/governed%20by-hexaqual-10b981.svg)](https://dopplereffect.us/hexaqual/)
[![Tested on Hexaqueue](https://img.shields.io/badge/tested%20on-hexaqueue-blue.svg)](https://dopplereffect.us/hexaqueue/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](../../LICENSE)

> Part of the [**Hexaqueue Scheduler**](https://dopplereffect.us/hexaqueue/) · Built on [**Hexastack**](https://dopplereffect.us/hexastack/) · Governed by [**Hexaqual**](https://dopplereffect.us/hexaqual/).

---

## 🏗️ Architecture & Dependencies

```mermaid
graph TD
    subgraph S1["Hexaqueue Dependents"]
        CLI["hexaqueue-cli"]
        SERVER["hexaqueue-server"]
        WORKER["hexaqueue-worker"]
        COLLATERAL["hexaqueue-collateral"]
        SCANNER["hexaqueue-scanner"]
        MONITOR["hexaqueue-monitor"]
        DASH["hexaqueue-dashboard"]
    end

    subgraph S2["hexaqueue-core"]
        DOMAIN["domain (Job, Task, Collateral, Hierarchy, State Machines)"]
        PORTS["ports (ComputeResource, Storage, Scanner, LogStream, Budget)"]
    end

    subgraph S3["Hexastack Foundation"]
        HS_CORE["hexastack-core (DI ContainerPort & base ports)"]
        HS_CQRS["hexastack-cqrs (Commands, Queries, Events)"]
    end

    CLI --> S2
    SERVER --> S2
    WORKER --> S2
    COLLATERAL --> S2
    SCANNER --> S2
    MONITOR --> S2
    DASH --> S2

    S2 --> HS_CORE
    S2 --> HS_CQRS
```

---

## 🔑 Key Responsibilities
- **Domain Entities**: `JobSpec`, `TaskSpec`, `RunSpec`, `CollateralBundle`, `ResourceRequirements`, `WorkerRegistration`, `SliceReportPayload`.
- **Lifecycle State Machines**: `JobState` (`SUBMITTED`, `BLOCKED`, `PENDING`, `PROVISIONING`, `RUNNING`, `CLEANUP`, `DONE`) and aggregated `RunState` roll-up.
- **Hexagonal Ports & Adapters**: `ComputeResourcePort`, `PresignedStoragePort` (`OciPresignedStorageAdapter`), `StorageVolumePort`, `ExecutionRuntimePort`, `BudgetAccountingPort`, `CostRateModelPort`, `BastionAccessPort`, `PayloadCodecPort`.
- **Safe Binary Payload Codecs & Negotiation** *(zero network `pickle`)*:
  - `PayloadContentType` (`application/json`, `application/msgpack`, `application/vnd.apache.arrow.stream`, `application/octet-stream`), `ContentEncoding` (`identity`, `gzip`, `zstd`, `lz4`), and RFC 9110 `negotiate_content_type()` / `negotiate_content_encoding()` with transparent JSON fallback.
  - `JsonPayloadCodec`, `MsgpackPayloadCodec` (with typed control-plane structs `WorkerHeartbeatStruct`, `SliceResultStruct`, `WorkerRegisterStruct`), and `ArrowIpcPayloadCodec`.
  - Compression framing (`compress_payload`, `decompress_payload`, `is_encoding_available`) with a 512-byte threshold gate (`DEFAULT_COMPRESSION_THRESHOLD_BYTES`); optional `zstandard` and `lz4.frame` codecs are loaded via `optional_dependency` / `require_dependency`.
  - `CodecRegistry` for header-driven `encode_for_accept()` / `decode_request()` dispatch.
