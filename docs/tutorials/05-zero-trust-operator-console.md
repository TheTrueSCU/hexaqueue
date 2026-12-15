# Tutorial 5: Zero-Trust Operator Console

Access the Hexaqueue Dashboard and CLI securely over Tailscale Serve without exposing public ports, link your GitHub identity via RFC 8628 Device Flow, step down roles with `Role(IntFlag)` RBAC, and install the mobile-ready PWA with its branded offline fallback screen.

---

## 1. Lock Down the Controller with Tailscale Serve & ACLs

On the controller host, bind the Dashboard strictly to loopback (`127.0.0.1:8080`) and the API to `127.0.0.1:8000`, then expose them **tailnet-only** via `tailscale serve` (never `tailscale funnel`):

```bash
sudo tailscale funnel reset
sudo tailscale serve --bg --https=443 http://127.0.0.1:8080
sudo tailscale serve --bg --https=443 --set-path=/v1 http://127.0.0.1:8000/v1
sudo tailscale serve --bg --https=443 --set-path=/health http://127.0.0.1:8000/health
sudo tailscale serve status
```

Apply [`deploy/tailscale/policy.hujson`](https://github.com/TheTrueSCU/hexaqueue/blob/main/deploy/tailscale/policy.hujson) in the Tailscale Admin Console (**Access Controls**) and tag the controller node with `tag:hq-controller`:
- Operators (`autogroup:admin`) reach `tag:hq-controller:443` only.
- Ephemeral workers (`tag:hq-worker`) reach `tag:hq-controller:8001` only (no SSH, DB, or lateral worker access).
- Open UDP `41641` in `deploy/tofu/oci/network.tf` (`enable_tailscale_direct_udp = true`) so peers negotiate direct WireGuard tunnels instead of DERP relays.

---

## 2. Authenticate CLI Contexts (`hq context` & `hq auth`)

Save your remote controller context in `~/.config/hexaqueue/contexts.toml` (`0600`) and sign in:

```bash
uv run hq context add oci-prod --url https://hexaqueue-controller.tail2efbbe.ts.net --activate
uv run hq auth login
```

Inspect your effective roles and 54 dot-notation permissions, or preview/invoke a stepped-down role:

```bash
uv run hq auth whoami --permissions
uv run hq auth whoami --role viewer --json
uv run hq --role viewer run list
```

If you use a scoped bot token (`hxq_<prefix>.<secret>`), `LocalClientAdapter` forwards it via `X-Hexaqueue-Token` rather than `X-Hexaqueue-Admin-Token`, enforcing queue/template/concurrency bounds server-side.

---

## 3. Link GitHub Identity & Manage Sessions in the Dashboard

1. Open `https://hexaqueue-controller.tail2efbbe.ts.net/dashboard/ui` and sign in.
2. Open the **Profile** modal from the header:
   - Click **Link GitHub** to start RFC 8628 Device Flow (`POST /auth/me/github/device-start` → `device-poll`). Hexaqueue stores your verified external identity in `hxq_principal_external_identities` without persisting OAuth tokens.
   - View **Effective Permissions**, rotate your password, or **Suspend / Resume / Revoke** active CLI/workstation sessions.

---

## 4. Role Step-Down & Permission-Gated Tabs

Use the header **"Viewing as"** selector to step down your active role (`guest`, `viewer`, `user`, `team_lead`, `finops`, `auditor`, `operator`, `admin`):
- Tabs (`Jobs`, `Runs & DAG`, `History Explorer`, `Collateral & Quarantine`, `Active Nodes & Topology`, `Fair-Share & Quotas`) dynamically gate by compiled `AuthzContext` permissions.
- Native CSP details (`csp.inspect_native`) are redacted unless held by `auditor`, `operator`, or `admin` with **"Show CSP Details"** enabled.

---

## 5. Install the Mobile PWA & Offline Fallback

Open the console on desktop or mobile (`390x844`) and install the PWA (`manifest.webmanifest` + `sw.js`). When the controller is unreachable or Tailscale is disconnected, the service worker serves `/dashboard/offline.html` (**Hexaqueue Console Unreachable** with **Retry Connection** and 15s auto-retry) while keeping all auth-gated routes, API calls, and SSE streams uncached.
