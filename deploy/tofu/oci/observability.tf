# Perpetual free-tier OCI Logging (10 GB/month shared allowance) and OCI Monitoring
# (500M ingest / 1B retrieval datapoints). Explicitly avoids OCI APM (1,000 spans/hr limit).

# --- OCI Logging (opt-in via enable_oci_logging) ---

resource "oci_logging_log_group" "hexaqueue" {
  count          = var.enable_oci_logging ? 1 : 0
  compartment_id = local.target_compartment
  display_name   = "hq-infra-logs"
  description    = "Hexaqueue infrastructure logs (worker subnet flow logs and worker systemd journal)"
}

resource "oci_logging_log" "worker_subnet_flow" {
  count              = var.enable_oci_logging ? 1 : 0
  display_name       = "hq-worker-subnet-flow-logs"
  log_group_id       = oci_logging_log_group.hexaqueue[0].id
  log_type           = "SERVICE"
  is_enabled         = true
  retention_duration = var.log_retention_days

  configuration {
    compartment_id = local.target_compartment
    source {
      category    = "all"
      resource    = oci_core_subnet.hq_worker_subnet.id
      service     = "flowlogs"
      source_type = "OCISERVICE"
    }
  }
}

resource "oci_logging_log" "worker_journal" {
  count              = var.enable_oci_logging ? 1 : 0
  display_name       = "hq-worker-systemd-journal"
  log_group_id       = oci_logging_log_group.hexaqueue[0].id
  log_type           = "CUSTOM"
  is_enabled         = true
  retention_duration = var.log_retention_days
}

resource "oci_logging_unified_agent_configuration" "worker_journal" {
  count          = var.enable_oci_logging ? 1 : 0
  compartment_id = local.target_compartment
  description    = "Ship filtered hexaqueue-worker INFO/WARNING+ logs from ephemeral workers to OCI Logging"
  display_name   = "hq-worker-journal-shipper"
  is_enabled     = true

  group_association {
    group_list = [oci_identity_dynamic_group.worker_dg.id]
  }

  service_configuration {
    configuration_type = "LOGGING"

    destination {
      log_object_id = oci_logging_log.worker_journal[0].id
    }

    sources {
      name        = "hexaqueue-worker-log"
      source_type = "LOG_TAIL"
      paths       = ["/var/log/hexaqueue-worker.log"]

      parser {
        parser_type = "NONE"
      }
    }
  }
}

# --- OCI Notifications & Monitoring Alarms (opt-in via enable_oci_monitoring) ---

resource "oci_ons_notification_topic" "hq_alerts" {
  count          = var.enable_oci_monitoring ? 1 : 0
  compartment_id = local.target_compartment
  name           = "hq-infra-alerts"
  description    = "Hexaqueue infrastructure health, instance pool, and budget guardrail alerts"
}

resource "oci_ons_subscription" "hq_alerts_email" {
  count          = var.enable_oci_monitoring && var.alarm_notification_email != "" ? 1 : 0
  compartment_id = local.target_compartment
  endpoint       = var.alarm_notification_email
  protocol       = "EMAIL"
  topic_id       = oci_ons_notification_topic.hq_alerts[0].id
}

resource "oci_monitoring_alarm" "collateral_bucket_size" {
  count                        = var.enable_oci_monitoring ? 1 : 0
  compartment_id               = local.target_compartment
  display_name                 = "hq-collateral-bucket-size-high"
  is_enabled                   = true
  metric_compartment_id        = local.target_compartment
  namespace                    = "oci_objectstorage"
  query                        = "StoredBytes[1h]{bucketName = \"${oci_objectstorage_bucket.collateral.name}\"}.mean() > 16106127360"
  severity                     = "WARNING"
  pending_duration             = "PT15M"
  message_format               = "ONS_OPTIMIZED"
  body                         = "Hexaqueue collateral bucket exceeded 15 GiB (75% of 20 GiB Always-Free tier). Review Collateral GC retention."
  destinations                 = [oci_ons_notification_topic.hq_alerts[0].id]
  repeat_notification_duration = "PT6H"
}

resource "oci_monitoring_alarm" "worker_pool_launch_errors" {
  count                        = var.enable_oci_monitoring ? 1 : 0
  compartment_id               = local.target_compartment
  display_name                 = "hq-worker-pool-launch-errors"
  is_enabled                   = true
  metric_compartment_id        = local.target_compartment
  namespace                    = "oci_computeagent"
  query                        = "CpuUtilization[5m].count() == 0"
  severity                     = "INFO"
  pending_duration             = "PT10M"
  message_format               = "ONS_OPTIMIZED"
  body                         = "No active compute agent telemetry received for Hexaqueue instances in the last 10 minutes."
  destinations                 = [oci_ons_notification_topic.hq_alerts[0].id]
  repeat_notification_duration = "PT6H"
}

# --- Monthly Budget Guardrail (aligned with $1.00/day Pay-As-You-Go cap) ---

resource "oci_budget_budget" "hq_monthly_cap" {
  count          = var.enable_oci_monitoring ? 1 : 0
  compartment_id = var.tenancy_ocid
  target_type    = "COMPARTMENT"
  targets        = [local.target_compartment]
  display_name   = "hq-monthly-payg-cap"
  description    = "Hexaqueue monthly spend cap aligned with $1.00/day Pay-As-You-Go guardrail"
  amount         = var.monthly_budget_usd
  reset_period   = "MONTHLY"
}

resource "oci_budget_alert_rule" "hq_80_pct" {
  count          = var.enable_oci_monitoring ? 1 : 0
  budget_id      = oci_budget_budget.hq_monthly_cap[0].id
  type           = "ACTUAL"
  threshold      = 80
  threshold_type = "PERCENTAGE"
  display_name   = "hq-budget-80-percent"
  description    = "Alert when Hexaqueue actual monthly spend reaches 80% of cap"
  message        = "Hexaqueue OCI spend reached 80% of the monthly budget cap."
  recipients     = var.alarm_notification_email != "" ? var.alarm_notification_email : null
}
