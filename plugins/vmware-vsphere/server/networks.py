import asyncio
import os
import ssl
from contextlib import contextmanager
from typing import Annotated, Literal

from pyVim.connect import Disconnect, SmartConnect
from pyVim.task import WaitForTask
from pyVmomi import vim
from pydantic import Field

from backend import endpoint, flags, mcp, name, run, safe
from trust import ca_file

Vlan = Annotated[int, Field(ge=0, le=4094)]
Mtu = Annotated[int, Field(ge=1280, le=9000)]


@contextmanager
def session():
    url = endpoint()
    ctx = ssl.create_default_context(cafile=ca_file(url))
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    si = SmartConnect(host=url.hostname, port=url.port or 443, user=os.environ["GOVC_USERNAME"],
                      pwd=os.environ["GOVC_PASSWORD"], sslContext=ctx)
    try:
        yield si
    finally:
        Disconnect(si)


@mcp.tool()
async def host_networks(host: str):
    """Inspect the host's standard virtual switches and port groups."""
    switches, groups = await asyncio.gather(run("host.vswitch.info", "-json", *flags(host=host)),
                                             run("host.portgroup.info", "-json", *flags(host=host)))
    return {"switches": switches, "port_groups": groups}


@mcp.tool()
async def standard_switch_create(host: str, switch: str, mtu: Mtu = 1500, spare_nic: str | None = None):
    """Create a host standard switch, optionally with a dedicated physical uplink."""
    return await run("host.vswitch.add", *flags(host=host, mtu=mtu, nic=spare_nic), name(switch))


@mcp.tool()
def standard_switch_edit(host_id: str, switch: str, mtu: Mtu | None = None, uplinks: list[str] | None = None):
    """Edit MTU or replace the complete uplink list. host_id is a HostSystem ID such as host-123."""
    if mtu is None and uplinks is None:
        raise ValueError("Supply an MTU or an uplink list.")
    with session() as si:
        host = vim.HostSystem(safe(host_id), si._stub)
        system = host.configManager.networkSystem
        current = next((s for s in system.networkInfo.vswitch if s.name == switch), None)
        if current is None:
            raise ValueError("Standard switch does not exist on this host.")
        spec = current.spec
        if mtu is not None:
            spec.mtu = mtu
        if uplinks is not None:
            spec.bridge = vim.host.VirtualSwitch.BondBridge(nicDevice=uplinks) if uplinks else None
        system.UpdateVirtualSwitch(vswitchName=switch, spec=spec)
    return "Updated"


@mcp.tool()
async def standard_switch_remove(host: str, switch: str):
    """Remove a standard switch from one host."""
    return await run("host.vswitch.remove", *flags(host=host), name(switch))


@mcp.tool()
async def standard_portgroup(host: str, group: str, action: Literal["create", "edit", "remove"],
                             switch: str | None = None, vlan: Vlan | None = None):
    """Manage a standard port group and its VLAN."""
    if action == "create":
        if not switch:
            raise ValueError("Specify the destination switch.")
        return await run("host.portgroup.add", *flags(host=host, vswitch=switch, vlan=vlan), name(group))
    if action == "remove":
        return await run("host.portgroup.remove", *flags(host=host), name(group))
    if switch is None and vlan is None:
        raise ValueError("Specify a switch or VLAN.")
    return await run("host.portgroup.change", *flags(host=host, **{"vswitch-name":switch, "vlan-id":vlan}), name(group))


@mcp.tool()
async def distributed_switch_create(switch: str, mtu: Mtu = 1500, uplink_count: Annotated[int, Field(ge=1)] = 2):
    """Create a distributed switch in the configured datacenter."""
    return await run("dvs.create", *flags(mtu=mtu), f"-num-uplinks={uplink_count}", name(switch))


@mcp.tool()
async def distributed_switch_edit(switch: str, mtu: Mtu):
    """Change distributed switch MTU."""
    return await run("dvs.change", *flags(mtu=mtu), safe(switch))


@mcp.tool()
def distributed_switch_host(switch_id: str, host_id: str, action: Literal["add", "edit", "remove"], uplinks: list[str] | None = None):
    """Set host membership; an explicit uplinks list supplies the complete physical NIC backing."""
    with session() as si:
        dvs = vim.DistributedVirtualSwitch(safe(switch_id), si._stub)
        host = vim.HostSystem(safe(host_id), si._stub)
        member = vim.dvs.HostMember.ConfigSpec(operation=action, host=host)
        if action != "remove" and uplinks is not None:
            member.backing = vim.dvs.HostMember.PnicBacking(pnicSpec=[
                vim.dvs.HostMember.PnicSpec(pnicDevice=name(nic)) for nic in uplinks])
        spec = vim.dvs.VmwareDistributedVirtualSwitch.ConfigSpec(configVersion=dvs.config.configVersion, host=[member])
        WaitForTask(dvs.ReconfigureDvs_Task(spec=spec))
    return "Updated"


@mcp.tool()
async def distributed_portgroup_create(switch: str, group: str, vlan: Vlan = 0):
    """Create a distributed port group with a VLAN."""
    return await run("dvs.portgroup.add", *flags(dvs=switch, vlan=vlan), name(group))


@mcp.tool()
async def distributed_portgroup_edit(group: str, vlan: Vlan):
    """Set a distributed port group's VLAN."""
    return await run("dvs.portgroup.change", *flags(vlan=vlan), safe(group))


@mcp.tool()
def distributed_network_remove(kind: Literal["switch", "portgroup"], object_id: str):
    """Destroy exactly one distributed switch or distributed port group by managed object ID."""
    with session() as si:
        cls = vim.DistributedVirtualSwitch if kind == "switch" else vim.dvs.DistributedVirtualPortgroup
        obj = cls(safe(object_id), si._stub)
        WaitForTask(obj.Destroy_Task())
    return "Removed"
