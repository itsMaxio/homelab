import ipaddress


def belongs_to_zone(domain_name: str, zone: str) -> bool:
    return domain_name == zone or domain_name.endswith(f".{zone}")


def netbox_dns_records(hostvars: dict, infra_zone: str, zones: list[str], ttl: int, tunnels: list[dict], tunnel_terminations: list[dict]) -> list[dict]:
    clean_infra_zone = infra_zone.strip(".").lower()

    records_by_zone: dict[str, list[dict]] = {clean_infra_zone: []}
    for zone in zones:
        records_by_zone.setdefault(zone.strip(".").lower(), [])

    sorted_records_by_zone = sorted(records_by_zone, key=len, reverse=True)

    vpn_type_by_tunnel_id = {}
    for tunnel in tunnels:
        tunnel_id = tunnel["id"]
        vpn_type = tunnel["custom_fields"]["vpn_type"]["value"].strip().lower()
        vpn_type_by_tunnel_id[tunnel_id] = vpn_type

    tunnel_label_by_interface_id: dict[tuple[str, int], str] = {}
    for tunnel_termination in tunnel_terminations:
        if not tunnel_termination["termination"]:
            continue

        tunnel_name = tunnel_termination["tunnel"]["name"].strip().lower()
        vpn_type = vpn_type_by_tunnel_id[tunnel_termination["tunnel"]["id"]]
        dns_label = vpn_type if tunnel_name == vpn_type else f"{tunnel_name}.{vpn_type}"
        interface_key = (tunnel_termination["termination_type"], tunnel_termination["termination_id"])
        tunnel_label_by_interface_id[interface_key] = dns_label

    for host_data in hostvars.values():
        if not host_data.get("custom_fields", {}).get("dns_records_enabled"):
            continue

        device_name = host_data["inventory_hostname"].lower()
        primary_ip = host_data.get("primary_ip4")
        primary_target_fqdn = None

        for interface in host_data["interfaces"]:
            if not interface["enabled"] or not interface["custom_fields"]["dns_record_enabled"]:
                continue

            untagged_vlan = interface["untagged_vlan"]
            interface_type = "virtualization.vminterface" if "virtual_machine" in interface else "dcim.interface"
            tunnel_label = tunnel_label_by_interface_id.get((interface_type, interface["id"]))

            for ip_entry in interface["ip_addresses"]:
                if ip_entry["family"]["value"] != 4:
                    continue

                ip_address = ip_entry["address"].split("/")[0]
                parsed_ip_address = ipaddress.ip_address(ip_address)

                if ip_entry["dns_name"]:
                    record_fqdn = ip_entry["dns_name"].strip(".").lower()
                    if not belongs_to_zone(record_fqdn, clean_infra_zone):
                        raise ValueError(
                            f"DNS name '{record_fqdn}' on '{device_name}' ({ip_address}) does not belong to '{clean_infra_zone}'"
                        )
                elif untagged_vlan:
                    record_fqdn = f"{device_name}.vlan{untagged_vlan['vid']}.{clean_infra_zone}"
                elif tunnel_label:
                    record_fqdn = f"{device_name}.{tunnel_label}.{clean_infra_zone}"
                elif parsed_ip_address.is_global:
                    record_fqdn = f"{device_name}.cloud.{clean_infra_zone}"
                else:
                    continue

                records_by_zone[clean_infra_zone].append({
                    "name": record_fqdn,
                    "type": "A",
                    "value": ip_address,
                    "ttl": ttl,
                    "ptr": not parsed_ip_address.is_global,
                })

                if primary_ip and ip_address == primary_ip:
                    primary_target_fqdn = record_fqdn

        primary_cname = f"{device_name}.{clean_infra_zone}"
        if primary_target_fqdn and primary_target_fqdn != primary_cname:
            records_by_zone[clean_infra_zone].append({
                "name": primary_cname,
                "type": "CNAME",
                "value": primary_target_fqdn,
                "ttl": ttl,
                "ptr": False,
            })

        if host_data["config_context"]:
            dns_config = host_data["config_context"][0].get("dns")
            if dns_config and "records" in dns_config:
                for custom_entry in dns_config["records"]:
                    record_name = custom_entry["name"].strip(".").lower()
                    target_zone = next(
                        (zone_name for zone_name in sorted_records_by_zone if belongs_to_zone(record_name, zone_name)),
                        None,
                    )
                    if not target_zone:
                        raise ValueError(
                            f"Record '{record_name}' on '{device_name}' does not match any zone in {sorted_records_by_zone}"
                        )

                    records_by_zone[target_zone].append({
                        "name": record_name,
                        "type": custom_entry["type"].upper(),
                        "value": custom_entry["value"],
                        "ttl": ttl,
                        "ptr": custom_entry["ptr"],
                    })

    result = []
    for zone_name, zone_records in records_by_zone.items():
        result.append({"zone": zone_name, "records": zone_records})

    return result


class FilterModule:
    def filters(self):
        return {
            "netbox_dns_records": netbox_dns_records,
        }
