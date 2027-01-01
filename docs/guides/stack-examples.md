# Stack Examples

Hexaqueue topology manifests declare **only** your explicit compute, database, storage, and controller nodes. Running `hq topology plan` passes the manifest through `infer_topology()` to automatically synthesize:

- Regional `image_store` nodes for every `(provider, region)` with a `worker_pool`
- `image_store -> worker_pool` (`pinned image`) edges
- Controller links (`private_vcn` intra-region, `tailscale` cross-cloud for workers, `manage images` for image stores) when exactly one controller is declared
- `worker_pool -> storage_cas` edges (`private_vcn` intra-region, `HTTPS PAR (presigned URL)` cross-cloud) when exactly one CAS bucket is declared

> [!TIP]
> Explicit-to-inferred transitions appear with the **`[i]` (`implied`)** badge in `hq topology plan` diffs, so you can delete redundant boilerplate edges without worrying about losing connectivity in your diagram.

---

## 1. Hybrid OCI + GCP Spillover (Live Deployment)

The canonical production manifest at `deploy/topologies/oci-gcp.yaml` models an OCI-hosted control plane (`us-phoenix-1`) with three OCI burst pools (`A1.Flex`, `A4.Flex`, `E5.Flex`) and a scale-to-zero GCP Spot spillover MIG (`us-west4`).

```bash
uv run hq topology plan deploy/topologies/oci-gcp.yaml --diagram topology.mmd
```

**Manifest summary** (7 declared nodes, `edges: []`):

- `oci-controller`, `oci-adb`, `oci-cas`
- `oci-a1-pool` (`VM.Standard.A1.Flex`, `arm64`, Always-Free)
- `oci-a4-pool` (`VM.Standard.A4.Flex`, `arm64`, burst, `PHX-AD-3`)
- `oci-e5-pool` (`VM.Standard.E5.Flex`, `amd64`, burst)
- `gcp-spillover` (`e2-standard-4`, `amd64`, Spot, `us-west4-a`)

**Rendered topology** (9 nodes, 16 inferred edges):

```mermaid
flowchart LR
    classDef added fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d;
    classDef modified fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#78350f;
    classDef removed fill:#fee2e2,stroke:#dc2626,stroke-width:2px,stroke-dasharray: 5 5,color:#7f1d1d;
    subgraph sg_GCP["GCP us-west4"]
        gcp_spillover["GCP Spillover MIG (AMD64 Spot) (worker_pool)"]
        gcp_us_west4_images["GCP Custom Images (image_store)"]
    end
    subgraph sg_OCI["OCI us-phoenix-1"]
        oci_a1_pool["OCI A1.Flex Pool (ARM64 Always-Free) (worker_pool)"]
        oci_a4_pool["OCI A4.Flex Pool (ARM64 Burst) (worker_pool)"]
        oci_adb["Oracle ADB (hexaqueue_tp) (database)"]
        oci_cas["OCI Object Storage CAS (storage_cas)"]
        oci_controller["Controller (hq-primary-vnic) (controller)"]
        oci_e5_pool["OCI E5.Flex Pool (AMD64 Burst) (worker_pool)"]
        oci_us_phoenix_1_images["OCI Custom Images (image_store)"]
    end
    oci_us_phoenix_1_images -->|"pinned image"| oci_a1_pool
    oci_us_phoenix_1_images -->|"pinned image"| oci_a4_pool
    oci_us_phoenix_1_images -->|"pinned image"| oci_e5_pool
    gcp_us_west4_images -->|"pinned image"| gcp_spillover
    oci_controller -->|"private_vcn"| oci_adb
    oci_controller -->|"private_vcn"| oci_cas
    oci_controller -->|"manage images"| oci_us_phoenix_1_images
    oci_controller -->|"manage images"| gcp_us_west4_images
    oci_controller -->|"private_vcn"| oci_a1_pool
    oci_controller -->|"private_vcn"| oci_a4_pool
    oci_controller -->|"private_vcn"| oci_e5_pool
    oci_controller -->|"tailscale (UDP 41641)"| gcp_spillover
    oci_a1_pool -->|"private_vcn"| oci_cas
    oci_a4_pool -->|"private_vcn"| oci_cas
    oci_e5_pool -->|"private_vcn"| oci_cas
    gcp_spillover -->|"HTTPS PAR (presigned URL)"| oci_cas
```

