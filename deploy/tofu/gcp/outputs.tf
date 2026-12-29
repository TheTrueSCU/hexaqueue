output "collateral_bucket_name" {
  description = "External OCI Object Storage bucket name accessed via presigned URLs"
  value       = var.collateral_bucket_name
}

output "worker_network_id" {
  description = "ID of the dedicated GCP worker VPC network"
  value       = google_compute_network.hq_worker_vpc.id
}

output "worker_private_subnet_id" {
  description = "ID of the dedicated GCP worker subnet"
  value       = google_compute_subnetwork.hq_worker_subnet.id
}

output "worker_instance_pool_id" {
  description = "Self-link of the scale-to-zero GCP Managed Instance Group"
  value       = google_compute_instance_group_manager.worker_pool.self_link
}

output "worker_service_account_email" {
  description = "Email of the least-privilege GCP spillover worker service account"
  value       = google_service_account.worker.email
}
