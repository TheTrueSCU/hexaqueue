variable "project_id" {
  description = "GCP project ID for the Hexaqueue compute spillover pool"
  type        = string
}

variable "region" {
  description = "GCP region for VPC/subnet and spillover workers (closest to OCI us-phoenix-1)"
  type        = string
  default     = "us-west4"
}

variable "zone" {
  description = "GCP zone for the PoC zonal Managed Instance Group"
  type        = string
  default     = "us-west4-a"
}

variable "subnet_cidr" {
  description = "CIDR block for the dedicated GCP worker subnet"
  type        = string
  default     = "10.20.0.0/24"
}

variable "machine_type" {
  description = "Compute Engine machine type for spillover workers"
  type        = string
  default     = "e2-standard-4"
}

variable "worker_image" {
  description = "Pinned Compute Engine boot image URI or family for spillover workers (e.g. projects/hexaqueue-gcp-poc/global/images/<id>)"
  type        = string
  default     = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
}

variable "spot" {
  description = "Use Spot (preemptible) VMs for cost-efficient burst capacity"
  type        = bool
  default     = true
}

variable "worker_ocpus" {
  description = "Advertised vCPU count reported by the Hexaqueue worker agent"
  type        = number
  default     = 4
}

variable "worker_memory_gbs" {
  description = "Advertised memory (GB) reported by the Hexaqueue worker agent"
  type        = number
  default     = 16
}

variable "controller_ip" {
  description = "Tailscale IP or DNS name of the OCI Hexaqueue controller"
  type        = string
}

variable "controller_port" {
  description = "Port of the Hexaqueue internal worker API (allowed by Tailscale ACL tag:hq-worker)"
  type        = number
  default     = 8001
}

variable "tailscale_auth_key" {
  description = "Ephemeral single-use Tailscale auth key tagged with tag:hq-worker"
  type        = string
  sensitive   = true
  default     = ""
}

variable "collateral_bucket_name" {
  description = "External OCI Object Storage bucket name accessed via presigned URLs"
  type        = string
  default     = ""
}

variable "initial_target_size" {
  description = "Initial MIG target size (0 = scale-to-zero default)"
  type        = number
  default     = 0
}
