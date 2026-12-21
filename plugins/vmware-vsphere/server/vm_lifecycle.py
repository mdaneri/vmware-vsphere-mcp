"""VM lifecycle operations on the shared SOAP session."""
import asyncio
import os
from copy import copy

from pyVmomi import vim, vmodl

from backend import safe, session
from sessions import SessionError, execute, verify_write
from vm_creation import device, inventory_objects, network_backing, power_state, select, vm_folder
from vm_tasks import complete
from guest_ops import properties


def resolve_vm(si, selector):
    root = si.content.rootFolder
    dc = os.getenv("GOVC_DATACENTER")
    if dc and dc != "/":
        root = select(si, dc, inventory_objects(si, root, vim.Datacenter), "datacenter")
    if selector.startswith("/"):
        vm = si.content.searchIndex.FindByInventoryPath(selector)
        if isinstance(vm, vim.VirtualMachine):
            parent = vm.parent
            while parent and parent != root:
                parent = parent.parent
            if parent == root:
                return vm
        raise SessionError("Select a VM in the configured datacenter.")
    return select(si, selector, inventory_objects(si, root, vim.VirtualMachine), "VM")


async def invoke(selector, operation, *args):
    def call():
        with session() as si:
            vm = resolve_vm(si, safe(selector))
            result = operation(si, vm, *args)
            return "Completed" if result is None else result
    return await asyncio.to_thread(execute, call, operation is snapshots)


def check(condition):
    if not condition:
        raise SessionError("Requested state was not observed.")


def reconfigure(si, vm, new_name, cpu, memory_mb):
    spec = vim.vm.ConfigSpec(name=new_name, numCPUs=cpu, memoryMB=memory_mb, changeVersion=vm.config.changeVersion)
    complete(vm.ReconfigVM_Task(spec=spec))
    with verify_write("VM reconfiguration", vm._moId):
        hardware = vm.config.hardware
        check((not new_name or vm.name == new_name) and (not cpu or hardware.numCPU == cpu)
              and (not memory_mb or hardware.memoryMB == memory_mb))


def power(si, vm, action):
    # Guest calls acknowledge the request asynchronously. Never escalate to a hard reset or power-off.
    if action == "shutdown_guest":
        vm.ShutdownGuest()
        return
    if action == "restart_guest":
        vm.RebootGuest()
        return
    target = "poweredOn" if action == "on" else "poweredOff"
    if power_state(si, vm) != target:
        complete(vm.PowerOnVM_Task() if action == "on" else vm.PowerOffVM_Task())
        with verify_write("VM power change", vm._moId):
            check(power_state(si, vm) == target)


def clone(si, vm, clone_name, datastore, pool, folder):
    destination, dc = vm_folder(si, folder)
    store = select(si, datastore, dc.datastore, "datastore")
    resource_pool = select(si, pool, inventory_objects(si, dc.hostFolder, vim.ResourcePool), "resource pool")
    location = vim.vm.RelocateSpec(datastore=store, pool=resource_pool,
                                   diskMoveType="moveAllDiskBackingsAndDisallowSharing")
    spec = vim.vm.CloneSpec(location=location, powerOn=False, template=False)
    result = complete(vm.CloneVM_Task(folder=destination, name=clone_name, spec=spec))
    with verify_write("VM clone", result._moId):
        check(result.name == clone_name and power_state(si, result) == "poweredOff"
              and result.parent == destination)


def delete(si, vm):
    complete(vm.Destroy_Task())
    with verify_write("VM deletion", vm._moId):
        try:
            vm.name
        except vmodl.fault.ManagedObjectNotFound:
            return
        check(False)


def tree(nodes, depth=0):
    for node in nodes:
        yield node, depth
        yield from tree(node.childSnapshotList, depth + 1)


def snapshots(si, vm):
    info = properties(si, vm, "snapshot").get("snapshot")
    lines = []
    if info:
        for node, depth in tree(info.rootSnapshotList):
            lines.append("  " * depth + node.name)
            if node.snapshot == info.currentSnapshot:
                lines.append("  " * depth + ".")
    return "\n".join(lines) or "Completed"


def snapshot_change(si, vm, action, snapshot):
    if action == "create":
        ref = complete(vm.CreateSnapshot_Task(name=snapshot, description="", memory=False, quiesce=False))
    else:
        info = properties(si, vm, "snapshot").get("snapshot")
        matches = [n.snapshot for n, _ in tree(info.rootSnapshotList) if n.name == snapshot] if info else []
        if len(matches) != 1:
            raise SessionError("Select exactly one snapshot by unique name.")
        ref = matches[0]
        complete(ref.RemoveSnapshot_Task(removeChildren=False) if action == "remove" else ref.RevertToSnapshot_Task())
    with verify_write("Snapshot " + action, vm._moId):
        info = properties(si, vm, "snapshot").get("snapshot")
        if action == "remove":
            check(not info or all(n.snapshot != ref for n, _ in tree(info.rootSnapshotList)))
        else:
            check(info and info.currentSnapshot == ref)


