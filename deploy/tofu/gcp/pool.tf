resource "google_compute_instance_template" "worker_template" {
  name_prefix  = "hq-gcp-worker-"
  machine_type = var.machine_type
  region       = var.region
  tags         = ["hq-worker"]

  disk {
    source_image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
    auto_delete  = true
    boot         = true
    disk_size_gb = 40
    disk_type    = "pd-balanced"
  }

  network_interface {
    subnetwork = google_compute_subnetwork.hq_worker_subnet.id
    # Ephemeral public IP enables outbound Tailscale/GitHub/PyPI without Cloud NAT cost.
    # All inbound SSH/HTTP traffic remains blocked by VPC firewall rules (only UDP 41641).
    access_config {}
  }

  scheduling {
    preemptible                 = var.spot
    automatic_restart           = var.spot ? false : true
    provisioning_model          = var.spot ? "SPOT" : "STANDARD"
    instance_termination_action = var.spot ? "DELETE" : null
  }

  service_account {
    email  = google_service_account.worker.email
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
  }

  metadata = {
    block-project-ssh-keys = "true"
  }

  metadata_startup_script = templatefile("${path.module}/../templates/worker_bootstrap.sh", {
    cloud_provider      = "gcp"
    controller_ip       = var.controller_ip
    controller_port     = var.controller_port
    worker_ocpus        = var.worker_ocpus
    worker_memory_mb    = var.worker_memory_gbs * 1024
    tailscale_auth_key  = var.tailscale_auth_key
    oci_logging_enabled = false
  })

  lifecycle {
    create_before_destroy = true
  }
}

resource "google_compute_instance_group_manager" "worker_pool" {
  name               = "hq-gcp-worker-pool"
  base_instance_name = "hq-gcp-worker"
  zone               = var.zone
  target_size        = var.initial_target_size

  version {
    instance_template = google_compute_instance_template.worker_template.id
  }

  update_policy {
    type                           = "PROACTIVE"
    minimal_action                 = "REPLACE"
    max_surge_fixed                = 1
    max_unavailable_fixed          = 0
    replacement_method             = "SUBSTITUTE"
    most_disruptive_allowed_action = "REPLACE"
  }
}
