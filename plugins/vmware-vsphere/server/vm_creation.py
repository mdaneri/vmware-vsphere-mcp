"""Create a powered-off VM with an optional datastore-backed installer ISO."""
import posixpath
import re

from pyVmomi import vim

from backend import safe, session
from sessions import SessionError, sdk, verify_write
from datastores import browse
from guest_ops import properties
from installer_media import free_slot
from isolation import adapter, identity, vm_identity
from vm_tasks import complete

device = vim.vm.device


def power_state(si, vm):
    return properties(si, vm, "runtime.powerState")["runtime.powerState"]


def inventory_objects(si, container, kind):
    view = si.content.viewManager.CreateContainerView(container, [kind], True)
    try:
        return view.view
    finally:
        view.Destroy()


def select(si, selector, objects, label):
    selector = safe(selector)
    kind, _, object_id = selector.partition(":")
    if kind in {"ResourcePool", "Folder", "Datastore", "Network", "DistributedVirtualPortgroup",
                "HostSystem", "VirtualMachine", "Datacenter", "OpaqueNetwork"} and object_id:
        matches = [obj for obj in objects if obj._moId == object_id and obj._wsdlName == kind]
    elif selector.startswith("/"):
        obj = si.content.searchIndex.FindByInventoryPath(selector)
        matches = [obj] if obj in objects else []
    else:
        matches = [obj for obj in objects if obj._moId == selector]
        if not matches:
            matches = [obj for obj in objects if obj.name == selector]
    if len(matches) != 1:
        raise SessionError(f"Select one {label} by exact inventory path or ID. Could not resolve {selector!r}.")
    return matches[0]


def vm_folder(si, selector):
    if selector.startswith("/"):
        folder = si.content.searchIndex.FindByInventoryPath(safe(selector))
    else:
        folders = inventory_objects(si, si.content.rootFolder, vim.Folder)
        folder = select(si, selector, [f for f in folders if "VirtualMachine" in f.childType], "VM folder")
    if not isinstance(folder, vim.Folder) or "VirtualMachine" not in folder.childType:
        raise SessionError(f"Select an existing VM folder. Could not resolve {selector!r}.")
    parent = folder.parent
    while isinstance(parent, vim.Folder):
        parent = parent.parent
    if not isinstance(parent, vim.Datacenter):
        raise SessionError(f"Could not find the datacenter for VM folder {selector!r}.")
    return folder, parent


def datastore_hosts(datastore, writable=False):
    hosts = set()
    for mount in datastore.host:
        info = mount.mountInfo
        if info.mounted is False or info.accessible is False:
            continue
        if writable and info.accessMode == "readOnly":
            continue
        hosts.add(mount.key)
    return hosts


def placement_host(hosts, disk_store, iso_store, network, requested):
    disk_hosts = datastore_hosts(disk_store, writable=True)
    iso_hosts = datastore_hosts(iso_store)
    eligible = [host for host in hosts if host.runtime.connectionState == "connected"
                and not host.runtime.inMaintenanceMode and host in disk_hosts and network in host.network]
    compatible = [host for host in eligible if host in iso_hosts]
    if requested is not None:
        if requested not in compatible:
            raise SessionError(f"Host {requested.name!r} cannot place this VM. It must be connected, out of maintenance, "
                             f"and have write access to disk datastore {disk_store.name!r}, "
                             f"read access to ISO datastore {iso_store.name!r}, and access to network {network.name!r}.")
        return requested
    if not compatible:
        raise SessionError(f"No host in the resource pool can access disk datastore {disk_store.name!r}, "
                         f"ISO datastore {iso_store.name!r}, and network {network.name!r}.")
    if len(compatible) == 1:
        return compatible[0]
    if len(compatible) != len(eligible):
        raise SessionError(f"ISO datastore {iso_store.name!r} is accessible to only some eligible hosts. "
                         "Specify a compatible host in the selected resource pool.")
    return None


def network_backing(network):
    if isinstance(network, vim.dvs.DistributedVirtualPortgroup):
        port = vim.dvs.PortConnection(portgroupKey=network.key, switchUuid=network.config.distributedVirtualSwitch.uuid)
        return device.VirtualEthernetCard.DistributedVirtualPortBackingInfo(port=port)
    if isinstance(network, vim.OpaqueNetwork):
        return device.VirtualEthernetCard.OpaqueNetworkBackingInfo(
            opaqueNetworkId=network.summary.opaqueNetworkId, opaqueNetworkType=network.summary.opaqueNetworkType)
    return device.VirtualEthernetCard.NetworkBackingInfo(network=network, deviceName=network.name)


