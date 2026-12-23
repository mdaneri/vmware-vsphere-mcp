import json
import re
from typing import Annotated, Literal

from pyVmomi import vim
from pydantic import Field

from inventory import configured_dc, descendants, json_value, resolve, unique
from backend import CREATE, MUTATE, READ_ONLY, SET_STATE, name, safe, session, worker_tool
from sessions import SessionError, sdk, wait_task

Vlan = Annotated[int, Field(ge=0, le=4094)]
Mtu = Annotated[int, Field(ge=1280, le=9000)]


DVS = vim.dvs.VmwareDistributedVirtualSwitch
Portgroup = vim.dvs.DistributedVirtualPortgroup


def _datacenter(si):
    content = si.content
    center = configured_dc(content) or unique(descendants(
        content, content.rootFolder, vim.Datacenter, ["name"]))
    if not center:
        raise SessionError("Configure a single datacenter with GOVC_DATACENTER.")
    return center


def _resolve(si, selector, kind, *, by_id=False):
    content = si.content
    dc = _datacenter(si)
    obj = resolve(content, selector, kind)
    if by_id and obj._moId != selector:
        raise SessionError("Specify an exact managed object ID.")
    # Global paths and IDs must still belong to the selected datacenter.
    folder = dc.hostFolder if kind is vim.HostSystem else dc.networkFolder
    if obj not in descendants(content, folder, kind, ["name"]):
        raise SessionError("Object is outside the selected datacenter.")
    return obj


def _system(si, host, *, by_id=False):
    return _resolve(si, host, vim.HostSystem, by_id=by_id).configManager.networkSystem


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def host_networks(host: str):
    """Inspect the host's standard virtual switches and port groups."""
    with session() as si:
        info = _system(si, host).networkInfo
        return {"switches": json.dumps({"vswitch": info.vswitch}, default=json_value),
                "port_groups": json.dumps({"portgroup": info.portgroup}, default=json_value)}


def describe_host_placement(host):
    runtime = host.runtime
    networks = []
    for network in host.network:
        if isinstance(network, vim.dvs.DistributedVirtualPortgroup) and network.config.uplink:
            continue
        networks.append({"id": network._GetMoId(), "name": network.name, "type": network._wsdlName})
    return {
        "id": host._GetMoId(),
        "name": host.name,
        "connection_state": runtime.connectionState,
        "in_maintenance_mode": runtime.inMaintenanceMode,
        "networks": networks,
    }


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def host_placement(host: str) -> dict:
    """Read an ESXi host's connection and maintenance state and vSphere network inventory.

    Use an absolute host inventory path or a HostSystem ID from inventory.
    Includes distributed port groups reported for this host. Groups marked as uplinks are omitted.
    """
    with session() as si:
        if host.startswith("/"):
            selected = si.content.searchIndex.FindByInventoryPath(host)
        elif re.fullmatch(r"[A-Za-z0-9_-]+", host):
            selected = vim.HostSystem(host, si._stub)
        else:
            selected = None
        if not isinstance(selected, vim.HostSystem):
            raise SessionError("Select an existing host by its absolute inventory path or HostSystem ID from inventory.")
        return describe_host_placement(selected)


def _check_nics(info, uplinks):
    devices = {nic.device for nic in info.pnic}
    if len(set(uplinks)) != len(uplinks) or any(name(nic) not in devices for nic in uplinks):
        raise SessionError("Specify distinct physical NICs present on this host.")


def _switch(info, switch):
    name(switch)
    for current in info.vswitch:
        if current.name == switch:
            return current
    raise SessionError("Standard switch does not exist on this host.")


@worker_tool(annotations=CREATE)
@sdk()
def standard_switch_create(host: str, switch: str, mtu: Mtu = 1500, spare_nic: str | None = None):
    """Create a host standard switch, optionally with a dedicated physical uplink."""
    with session() as si:
        system = _system(si, host)
        spec = vim.host.VirtualSwitch.Specification(numPorts=128, mtu=mtu)
        if spare_nic is not None:
            _check_nics(system.networkInfo, [spare_nic])
            spec.bridge = vim.host.VirtualSwitch.BondBridge(nicDevice=[spare_nic])
        system.AddVirtualSwitch(vswitchName=name(switch), spec=spec)
    return "Completed"


@worker_tool(annotations=SET_STATE)
@sdk()
def standard_switch_edit(host_id: str, switch: str, mtu: Mtu | None = None, uplinks: list[str] | None = None):
    """Edit MTU or replace the complete uplink list. host_id is a HostSystem ID such as host-123."""
    if mtu is None and uplinks is None:
        raise SessionError("Supply an MTU or an uplink list.")
    with session() as si:
        system = _system(si, host_id, by_id=True)
        info = system.networkInfo
        spec = _switch(info, switch).spec
        if mtu is not None:
            spec.mtu = mtu
        if uplinks is not None:
            _check_nics(info, uplinks)
            spec.bridge = vim.host.VirtualSwitch.BondBridge(nicDevice=uplinks) if uplinks else None
        system.UpdateVirtualSwitch(vswitchName=switch, spec=spec)
    return "Updated"


@worker_tool(annotations=MUTATE)
@sdk()
def standard_switch_remove(host: str, switch: str):
    """Remove a standard switch from one host."""
    with session() as si:
        _system(si, host).RemoveVirtualSwitch(vswitchName=name(switch))
    return "Completed"


