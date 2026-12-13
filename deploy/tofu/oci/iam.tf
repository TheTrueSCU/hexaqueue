locals {
  # Scope IAM policies to the dedicated compartment when provided; fall back to tenancy only
  # during root-tenancy bootstrap so existing deployments remain backwards compatible.
  policy_scope = var.compartment_ocid != "" ? "compartment id ${var.compartment_ocid}" : "tenancy"

  # Narrow hq-controller-dg to the single controller instance OCID whenever available so
  # ephemeral burst workers never inherit controller IAM privileges.
  controller_matching_rule = (
    var.controller_instance_ocid != ""
    ? "instance.id = '${var.controller_instance_ocid}'"
    : "All {instance.compartment.id = '${local.target_compartment}', tag.${var.worker_pool_tag_namespace}.role.value = 'controller'}"
  )

  # Separate least-privilege dynamic group for ephemeral burst workers.
  worker_matching_rule = (
    var.controller_instance_ocid != ""
    ? "All {instance.compartment.id = '${local.target_compartment}', instance.id != '${var.controller_instance_ocid}'}"
    : "All {instance.compartment.id = '${local.target_compartment}', tag.${var.worker_pool_tag_namespace}.role.value = 'worker'}"
  )
}

# Dynamic group strictly scoped to the always-on controller node
resource "oci_identity_dynamic_group" "controller_dg" {
  compartment_id = var.tenancy_ocid
  name           = "hq-controller-dg"
  description    = "Hexaqueue Controller instance dynamic group (least-privilege narrowed)"
  matching_rule  = local.controller_matching_rule
}

# Dedicated least-privilege dynamic group for ephemeral burst workers
resource "oci_identity_dynamic_group" "worker_dg" {
  compartment_id = var.tenancy_ocid
  name           = "hq-worker-dg"
  description    = "Hexaqueue ephemeral burst worker dynamic group (log shipping only; collateral uses PARs)"
  matching_rule  = local.worker_matching_rule
}

# Policy allowing the controller instance principal to manage instance pools and issue PARs on the bucket
resource "oci_identity_policy" "controller_policy" {
  compartment_id = var.tenancy_ocid
  name           = "hq-controller-policy"
  description    = "Policy granting Hexaqueue Controller access to manage worker pools and collateral storage"
  statements = [
    "Allow dynamic-group hq-controller-dg to manage instance-pools in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to manage instance-configurations in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to manage instance-family in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to use virtual-network-family in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to use subnets in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to use vnics in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to manage object-family in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to manage bastion-family in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to manage compute-capacity-reports in ${local.policy_scope}",
    "Allow dynamic-group hq-controller-dg to use tag-namespaces in ${local.policy_scope}"
  ]
}

# Least-privilege policy for ephemeral workers: log shipping only (no compute/object/bastion control)
resource "oci_identity_policy" "worker_policy" {
  compartment_id = var.tenancy_ocid
  name           = "hq-worker-policy"
  description    = "Least-privilege policy granting ephemeral Hexaqueue workers log-content ingestion only"
  statements = [
    "Allow dynamic-group hq-worker-dg to use log-content in ${local.policy_scope}"
  ]
}

# Policy granting the regional Object Storage service principal permission to evaluate lifecycle deletion rules
resource "oci_identity_policy" "objectstorage_lifecycle_policy" {
  compartment_id = var.tenancy_ocid
  name           = "hq-objectstorage-lifecycle-policy"
  description    = "Policy allowing OCI Object Storage service principal to execute automated lifecycle expiration"
  statements = [
    "Allow service objectstorage-${var.region} to manage object-family in ${local.policy_scope}"
  ]
}