def config_spec(vm_name, cpu, memory_mb, disk_gb, guest_id, disk_store, network, iso_backing, firmware=None):
    scsi = device.VirtualLsiLogicController(key=-100, busNumber=0, scsiCtlrUnitNumber=7, sharedBus="noSharing")
    disk = device.VirtualDisk(key=-101, controllerKey=scsi.key, unitNumber=0, capacityInKB=disk_gb * 1024 * 1024,
        backing=device.VirtualDisk.FlatVer2BackingInfo(fileName=f"[{disk_store.name}]", diskMode="persistent",
                                                       thinProvisioned=True))
    nic = device.VirtualE1000(key=-102, backing=network_backing(network),
        connectable=device.VirtualDevice.ConnectInfo(startConnected=True, allowGuestControl=iso_backing is not None,
                                                     connected=False))
    changes = [
        device.VirtualDeviceSpec(operation="add", device=scsi),
        device.VirtualDeviceSpec(operation="add", device=disk, fileOperation="create"),
        device.VirtualDeviceSpec(operation="add", device=nic),
    ]
    if iso_backing is not None or firmware is not None:
        sata = device.VirtualAHCIController(key=-103, busNumber=0)
        changes.append(device.VirtualDeviceSpec(operation="add", device=sata))
    if iso_backing is not None:
        cdrom = device.VirtualCdrom(key=-104, controllerKey=sata.key, unitNumber=0,
            backing=device.VirtualCdrom.IsoBackingInfo(fileName=iso_backing),
            connectable=device.VirtualDevice.ConnectInfo(startConnected=True, allowGuestControl=True, connected=False))
        changes.append(device.VirtualDeviceSpec(operation="add", device=cdrom))
    return vim.vm.ConfigSpec(name=vm_name, guestId=guest_id, numCPUs=cpu, memoryMB=memory_mb,
                            firmware=firmware or (None if iso_backing else "bios"),
                            files=vim.vm.FileInfo(vmPathName=f"[{disk_store.name}]"), deviceChange=changes)


def placement_selector(value, kind):
    # A stale inventory ID must never resolve to a different object named like that ID.
    if re.fullmatch(r"[a-zA-Z]+-[a-zA-Z]*[0-9]+", value):
        return f"{kind}:{value}"
    return value


def check_placement(host, store, network, guest_id, firmware):
    mounts = [m.mountInfo for m in store.host if m.key == host]
    runtime = host.runtime
    if (runtime.connectionState != "connected" or runtime.inMaintenanceMode is not False
            or len(mounts) != 1 or mounts[0].mounted is not True or mounts[0].accessible is not True
            or mounts[0].accessMode != "readWrite" or type(network) is not vim.Network
            or network not in host.network or host not in network.host or not network.summary.accessible):
        raise SessionError("Require a connected host outside maintenance with writable storage and a standard network.")
    options = host.parent.environmentBrowser.QueryConfigOption(host=host)
    guests = [g for g in options.guestOSDescriptor if g.id == guest_id] if options else []
    if len(guests) != 1 or not guests[0].supportedForCreate or firmware not in guests[0].supportedFirmware:
        raise SessionError("Host does not confirm support for the selected guest and firmware.")


def staged_result(si, vm, config, host, pool, store, network, firmware):
    runtime = vm.runtime
    hardware = config.hardware
    disks = [d for d in hardware.device if isinstance(d, device.VirtualDisk)]
    nics = [d for d in hardware.device if isinstance(d, device.VirtualEthernetCard)]
    if (runtime.host != host or runtime.powerState != "poweredOff" or vm.resourcePool != pool
            or config.firmware != firmware or len(disks) != 1 or disks[0].backing.datastore != store
            or len(nics) != 1 or nics[0].backing.network != network or not nics[0].connectable.startConnected
            or any(isinstance(d, device.VirtualCdrom) for d in hardware.device)):
        raise SessionError("Unexpected placement, firmware or installer hardware.")
    controller, unit = free_slot(config)
    return dict(**identity(si.content), **vm_identity(vm, config, runtime), vm=vm.name,
                firmware=config.firmware, pool_id=vm.resourcePool._moId, guest_id=config.guestId,
                cpu=hardware.numCPU, memory_mb=hardware.memoryMB, nic=adapter(nics[0], {network: network.name}),
                disk_key=disks[0].key, disk_kb=disks[0].capacityInKB, datastore_id=disks[0].backing.datastore._moId,
                free_slot=dict(controller_key=controller, unit=unit))


