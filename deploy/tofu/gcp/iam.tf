# Dedicated least-privilege service account for GCP spillover workers.
# Workers reach the OCI controller over Tailscale and fetch CAS blobs via
# short-lived presigned HTTPS URLs (zero static OCI keys on GCP VMs).
resource "google_service_account" "worker" {
  account_id   = "hq-gcp-worker"
  display_name = "Hexaqueue GCP Spillover Worker"
}

resource "google_project_iam_member" "worker_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "worker_metric_writer" {
  project = var.project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.worker.email}"
}