@worker_tool(annotations=MUTATE)
@sdk()
def standard_portgroup(host: str, group: str, action: Literal["create", "edit", "remove"],
                             switch: str | None = None, vlan: Vlan | None = None):
    """Manage a standard port group and its VLAN."""
    name(group)
    if action == "create" and not switch:
        raise SessionError("Specify the destination switch.")
    if action == "edit" and switch is None and vlan is None:
        raise SessionError("Specify a switch or VLAN.")
    with session() as si:
        system = _system(si, host)
        if action == "remove":
            system.RemovePortGroup(pgName=group)
        elif action == "create":
            spec = vim.host.PortGroup.Specification(name=group, vswitchName=name(switch),
                                                    vlanId=vlan or 0, policy=vim.host.NetworkPolicy())
            system.AddPortGroup(portgrp=spec)
        elif action == "edit":
            spec = next((pg.spec for pg in system.networkInfo.portgroup if pg.spec.name == group), None)
            if spec is None:
                raise SessionError("Standard port group does not exist on this host.")
            if switch is not None:
                spec.vswitchName = name(switch)
            if vlan is not None:
                spec.vlanId = vlan
            system.UpdatePortGroup(pgName=group, portgrp=spec)
    return "Completed"


@worker_tool(annotations=CREATE)
@sdk()
def distributed_switch_create(switch: str, mtu: Mtu = 1500, uplink_count: Annotated[int, Field(ge=1)] = 2):
    """Create a distributed switch in the configured datacenter."""
    policy = vim.DistributedVirtualSwitch.NameArrayUplinkPortPolicy(
        uplinkPortName=[f"Uplink {i + 1}" for i in range(uplink_count)])
    config = DVS.ConfigSpec(name=name(switch), maxMtu=mtu, uplinkPortPolicy=policy)
    with session() as si:
        folder = _datacenter(si).networkFolder
        wait_task(folder.CreateDVS_Task(spec=vim.DistributedVirtualSwitch.CreateSpec(configSpec=config)))
    return "Completed"


@worker_tool(annotations=SET_STATE)
@sdk()
def distributed_switch_edit(switch: str, mtu: Mtu):
    """Change distributed switch MTU."""
    with session() as si:
        dvs = _resolve(si, switch, vim.DistributedVirtualSwitch)
        spec = DVS.ConfigSpec(configVersion=dvs.config.configVersion, maxMtu=mtu)
        wait_task(dvs.ReconfigureDvs_Task(spec=spec))
    return "Completed"


@worker_tool(annotations=MUTATE)
@sdk()
def distributed_switch_host(switch_id: str, host_id: str, action: Literal["add", "edit", "remove"], uplinks: list[str] | None = None):
    """Set host membership; an explicit uplinks list supplies the complete physical NIC backing."""
    with session() as si:
        dvs = _resolve(si, switch_id, vim.DistributedVirtualSwitch, by_id=True)
        host = _resolve(si, host_id, vim.HostSystem, by_id=True)
        member = vim.dvs.HostMember.ConfigSpec(operation=action, host=host)
        if action != "remove" and uplinks is not None:
            if uplinks:
                _check_nics(host.configManager.networkSystem.networkInfo, uplinks)
            member.backing = vim.dvs.HostMember.PnicBacking(pnicSpec=[
                vim.dvs.HostMember.PnicSpec(pnicDevice=name(nic)) for nic in uplinks])
        spec = vim.dvs.VmwareDistributedVirtualSwitch.ConfigSpec(configVersion=dvs.config.configVersion, host=[member])
        wait_task(dvs.ReconfigureDvs_Task(spec=spec))
    return "Updated"


@worker_tool(annotations=CREATE)
@sdk()
def distributed_portgroup_create(switch: str, group: str, vlan: Vlan = 0):
    """Create a distributed port group with a VLAN."""
    with session() as si:
        dvs = _resolve(si, switch, vim.DistributedVirtualSwitch)
        spec = Portgroup.ConfigSpec(name=name(group), type="earlyBinding", numPorts=128,
                                    defaultPortConfig=_vlan_settings(vlan))
        wait_task(dvs.AddDVPortgroup_Task(spec=[spec]))
    return "Completed"


def _vlan_settings(vlan):
    return DVS.VmwarePortConfigPolicy(vlan=DVS.VlanIdSpec(inherited=False, vlanId=vlan))


@worker_tool(annotations=SET_STATE)
@sdk()
def distributed_portgroup_edit(group: str, vlan: Vlan):
    """Set a distributed port group's VLAN."""
    with session() as si:
        pg = _resolve(si, group, Portgroup)
        spec = Portgroup.ConfigSpec(configVersion=pg.config.configVersion,
                                    defaultPortConfig=_vlan_settings(vlan))
        wait_task(pg.ReconfigureDVPortgroup_Task(spec=spec))
    return "Completed"


@worker_tool(annotations=MUTATE)
@sdk()
def distributed_network_remove(kind: Literal["switch", "portgroup"], object_id: str):
    """Destroy exactly one distributed switch or distributed port group by managed object ID."""
    with session() as si:
        cls = vim.DistributedVirtualSwitch if kind == "switch" else vim.dvs.DistributedVirtualPortgroup
        obj = _resolve(si, object_id, cls, by_id=True)
        wait_task(obj.Destroy_Task())
    return "Removed"
