# Hexaqueue Controller Tailscale Hardening Checklist

Run these steps on the primary controller host to enforce least-privilege Tailscale access without exposing TCP `8080` or `443` publicly.

## 1. Bind `tailscale serve` strictly to loopback

```bash
# Disable any accidental public Funnel exposure
sudo tailscale funnel reset

# Serve HTTPS strictly within the tailnet, proxying to loopback dashboard
sudo tailscale serve --bg --https=443 http://127.0.0.1:8080

# Verify Funnel is off and target is 127.0.0.1:8080
sudo tailscale serve status
```

Ensure `hexaqueue-dashboard.service` binds to `--host 127.0.0.1 --port 8080` (never `0.0.0.0`).

## 2. Enforce ACL tags and device key expiry

1. Apply [`policy.hujson`](./policy.hujson) in the Tailscale Admin Console (**Access Controls**).
2. Tag the controller with `tag:hq-controller` (and future cross-cloud workers with `tag:hq-worker` using **ephemeral, single-use, tag-scoped auth keys** stored in a secret manager).
3. Keep **key expiry** enabled for user devices and rotate tagged auth keys periodically.

## 3. Direct WireGuard UDP (`41641`)

`deploy/tofu/oci/network.tf` opens **UDP `41641`** on `hq-controller-nsg` (`enable_tailscale_direct_udp = true`) so peers negotiate direct encrypted WireGuard tunnels instead of relaying through DERP. Verify with:

```bash
tailscale status
```

Peers should show `direct <ip>:<port>` rather than `relay "..."`.
