variable "tenancy_ocid" {
  description = "OCID of the OCI tenancy"
  type        = string
  default     = "ocid1.tenancy.oc1..aaaaaaaauojnvllfdpm7epqa3akbmflol7vz3yn5vgfibvaf76ak36tw3tua"
}

variable "region" {
  description = "OCI region identifier"
  type        = string
  default     = "us-phoenix-1"
}

variable "compartment_ocid" {
  description = "OCID of the compartment (defaults to tenancy root compartment if empty)"
  type        = string
  default     = ""
}

variable "controller_instance_ocid" {
  description = "OCID of the always-on controller instance used to strictly scope hq-controller-dg and exclude it from hq-worker-dg"
  type        = string
  default     = ""
}

variable "worker_pool_tag_namespace" {
  description = "Defined tag namespace used for role-based dynamic group matching when controller_instance_ocid is unset"
  type        = string
  default     = "hexaqueue"
}

variable "enable_oci_logging" {
  description = "Enable perpetual free-tier OCI Logging (VCN Flow Logs on worker subnet and custom worker journal log)"
  type        = bool
  default     = false
}

variable "enable_oci_monitoring" {
  description = "Enable perpetual free-tier OCI Monitoring alarms, ONS topic, and monthly budget guardrails"
  type        = bool
  default     = false
}

variable "alarm_notification_email" {
  description = "Optional email endpoint subscribed to the OCI ONS alert topic when enable_oci_monitoring is true"
  type        = string
  default     = ""
}

variable "monthly_budget_usd" {
  description = "Monthly OCI budget cap in USD (aligned with the $1.00/day Pay-As-You-Go cap)"
  type        = number
  default     = 30
}

variable "log_retention_days" {
  description = "Retention period in days for OCI Logging log objects (30-180 days)"
  type        = number
  default     = 30
}

variable "object_storage_namespace" {
  description = "Namespace for OCI Object Storage"
  type        = string
  default     = "ax8nkvebgihr"
}

variable "vcn_ocid" {
  description = "OCID of the existing VCN"
  type        = string
  default     = "ocid1.vcn.oc1.phx.amaaaaaafqa2klyanleslac7fnq5gwmugoljxx4snd477c344bbgyxcmi3oa"
}

variable "controller_private_ip" {
  description = "Private IP address of the primary controller node"
  type        = string
  default     = "10.0.1.101"
}

variable "controller_port" {
  description = "Internal controller worker-pool API port"
  type        = number
  default     = 8001
}

variable "enable_tailscale_direct_udp" {
  description = "Allow direct Tailscale WireGuard UDP ingress on controller_nsg to avoid DERP relay latency"
  type        = bool
  default     = true
}

variable "tailscale_wireguard_port" {
  description = "UDP port used by tailscaled for direct encrypted WireGuard peer connections"
  type        = number
  default     = 41641
}

variable "worker_subnet_cidr" {
  description = "CIDR block for the public worker subnet"
  type        = string
  default     = "10.0.3.0/24"
}

variable "worker_shape" {
  description = "Compute shape for burst worker instances (e.g. VM.Standard.A1.Flex or VM.Standard.A4.Flex)"
  type        = string
  default     = "VM.Standard.A1.Flex"
}

variable "worker_ocpus" {
  description = "OCPU count for burst Flex worker instances"
  type        = number
  default     = 2
}

variable "worker_memory_gbs" {
  description = "Memory in GB for burst Flex worker instances"
  type        = number
  default     = 12
}

variable "pool_size" {
  description = "Initial instance pool size (0 for scale-to-zero)"
  type        = number
  default     = 0
}

variable "worker_image_ocid" {
  description = "Promoted Hexaqueue worker golden image OCID (Ubuntu 24.04 aarch64, Trivy c=0 h=0)"
  type        = string
  default     = "ocid1.image.oc1.phx.aaaaaaaag7jg5wnmsn76tjtc5py6wua5h5y25i6nbpisgwtvitnwtnwzya5a"
}

variable "availability_domains" {
  description = "Availability domains for multi-AD burst worker placement"
  type        = list(string)
  default     = ["uPhp:PHX-AD-1", "uPhp:PHX-AD-2", "uPhp:PHX-AD-3"]
}

variable "ssh_public_key" {
  description = "SSH public key for worker debugging access if needed"
  type        = string
  default     = ""
}

variable "worker_a4_shape" {
  description = "Compute shape for Ampere A4 burst worker instances"
  type        = string
  default     = "VM.Standard.A4.Flex"
}

variable "worker_a4_ocpus" {
  description = "OCPU count for Ampere A4 burst worker instances"
  type        = number
  default     = 2
}

variable "worker_a4_memory_gbs" {
  description = "Memory in GB for Ampere A4 burst worker instances"
  type        = number
  default     = 12
}

variable "worker_a4_availability_domains" {
  description = "Availability domains for Ampere A4 burst worker placement"
  type        = list(string)
  default     = ["uPhp:PHX-AD-3"]
}

variable "worker_a4_image_ocid" {
  description = "Optional canary image OCID override for A4.Flex pool (falls back to worker_image_ocid when empty)"
  type        = string
  default     = ""
}

variable "worker_e5_shape" {
  description = "Compute shape for AMD E5.Flex burst worker instances"
  type        = string
  default     = "VM.Standard.E5.Flex"
}

variable "worker_e5_ocpus" {
  description = "OCPU count for AMD E5.Flex burst worker instances"
  type        = number
  default     = 4
}

variable "worker_e5_memory_gbs" {
  description = "Memory in GB for AMD E5.Flex burst worker instances"
  type        = number
  default     = 16
}

variable "worker_image_x86_ocid" {
  description = "Promoted Hexaqueue worker golden image OCID (Ubuntu 24.04 x86_64, Trivy c=0 h=0) for E5.Flex burst workers"
  type        = string
  default     = "ocid1.image.oc1.phx.aaaaaaaa7sc2lu7n2ap2e2b3jrst445ud7vacawy5pmwt6khmeqr77tcikhq"
}

variable "worker_e5_availability_domains" {
  description = "Availability domains for AMD E5.Flex burst worker placement"
  type        = list(string)
  default     = ["uPhp:PHX-AD-1", "uPhp:PHX-AD-2", "uPhp:PHX-AD-3"]
}