def change_device(vm, config, operation, item, verify, create=False):
    change = device.VirtualDeviceSpec(operation=operation, device=item, fileOperation="create" if create else None)
    spec = vim.vm.ConfigSpec(changeVersion=config.changeVersion, deviceChange=[change])
    complete(vm.ReconfigVM_Task(spec=spec))
    with verify_write("Device " + operation, vm._moId):
        devices = vm.config.hardware.device
        if operation == "remove":
            check(all(d.key != item.key for d in devices))
        else:
            old = {d.key for d in config.hardware.device}
            candidates = [d for d in devices if d.key not in old] if operation == "add" else [
                d for d in devices if d.key == item.key]
            check(any(verify(d) for d in candidates))


def selected(config, kind, selector):
    items = [d for d in config.hardware.device if isinstance(d, kind)]
    if kind == device.VirtualDisk:
        matches = [d for d in items if f"disk-{d.controllerKey}-{d.unitNumber}" == selector]
    else:
        # govc numbers Ethernet devices from PCI unit 7, preserving gaps after removal.
        matches = [d for d in items if d.unitNumber is not None and not 36 <= d.unitNumber <= 45
                   and f"ethernet-{d.unitNumber - 7}" == selector]
    if len(matches) != 1:
        raise SessionError("Select exactly one matching device from vm_devices.")
    return copy(matches[0])


def disk_add(si, vm, path, size):
    if "\\" in path or ":" in path or any(part in ("", ".", "..") for part in path.split("/")):
        raise SessionError("Use a datastore-relative disk path with forward slashes.")
    config = vm.config
    devices = config.hardware.device
    for controller in devices:
        if isinstance(controller, device.VirtualSCSIController):
            used = {d.unitNumber for d in devices if d.controllerKey == controller.key}
            used.add(controller.scsiCtlrUnitNumber if controller.scsiCtlrUnitNumber is not None else 7)
            unit = next((n for n in range(16) if n not in used), None)
            if unit is not None:
                break
    else:
        raise SessionError("No SCSI controller with a free unit is available.")
    store = config.files.vmPathName.partition("]")[0] + "]"
    filename = f"{store} {path.removesuffix('.vmdk')}.vmdk"
    backing = device.VirtualDisk.FlatVer2BackingInfo(fileName=filename, diskMode="persistent", thinProvisioned=True)
    disk = device.VirtualDisk(key=-1, controllerKey=controller.key, unitNumber=unit,
                              capacityInKB=size * 1024**2, backing=backing)
    change_device(vm, config, "add", disk, lambda d: isinstance(d, device.VirtualDisk)
                  and d.backing.fileName == filename and d.capacityInKB == disk.capacityInKB, create=True)


def disk_change(si, vm, selector, size):
    config = vm.config
    disk = selected(config, device.VirtualDisk, selector)
    if size is None:
        # Omit fileOperation entirely so the backing survives detachment.
        return change_device(vm, config, "remove", disk, None)
    if size * 1024**2 <= disk.capacityInKB:
        raise SessionError("Specify a total size larger than the existing disk.")
    disk.capacityInKB = size * 1024**2
    disk.capacityInBytes = size * 1024**3
    change_device(vm, config, "edit", disk, lambda d: d.capacityInKB == disk.capacityInKB)


def backing_for(si, vm, network):
    parent = vm.parent
    while parent and not isinstance(parent, vim.Datacenter):
        parent = parent.parent
    if not parent:
        raise SessionError("Cannot determine the VM datacenter.")
    return network_backing(select(si, network, parent.network, "network"))


def same_network(actual, expected):
    if type(actual) != type(expected):
        return False
    if hasattr(expected, "port"):
        return (actual.port.switchUuid == expected.port.switchUuid
                and actual.port.portgroupKey == expected.port.portgroupKey)
    if hasattr(expected, "opaqueNetworkId"):
        return actual.opaqueNetworkId == expected.opaqueNetworkId
    return actual.deviceName == expected.deviceName and (not actual.network or actual.network == expected.network)


def adapter_add(si, vm, network, model):
    config = vm.config
    kind = {"vmxnet3": device.VirtualVmxnet3, "e1000e": device.VirtualE1000e, "e1000": device.VirtualE1000}[model]
    nic = kind(key=-1, backing=backing_for(si, vm, network),
               connectable=device.VirtualDevice.ConnectInfo(startConnected=True, allowGuestControl=True,
                                                             connected=power_state(si, vm) == "poweredOn"))
    change_device(vm, config, "add", nic, lambda d: isinstance(d, kind) and same_network(d.backing, nic.backing))


def adapter_change(si, vm, selector, action, network):
    config = vm.config
    nic = selected(config, device.VirtualEthernetCard, selector)
    if action == "remove":
        return change_device(vm, config, "remove", nic, None)
    if action == "move":
        if not network:
            raise SessionError("Select a destination network.")
        nic.backing = backing_for(si, vm, network)
        return change_device(vm, config, "edit", nic, lambda d: same_network(d.backing, nic.backing))
    connected = action == "connect"
    running = power_state(si, vm) == "poweredOn"
    nic.connectable = copy(nic.connectable)
    nic.connectable.startConnected = connected
    nic.connectable.connected = running and connected
    change_device(vm, config, "edit", nic, lambda d: d.connectable.startConnected == connected
                  and (not running or d.connectable.connected == connected))
