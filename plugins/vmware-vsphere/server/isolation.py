"""Fresh, scoped standard-switch evidence. Never serialize raw SDK objects."""
import re
from datetime import datetime, timezone

from pyVmomi import vim
from backend import READ_ONLY, session, worker_tool
from inventory import collect
from sessions import SessionError, sdk

D = vim.vm.device


def require(condition):
    if not condition:
        raise SessionError("Incomplete, inconsistent or unsupported inventory. Stop and inspect the selected objects.")


def unique(items, key):
    result = {}
    for item in items:
        value = key(item)
        require(value and value not in result)
        result[value] = item
    return result


def ids(objects):
    return sorted(unique(objects, lambda obj: obj._moId))


def identity(content):
    about = content.about
    require(about.instanceUuid and about.build and about.apiType == "VirtualCenter")
    return dict(vcenter_uuid=about.instanceUuid, build=about.build)


def vm_identity(vm, config, runtime):
    require(config.uuid and config.instanceUuid and config.changeVersion and runtime.host
            and runtime.connectionState == "connected" and runtime.powerState)
    return dict(vm_id=vm._moId, bios_uuid=config.uuid, instance_uuid=config.instanceUuid,
                change_version=config.changeVersion, host_id=runtime.host._moId, power=runtime.powerState)


def adapter(device, networks):
    b, c = device.backing, device.connectable
    require(device.macAddress and c and all(type(flag) is bool for flag in
            (c.connected, c.startConnected, c.allowGuestControl)))
    row = dict(key=device.key, model=device._wsdlName, mac=device.macAddress,
               connected=c.connected, start_connected=c.startConnected, guest_control=c.allowGuestControl)
    if isinstance(b, D.VirtualEthernetCard.NetworkBackingInfo):
        require(type(b.network) is vim.Network and b.network in networks and b.deviceName == networks[b.network])
        return dict(row, network_id=b.network._moId, group=b.deviceName)
    require(isinstance(b, D.VirtualEthernetCard.DistributedVirtualPortBackingInfo)
            and b.port.switchUuid and b.port.portgroupKey)
    return dict(row, switch_uuid=b.port.switchUuid, portgroup_key=b.port.portgroupKey, port_key=b.port.portKey)


def members(content, host, networks, selected):
    objects = host.vm
    ids(objects)
    rows = collect(content, objects, vim.VirtualMachine, [
        "config.uuid", "config.instanceUuid", "config.changeVersion", "config.hardware.device",
        "runtime.host", "runtime.connectionState", "runtime.powerState",
        "guest.toolsRunningStatus", "guest.guestOperationsReady"]) if objects else {}
    require(set(rows) == set(objects))
    matches = {network: [] for network in selected}
    seen, bios = set(), set()
    for vm, props in rows.items():
        require(props["runtime.host"] == host and props["runtime.connectionState"] == "connected"
                and props["runtime.powerState"] and props["config.changeVersion"]
                and props["config.uuid"] and props["config.instanceUuid"] and props["config.hardware.device"])
        devices = sorted(props["config.hardware.device"], key=lambda d: d.key)
        require(len({d.key for d in devices}) == len(devices))
        nics = [adapter(d, networks) for d in devices if isinstance(d, D.VirtualEthernetCard)]
        attached = {n.get("network_id") for n in nics}
        if not attached.intersection(selected):
            continue
        require(props["config.instanceUuid"] not in seen and props["config.uuid"] not in bios)
        bios.add(props["config.uuid"])
        seen.add(props["config.instanceUuid"])
        other = [dict(key=d.key, model=d._wsdlName, backing=d.backing._wsdlName if d.backing else None,
                      connected=d.connectable.connected if d.connectable else None,
                      start_connected=d.connectable.startConnected if d.connectable else None)
                 for d in devices if not isinstance(d, D.VirtualEthernetCard)]
        row = dict(vm_id=vm._moId, bios_uuid=props["config.uuid"], instance_uuid=props["config.instanceUuid"],
                   change_version=props["config.changeVersion"], power=props["runtime.powerState"],
                   host_id=host._moId, tools=props.get("guest.toolsRunningStatus"),
                   guest_operations_ready=props.get("guest.guestOperationsReady"), nics=nics, other_devices=other)
        for network in attached.intersection(selected):
            matches[network].append(row)
    return {key: sorted(value, key=lambda x: x["vm_id"]) for key, value in matches.items()}