@sdk()
def create_with_iso(vm_name, datastore, pool, folder, network, cpu, memory_mb, disk_gb, guest_id,
                    iso_datastore, iso_path, host, firmware=None, nested_virtualization=None):
    if iso_path is not None and (not iso_path.casefold().endswith(".iso") or iso_path.startswith("[") or re.match(r"^[A-Za-z]:", iso_path)
            or any(char in iso_path for char in "\\\x00\n\r")
            or any(part in {"", ".", ".."} for part in iso_path.split("/"))):
        raise SessionError("Use a datastore-relative .iso file path with forward slashes, such as images/linux.iso.")

    if host is not None and iso_path is None:
        folder = placement_selector(folder, "Folder")
        pool = placement_selector(pool, "ResourcePool")
        datastore = placement_selector(datastore, "Datastore")
        network = placement_selector(network, "Network")
        host = placement_selector(host, "HostSystem")

    with session() as si:
        target_folder, dc = vm_folder(si, folder)
        pools = inventory_objects(si, dc.hostFolder, vim.ResourcePool)
        target_pool = select(si, pool, pools, "resource pool in the VM folder's datacenter")
        disk_store = select(si, datastore, dc.datastore, "disk datastore in the VM folder's datacenter")
        target_network = select(si, network, dc.network, "network in the VM folder's datacenter")
        backing = target_host = None
        if iso_path is not None:
            iso_store = select(si, iso_datastore, dc.datastore, "ISO datastore in the VM folder's datacenter")
            hosts = target_pool.owner.host
            requested = select(si, host, hosts, "host in the selected resource pool") if host is not None else None
            target_host = placement_host(hosts, disk_store, iso_store, target_network, requested)

            backing = f"[{iso_store.name}] {iso_path}"
            entries = browse(si, iso_store, iso_store.name, posixpath.dirname(iso_path), recursive=False, extension=".iso")
            if not any(entry["path"] == iso_path for entry in entries):
                raise SessionError(f"Installer ISO {backing!r} was not found.")

        elif host is not None:
            target_host = select(si, host, target_pool.owner.host, "host in the selected resource pool")
            firmware = firmware or "bios"
            check_placement(target_host, disk_store, target_network, guest_id, firmware)

        spec = config_spec(vm_name, cpu, memory_mb, disk_gb, guest_id, disk_store, target_network, backing, firmware)
        spec.nestedHVEnabled = nested_virtualization
        task = target_folder.CreateVM_Task(config=spec, pool=target_pool, host=target_host)
        vm = complete(task)
        with verify_write("VM creation", vm._moId):
            config = vm.config
            if nested_virtualization is not None and config.nestedHVEnabled is not nested_virtualization:
                raise SessionError("Requested nested virtualization setting was not observed.")
            if not backing:
                if (power_state(si, vm) != "poweredOff" or vm.name != vm_name or config.guestId != guest_id
                        or config.hardware.numCPU != cpu or config.hardware.memoryMB != memory_mb
                        or not any(isinstance(d, device.VirtualDisk) and d.capacityInKB == disk_gb * 1024**2
                                   for d in config.hardware.device)
                        or not any(isinstance(d, device.VirtualE1000) for d in config.hardware.device)):
                    raise SessionError("Unexpected VM configuration.")
                if target_host is not None:
                    return staged_result(si, vm, config, target_host, target_pool, disk_store, target_network, firmware)
                return "Completed"
            for cdrom in config.hardware.device if config else ():
                if (isinstance(cdrom, device.VirtualCdrom) and isinstance(cdrom.backing, device.VirtualCdrom.IsoBackingInfo)
                        and cdrom.backing.fileName == backing and cdrom.connectable and cdrom.connectable.startConnected):
                    return {"vm": vm.name, "vm_id": vm._moId, "iso_backing": cdrom.backing.fileName,
                            "start_connected": cdrom.connectable.startConnected}
        raise SessionError(f"VM {vm_name!r} ({vm._moId}) was created but the requested CD/DVD backing was not verified.")
