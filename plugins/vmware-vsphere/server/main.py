import asyncio
from typing import Annotated, Literal

from pydantic import Field

from backend import flags, mcp, name, run, safe
import boot_order
import certificate
import datastores
import guest_ops
import guest_os
import networks
import transfers
import vm_console
import vm_creation

Positive = Annotated[int, Field(gt=0)]


@mcp.tool()
async def connection_status():
    """Read vCenter identity, API version and build."""
    return await run("about", "-json")


@mcp.tool()
async def inventory(kind: Literal["vm", "host", "network", "datastore", "pool", "folder", "switch", "datacenter", "cluster"], root: str = "/"):
    """Find objects by type. Return inventory paths and IDs for exact selection."""
    types = {"vm":"VirtualMachine", "host":"HostSystem", "network":"Network", "datastore":"Datastore",
             "pool":"ResourcePool", "folder":"Folder", "switch":"DistributedVirtualSwitch", "datacenter":"Datacenter",
             "cluster":"ClusterComputeResource"}
    return await run("find", "-l", "-I", safe(root), "-type", types[kind])


@mcp.tool()
async def vm_info(vm: str):
    """Inspect VM configuration, devices, guest state and placement."""
    return await run("vm.info", "-json", safe(vm))


@mcp.tool()
async def vm_create(vm_name: str, datastore: str, pool: str, folder: str, network: str, cpu: Positive = 2,
                    memory_mb: Positive = 2048, disk_gb: Positive = 16, guest_id: str = "otherGuest64",
                    iso_datastore: str | None = None, iso_path: str | None = None, host: str | None = None):
    """Create a powered-off VM with a new disk and an attached adapter.

    Supply iso_datastore and iso_path together to attach an installer ISO at power-on.
    Use a datastore-relative .iso path with forward slashes. The ISO datastore can
    differ from the disk datastore. For host-local media, supply a compatible host
    from the selected pool. Use exact inventory paths or IDs to disambiguate names.
    """
    if iso_datastore is not None or iso_path is not None:
        if iso_datastore is None or iso_path is None:
            raise ValueError("Supply both iso_datastore and iso_path to attach an installer ISO.")
        return await asyncio.to_thread(vm_creation.create_with_iso, name(vm_name), datastore, pool, folder,
            network, cpu, memory_mb, disk_gb, safe(guest_id), iso_datastore, iso_path, host)
    if host is not None:
        raise ValueError("Supply host with iso_datastore and iso_path for ISO placement.")
    return await run("vm.create", "-on=false", *flags(ds=datastore, pool=pool, folder=folder,
        net=network, c=cpu, m=memory_mb, disk=f"{disk_gb}GB", g=guest_id), name(vm_name))


@mcp.tool()
async def vm_reconfigure(vm: str, new_name: str | None = None, cpu: Positive | None = None, memory_mb: Positive | None = None):
    """Rename a VM or change CPU and memory. Provide at least one change."""
    changes = flags(name=name(new_name) if new_name else None, c=cpu, m=memory_mb)
    if not changes:
        raise ValueError("Specify a new name, CPU count, or memory size.")
    return await run("vm.change", *flags(vm=vm), *changes)


@mcp.tool()
async def vm_power(vm: str, action: Literal["on", "off", "shutdown_guest", "restart_guest"]):
    """Change power state. Guest actions use VMware Tools and never force power off."""
    mode = {"on":"on", "off":"off", "shutdown_guest":"s", "restart_guest":"r"}
    return await run("vm.power", "-" + mode[action], safe(vm))


@mcp.tool()
async def vm_clone(vm: str, clone_name: str, datastore: str, pool: str, folder: str):
    """Make a powered-off full clone in the selected placement."""
    return await run("vm.clone", "-on=false", *flags(vm=vm, ds=datastore, pool=pool, folder=folder), name(clone_name))


@mcp.tool()
async def vm_delete(vm: str):
    """Destroy the specified VM and its backing files."""
    return await run("vm.destroy", safe(vm))


@mcp.tool()
async def snapshots(vm: str):
    """List snapshots and identify the current snapshot."""
    return await run("snapshot.tree", *flags(vm=vm))


@mcp.tool()
async def snapshot_change(vm: str, action: Literal["create", "remove", "revert"], snapshot: str):
    """Create a disk snapshot, remove one snapshot, or restore a named snapshot."""
    args = ["-m=false"] if action == "create" else []
    return await run("snapshot." + action, *flags(vm=vm), *args, safe(snapshot))


@mcp.tool()
async def vm_devices(vm: str):
    """List device names for disk or adapter operations."""
    return await run("device.ls", *flags(vm=vm))


@mcp.tool()
async def disk_add(vm: str, disk_path: str, size_gb: Positive):
    """Create and attach a virtual disk. Supply a datastore-relative path such as my-vm/data."""
    return await run("vm.disk.create", *flags(vm=vm, name=disk_path, size=f"{size_gb}GB"))


@mcp.tool()
async def disk_expand(vm: str, device: str, size_gb: Positive):
    """Expand an existing virtual disk to the specified total size."""
    return await run("vm.disk.change", *flags(vm=vm, size=f"{size_gb}GB"), "-disk.name=" + safe(device))


@mcp.tool()
async def disk_detach(vm: str, device: str):
    """Detach a disk, retaining its backing file."""
    if not device.startswith("disk-"):
        raise ValueError("Select a disk from vm_devices.")
    return await run("device.remove", "-keep", *flags(vm=vm), safe(device))


@mcp.tool()
async def adapter_add(vm: str, network: str, model: Literal["vmxnet3", "e1000e", "e1000"] = "vmxnet3"):
    """Add a VM adapter backed by a standard or distributed port group."""
    return await run("vm.network.add", *flags(vm=vm, net=network), "-net.adapter=" + model)


@mcp.tool()
async def adapter_change(vm: str, device: str, action: Literal["move", "remove", "connect", "disconnect"], network: str | None = None):
    """Move a NIC to another port group, remove it, or change its connection state."""
    if not device.startswith("ethernet-"):
        raise ValueError("Select an ethernet device from vm_devices.")
    if action == "move":
        if not network:
            raise ValueError("Select a destination network.")
        return await run("vm.network.change", *flags(vm=vm, net=network), safe(device))
    return await run("device." + action, *flags(vm=vm), safe(device))


if __name__ == "__main__":
    mcp.run()
