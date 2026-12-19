# Tutorial 6: Scale-to-Zero OCI Burst Workers on a `$1/Day` Budget

Deploy and operate scale-to-zero Oracle Cloud Infrastructure (OCI) burst worker pools (`A1` → `A4` → `E5`) with least-privilege IAM dynamic groups, free-tier OCI Logging & Monitoring (`hq cluster logs`), a `$30/month` (`$1/day`) Pay-As-You-Go budget guardrail, and automated Collateral GC.

---

## 1. Provision Compartment-Scoped IAM & Observability

In [`deploy/tofu/oci/`](https://github.com/TheTrueSCU/hexaqueue/tree/main/deploy/tofu/oci), Hexaqueue isolates controller and worker permissions into dedicated dynamic groups:
- **`hq-controller-dg`**: Matched to `controller_instance_ocid`; granted `manage instance-pools` / `use instance-configurations` inside the target compartment, plus read-only access to `hq-infra-logs` for `hq cluster logs`.
- **`hq-worker-dg`**: Matched to worker instances in `hq_worker_subnet` / defined tags; restricted to reading CAS collateral and shipping filtered `/var/log/hexaqueue-worker.log` (`INFO`/`WARNING`+) entries to OCI Logging.

Enable opt-in free-tier observability and the `$30/month` budget cap (`oci_budget_budget.hq_monthly_cap`, alerting at `80%` via `oci_budget_alert_rule.hq_80_pct`) in `terraform.tfvars`:

```hcl
controller_instance_ocid    = "ocid1.instance.oc1...."
enable_oci_logging          = true   # 10 GB/mo Always-Free allowance (subnet flow logs + worker journal)
enable_oci_monitoring       = true   # 500M ingest / 1B retrieval datapoints + ONS budget/bucket alarms
monthly_budget_usd          = 30
alarm_notification_email    = "ops@example.com"
enable_tailscale_direct_udp = true   # Opens UDP 41641 for direct WireGuard tunnels
```

Apply the stack:

```bash
tofu -chdir=deploy/tofu/oci apply
```

---

## 2. Configure the `A1 → A4 → E5` Waterfall & `$1/Day` Budget Strategy

On the controller, set the autoscaler budget strategy to `FIXED_DAILY_CAP` at `$1.00/day` (`HEXAQUEUE_DAILY_CAP_USD=1.0`), or adjust it live without restarting the daemon:

```bash
uv run hq cluster budget set --strategy FIXED_DAILY_CAP --daily-cap 1.0 --admin
uv run hq cluster budget show
```

The waterfall placement engine fills Always-Free `VM.Standard.A1.Flex` capacity first before spilling over to Pay-As-You-Go `A4` (`VM.Standard.A4.Flex`) or `E5` (`VM.Standard.E5.Flex`) pools, and scales idle burst workers back to `0` once queues drain. If daily spend reaches `HEXAQUEUE_DAILY_CAP_USD`, the autoscaler emits `THROTTLED_BUDGET` and halts further paid scale-ups until the next UTC day.

---

## 3. Inspect Post-Termination Worker & Subnet Logs (`hq cluster logs`)

Because ephemeral burst workers terminate when idle, the controller proxies read-only `GET /v1/cluster/infra-logs` queries to OCI Logging (`hq-infra-logs`) so operators never need direct cloud read IAM:

```bash
# Query recent worker journald entries
uv run hq cluster logs --source worker_journal --since 1h --limit 100

# Filter VCN subnet flow logs by worker IP or substring
uv run hq cluster logs --source flow_log --ip 10.0.2.15 --since 30m

# Narrow to a specific worker node and output JSON
uv run hq cluster logs --node burst-a4-1 --text "OOM" --format json
```

In the Dashboard, open the **Infra Logs** viewer to filter `worker_journal` and `flow_log` entries interactively.

---

## 4. Keep CAS Storage Within the 20 GiB Free Tier (Collateral GC)

`oci_monitoring_alarm.collateral_bucket_size` fires a `WARNING` alert if `HEXAQUEUE_COLLATERAL_BUCKET` (`hexaqueue-collateral`) exceeds `15 GiB` (`75%` of the `20 GiB` Always-Free allowance). Tune the built-in Collateral GC TTLs in the controller environment:

```bash
HEXAQUEUE_COLLATERAL_GC_ENABLED=true
HEXAQUEUE_COLLATERAL_GC_INTERVAL_SECONDS=300
HEXAQUEUE_COLLATERAL_GC_MAX_AGE_SECONDS=86400        # Prune unreferenced bundles older than 24h
HEXAQUEUE_COLLATERAL_GC_HIGH_WATERMARK_BYTES=10737418240  # Optional 10 GiB cap
```

Inspect active bundles and trigger manual sweeps from the **Collateral & Quarantine** tab in the Dashboard or via `uv run hq collateral list`.