def host_adapter(nic, groups):
    spec = nic.spec
    require(nic.device and nic.key and spec)
    group = nic.portgroup or spec.portgroup
    port = spec.distributedVirtualPort
    if port:
        require(port.switchUuid and port.portgroupKey and not group)
        return dict(device=nic.device, key=nic.key, switch_uuid=port.switchUuid, portgroup_key=port.portgroupKey)
    require(group in groups and not spec.opaqueNetwork and (not spec.portgroup or spec.portgroup == group))
    return dict(device=nic.device, key=nic.key, group=group, group_key=groups[group].key)


def observe(content, host, network_id):
    require(host.runtime.connectionState == "connected")
    info = host.configManager.networkSystem.networkInfo
    groups = unique(info.portgroup, lambda g: g.spec.name)
    unique(info.portgroup, lambda g: g.key)
    switches = unique(info.vswitch, lambda s: s.key)
    unique(info.vswitch, lambda s: s.name)
    host_networks = host.network
    ids(host_networks)
    networks = {n: n.name for n in host_networks if type(n) is vim.Network}
    by_name = unique(networks, networks.get)
    by_id = unique(networks, lambda n: n._moId)
    require(network_id in by_id)
    target = networks[by_id[network_id]]
    require(target in groups and groups[target].vswitch in switches)
    switch = switches[groups[target].vswitch]
    require(switch.spec)
    siblings = [g for g in groups.values() if g.vswitch == switch.key or g.spec.vswitchName == switch.name]
    require(sorted(switch.portgroup) == sorted(g.key for g in siblings))
    selected = {}
    for g in sorted(siblings, key=lambda g: g.key):
        require(g.vswitch == switch.key and g.spec.vswitchName == switch.name and g.spec.vlanId is not None)
        net = by_name[g.spec.name]
        hosts = ids(net.host)
        require(hosts == [host._moId] and net.summary.accessible is True)
        selected[net._moId] = dict(name=g.spec.name, key=g.key, switch_key=g.vswitch,
                                   vlan=g.spec.vlanId, host_ids=hosts, vm_ids=ids(net.vm))
    actual = members(content, host, networks, selected)
    for key, data in selected.items():
        require(data["vm_ids"] == [vm["vm_id"] for vm in actual[key]])
        data["vms"] = actual[key]
    physical = unique(info.pnic, lambda p: p.key)
    bridge = switch.spec.bridge
    uplinks = [physical[key].device for key in switch.pnic]
    require(all(uplinks))
    bridge_devices = []
    if isinstance(bridge, vim.host.VirtualSwitch.SimpleBridge):
        bridge_devices = [bridge.nicDevice]
    elif isinstance(bridge, vim.host.VirtualSwitch.BondBridge):
        bridge_devices = sorted(bridge.nicDevice)
    require(all(bridge_devices))
    def adapters(items):
        return sorted((host_adapter(n, groups) for n in items), key=lambda a: a["key"])
    return dict(**identity(content), host_id=host._moId, network_id=network_id,
                switch=dict(name=switch.name, key=switch.key, bridge=bridge._wsdlName if bridge else None,
                            bridge_devices=bridge_devices, uplinks=sorted(uplinks), physical_keys=sorted(switch.pnic)),
                groups=selected, vmkernel=adapters(info.vnic), service_console=adapters(info.consoleVnic))


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def standard_network_evidence(host_id: str, network_id: str) -> dict:
    """Read two matching host-local standard switch observations. Evaluate membership and isolation before use."""
    require(re.fullmatch(r"host-[0-9]+", host_id) and re.fullmatch(r"network-[0-9]+", network_id))
    with session() as si:
        host = vim.HostSystem(host_id, si._stub)
        first = observe(si.content, host, network_id)
        require(first == observe(si.content, host, network_id))
        return dict(first, observed_at=datetime.now(timezone.utc).isoformat())
