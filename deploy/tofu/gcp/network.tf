resource "google_compute_network" "hq_worker_vpc" {
  name                    = "hq-gcp-worker-vpc"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "hq_worker_subnet" {
  name                     = "hq-gcp-worker-subnet"
  ip_cidr_range            = var.subnet_cidr
  region                   = var.region
  network                  = google_compute_network.hq_worker_vpc.id
  private_ip_google_access = true
}

# Direct Tailscale WireGuard peer-to-peer connectivity (UDP 41641).
# No public inbound SSH or HTTP API ports are opened.
resource "google_compute_firewall" "allow_tailscale_udp" {
  name    = "hq-allow-tailscale-udp"
  network = google_compute_network.hq_worker_vpc.name

  allow {
    protocol = "udp"
    ports    = ["41641"]
  }

  source_ranges = ["0.0.0.0/0"]
  target_tags   = ["hq-worker"]
}