---

## 2. OCI-Native Stack

A single-cloud Oracle Cloud deployment using Always-Free `A1.Flex` and burst `E5.Flex` pools inside the same `us-phoenix-1` VCN (`examples/topologies/oci-native.yaml`):

```bash
uv run hq topology plan examples/topologies/oci-native.yaml --diagram oci-native.mmd
```

**Rendered topology** (6 nodes, 9 inferred edges):

```mermaid
flowchart LR
    classDef added fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d;
    classDef modified fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#78350f;
    classDef removed fill:#fee2e2,stroke:#dc2626,stroke-width:2px,stroke-dasharray: 5 5,color:#7f1d1d;
    subgraph sg_OCI["OCI us-phoenix-1"]
        oci_a1_pool["OCI A1.Flex Pool (Always-Free) (worker_pool)"]
        oci_adb["Oracle ADB (database)"]
        oci_cas["OCI Object Storage CAS (storage_cas)"]
        oci_controller["Controller (controller)"]
        oci_e5_pool["OCI E5.Flex Pool (Burst) (worker_pool)"]
        oci_us_phoenix_1_images["OCI Custom Images (image_store)"]
    end
    oci_us_phoenix_1_images -->|"pinned image"| oci_a1_pool
    oci_us_phoenix_1_images -->|"pinned image"| oci_e5_pool
    oci_controller -->|"private_vcn"| oci_adb
    oci_controller -->|"private_vcn"| oci_cas
    oci_controller -->|"manage images"| oci_us_phoenix_1_images
    oci_controller -->|"private_vcn"| oci_a1_pool
    oci_controller -->|"private_vcn"| oci_e5_pool
    oci_a1_pool -->|"private_vcn"| oci_cas
    oci_e5_pool -->|"private_vcn"| oci_cas
```

---

## 3. GCP-Native Stack

A single-cloud Google Cloud example pairing a GCE controller, Cloud SQL Postgres, GCS CAS bucket, and a Spot Managed Instance Group in `us-west4` (`examples/topologies/gcp-native.yaml`):

```bash
uv run hq topology plan examples/topologies/gcp-native.yaml --diagram gcp-native.mmd
```

**Rendered topology** (5 nodes, 6 inferred edges):

```mermaid
flowchart LR
    classDef added fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d;
    classDef modified fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#78350f;
    classDef removed fill:#fee2e2,stroke:#dc2626,stroke-width:2px,stroke-dasharray: 5 5,color:#7f1d1d;
    subgraph sg_GCP["GCP us-west4"]
        gcp_cas["GCS Bucket CAS (storage_cas)"]
        gcp_controller["Controller (GCE) (controller)"]
        gcp_db["Cloud SQL (Postgres) (database)"]
        gcp_spot_pool["GCP Spot Worker MIG (worker_pool)"]
        gcp_us_west4_images["GCP Custom Images (image_store)"]
    end
    gcp_us_west4_images -->|"pinned image"| gcp_spot_pool
    gcp_controller -->|"private_vcn"| gcp_db
    gcp_controller -->|"private_vcn"| gcp_cas
    gcp_controller -->|"manage images"| gcp_us_west4_images
    gcp_controller -->|"private_vcn"| gcp_spot_pool
    gcp_spot_pool -->|"private_vcn"| gcp_cas
```

---

## 4. Comparing Against `origin/main`

Use `--base-ref` to preview structural diffs (added, modified, removed, and implied transitions) before opening a PR:

```bash
uv run hq topology plan deploy/topologies/oci-gcp.yaml --base-ref main --diagram diff.mmd
```
