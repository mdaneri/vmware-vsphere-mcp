import asyncio
from typing import Annotated, Literal

from pydantic import Field, StrictBool

from backend import CREATE, MUTATE, READ_ONLY, SET_STATE, mcp, name, safe
import boot_order
import certificate
import customization
import datastores
import guest_ops
import guest_os
import isolation
import installer
import installer_media
import installer_field
import inventory as inspection
import networks
import transfers
import vm_console
import vm_creation
import vm_lifecycle as lifecycle

Positive = Annotated[int, Field(gt=0)]


@mcp.tool(annotations=READ_ONLY)
async def connection_status():
    """Read vCenter identity, API version and build."""
    return await asyncio.to_thread(inspection.about)


@mcp.tool(annotations=READ_ONLY)
async def inventory(kind: Literal["vm", "host", "network", "datastore", "pool", "folder", "switch", "datacenter", "cluster"], root: str = "/"):
    """Find objects by type. Return inventory paths and IDs for exact selection."""
    return await asyncio.to_thread(inspection.listing, kind, root)


@mcp.tool(annotations=READ_ONLY)
async def vm_info(vm: str):
    """Inspect VM configuration, devices, guest state and placement."""
    return await asyncio.to_thread(inspection.inspect_vm, vm)


@mcp.tool(annotations=CREATE)
async def vm_create(vm_name: str, datastore: str, pool: str, folder: str, network: str, cpu: Positive = 2,
                    memory_mb: Positive = 2048, disk_gb: Positive = 16, guest_id: str = "otherGuest64",
                    iso_datastore: str | None = None, iso_path: str | None = None, host: str | None = None,
                    firmware: Literal["bios", "efi"] | None = None, nested_virtualization: StrictBool | None = None):
    """Create a powered-off VM with a new disk and an attached adapter.

    Set nested_virtualization to true or false to expose or hide hardware virtualization from the guest.
    For staged installation specify host and firmware (efi or bios) on a standard
    network and omit both ISO arguments. Host alone defaults to BIOS.
    Supply iso_datastore and iso_path together to attach an installer ISO at power-on.
    Use a datastore-relative .iso path with forward slashes. The ISO datastore can
    differ from the disk datastore. For host-local media, supply a compatible host
    from the selected pool. Use exact inventory paths or IDs to disambiguate names.
    """
    if (iso_datastore is None) != (iso_path is None):
        raise ValueError("Supply both iso_datastore and iso_path to attach an installer ISO.")
    if firmware is not None and (firmware not in ("efi", "bios") or host is None or iso_path is not None):
        raise ValueError("Explicit firmware requires a host and no direct ISO arguments.")
    return await asyncio.to_thread(vm_creation.create_with_iso, name(vm_name), datastore, pool, folder,
        network, cpu, memory_mb, disk_gb, safe(guest_id), iso_datastore, iso_path, host, firmware, nested_virtualization)


@mcp.tool(annotations=SET_STATE)
async def vm_reconfigure(vm: str, new_name: str | None = None, cpu: Positive | None = None,
                         memory_mb: Positive | None = None, nested_virtualization: StrictBool | None = None):
    """Rename a VM or change CPU, memory or nested virtualization. Provide at least one change.

    Set nested_virtualization to true or false only on a powered-off VM. Omit to preserve its setting.
    """
    if new_name:
        name(new_name)
    elif cpu is None and memory_mb is None and nested_virtualization is None:
        raise ValueError("Specify a new name, CPU count, memory size, or nested virtualization setting.")
    return await lifecycle.invoke(vm, lifecycle.reconfigure, new_name or None, cpu, memory_mb, nested_virtualization)


@mcp.tool(annotations=MUTATE)
async def vm_power(vm: str, action: Literal["on", "off", "shutdown_guest", "restart_guest"]):
    """Change power state. Guest actions use VMware Tools and never force power off."""
    return await lifecycle.invoke(vm, lifecycle.power, action)


@mcp.tool(annotations=CREATE)
async def vm_clone(vm: str, clone_name: str, datastore: str, pool: str, folder: str):
    """Make a powered-off full clone in the selected placement."""
    return await lifecycle.invoke(vm, lifecycle.clone, name(clone_name), datastore, pool, folder)


@mcp.tool(annotations=MUTATE)
async def vm_delete(vm: str):
    """Destroy the specified VM and its backing files."""
    return await lifecycle.invoke(vm, lifecycle.delete)


@mcp.tool(annotations=READ_ONLY)
async def snapshots(vm: str):
    """List snapshots and identify the current snapshot."""
    return await lifecycle.invoke(vm, lifecycle.snapshots)


@mcp.tool(annotations=MUTATE)
async def snapshot_change(vm: str, action: Literal["create", "remove", "revert"], snapshot: str):
    """Create a disk snapshot, remove one snapshot, or restore a named snapshot."""
    return await lifecycle.invoke(vm, lifecycle.snapshot_change, action, safe(snapshot))


@mcp.tool(annotations=READ_ONLY)
async def vm_devices(vm: str):
    """List device names for disk or adapter operations."""
    return await asyncio.to_thread(inspection.inspect_vm, vm, devices=True)


@mcp.tool(annotations=CREATE)
async def disk_add(vm: str, disk_path: str, size_gb: Positive):
    """Create and attach a virtual disk. Supply a datastore-relative path such as my-vm/data."""
    return await lifecycle.invoke(vm, lifecycle.disk_add, safe(disk_path), size_gb)


@mcp.tool(annotations=SET_STATE)
async def disk_expand(vm: str, device: str, size_gb: Positive):
    """Expand an existing virtual disk to the specified total size."""
    return await lifecycle.invoke(vm, lifecycle.disk_change, safe(device), size_gb)


@mcp.tool(annotations=MUTATE)
async def disk_detach(vm: str, device: str):
    """Detach a disk, retaining its backing file."""
    if not device.startswith("disk-"):
        raise ValueError("Select a disk from vm_devices.")
    return await lifecycle.invoke(vm, lifecycle.disk_change, safe(device), None)


@mcp.tool(annotations=CREATE)
async def adapter_add(vm: str, network: str, model: Literal["vmxnet3", "e1000e", "e1000"] = "vmxnet3"):
    """Add a VM adapter backed by a standard or distributed port group."""
    return await lifecycle.invoke(vm, lifecycle.adapter_add, safe(network), model)


@mcp.tool(annotations=MUTATE)
async def adapter_change(vm: str, device: str, action: Literal["move", "remove", "connect", "disconnect"], network: str | None = None):
    """Move a NIC to another port group, remove it, or change its connection state."""
    if not device.startswith("ethernet-"):
        raise ValueError("Select an ethernet device from vm_devices.")
    return await lifecycle.invoke(vm, lifecycle.adapter_change, safe(device), action, network)


if __name__ == "__main__":
    mcp.run()
