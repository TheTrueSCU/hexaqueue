locals {
  target_compartment = var.compartment_ocid != "" ? var.compartment_ocid : var.tenancy_ocid
}

# Query existing Internet Gateway in the VCN for public worker outbound routing
data "oci_core_internet_gateways" "vcn_igw" {
  compartment_id = local.target_compartment
  vcn_id         = var.vcn_ocid
  state          = "AVAILABLE"
}

# Route table for public worker subnet routing 0.0.0.0/0 to Internet Gateway
resource "oci_core_route_table" "hq_worker_route_table" {
  compartment_id = local.target_compartment
  vcn_id         = var.vcn_ocid
  display_name   = "hq-worker-public-route-table"

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = data.oci_core_internet_gateways.vcn_igw.gateways[0].id
    description       = "Default outbound internet egress via VCN Internet Gateway"
  }
}

# Explicit empty Security List so VCN default security list rules are never inherited;
# all worker ingress/egress is governed exclusively by worker_nsg.
resource "oci_core_security_list" "hq_worker_empty_sl" {
  compartment_id = local.target_compartment
  vcn_id         = var.vcn_ocid
  display_name   = "hq-worker-empty-sl"
}

# Public Worker Subnet (ephemeral public IPs enabled, locked down by empty SL + worker_nsg)
resource "oci_core_subnet" "hq_worker_subnet" {
  compartment_id             = local.target_compartment
  vcn_id                     = var.vcn_ocid
  cidr_block                 = var.worker_subnet_cidr
  display_name               = "hq-worker-public-subnet"
  dns_label                  = "hqworkerpub"
  prohibit_public_ip_on_vnic = false
  route_table_id             = oci_core_route_table.hq_worker_route_table.id
  security_list_ids          = [oci_core_security_list.hq_worker_empty_sl.id]
}

# Network Security Group for the Controller Node
resource "oci_core_network_security_group" "controller_nsg" {
  compartment_id = local.target_compartment
  vcn_id         = var.vcn_ocid
  display_name   = "hq-controller-nsg"
}

# Ingress rule: allow worker NSG to connect to Controller internal worker port (8001)
resource "oci_core_network_security_group_security_rule" "controller_ingress_worker" {
  network_security_group_id = oci_core_network_security_group.controller_nsg.id
  direction                 = "INGRESS"
  protocol                  = "6" # TCP
  source                    = oci_core_network_security_group.worker_nsg.id
  source_type               = "NETWORK_SECURITY_GROUP"
  description               = "Allow worker pool instances to reach controller worker API on port 8001"

  tcp_options {
    destination_port_range {
      min = var.controller_port
      max = var.controller_port
    }
  }
}

# Ingress rule: allow direct Tailscale WireGuard UDP (41641) to avoid DERP relay latency.
# TCP 8080/443 remain closed publicly; dashboard traffic is served solely over tailscale serve -> 127.0.0.1:8080.
# trivy:ignore:AVD-OCI-0001
resource "oci_core_network_security_group_security_rule" "controller_ingress_tailscale_wireguard" {
  count                     = var.enable_tailscale_direct_udp ? 1 : 0
  network_security_group_id = oci_core_network_security_group.controller_nsg.id
  direction                 = "INGRESS"
  protocol                  = "17" # UDP
  source                    = "0.0.0.0/0"
  source_type               = "CIDR_BLOCK"
  description               = "Allow direct encrypted Tailscale WireGuard peer connections on UDP 41641"

  udp_options {
    destination_port_range {
      min = var.tailscale_wireguard_port
      max = var.tailscale_wireguard_port
    }
  }
}

# Network Security Group for Worker Pool Nodes
resource "oci_core_network_security_group" "worker_nsg" {
  compartment_id = local.target_compartment
  vcn_id         = var.vcn_ocid
  display_name   = "hq-worker-nsg"
}

# Egress rule: allow workers to reach controller internal port (8001)
resource "oci_core_network_security_group_security_rule" "worker_egress_controller" {
  network_security_group_id = oci_core_network_security_group.worker_nsg.id
  direction                 = "EGRESS"
  protocol                  = "6" # TCP
  destination               = oci_core_network_security_group.controller_nsg.id
  destination_type          = "NETWORK_SECURITY_GROUP"
  description               = "Allow worker instances to contact controller worker API"

  tcp_options {
    destination_port_range {
      min = var.controller_port
      max = var.controller_port
    }
  }
}

# Ingress rule: allow controller host private SSH jump into burst workers for diagnostics
resource "oci_core_network_security_group_security_rule" "worker_ingress_ssh_from_controller" {
  network_security_group_id = oci_core_network_security_group.worker_nsg.id
  direction                 = "INGRESS"
  protocol                  = "6" # TCP
  source                    = oci_core_network_security_group.controller_nsg.id
  source_type               = "NETWORK_SECURITY_GROUP"
  description               = "Allow private SSH diagnostics from controller host to burst workers"

  tcp_options {
    destination_port_range {
      min = 22
      max = 22
    }
  }
}

# Egress rule: allow workers outbound HTTPS (443) to Service Gateway and Internet Gateway
resource "oci_core_network_security_group_security_rule" "worker_egress_https" {
  network_security_group_id = oci_core_network_security_group.worker_nsg.id
  direction                 = "EGRESS"
  protocol                  = "6" # TCP
  destination               = "0.0.0.0/0"
  destination_type          = "CIDR_BLOCK"
  description               = "Allow worker outbound HTTPS for package downloads and Object Storage"

  tcp_options {
    destination_port_range {
      min = 443
      max = 443
    }
  }
}

# Egress rule: allow workers outbound DNS (UDP 53)
resource "oci_core_network_security_group_security_rule" "worker_egress_dns" {
  network_security_group_id = oci_core_network_security_group.worker_nsg.id
  direction                 = "EGRESS"
  protocol                  = "17" # UDP
  destination               = "0.0.0.0/0"
  destination_type          = "CIDR_BLOCK"
  description               = "Allow worker DNS resolution"

  udp_options {
    destination_port_range {
      min = 53
      max = 53
    }
  }
}
