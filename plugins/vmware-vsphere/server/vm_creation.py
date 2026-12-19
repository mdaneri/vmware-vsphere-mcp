"""Create a powered-off VM with a datastore-backed installer ISO."""
import posixpath
import re

from pyVim.task import WaitForTasks
from pyVmomi import vim

from backend import safe, session
from datastores import browse

device = vim.vm.device


def inventory_objects(si, container, kind):
    view = si.content.viewManager.CreateContainerView(container, [kind], True)
    try:
        return view.view
    finally:
        view.Destroy()


def select(si, selector, objects, label):
    safe(selector)
    if selector.startswith("/"):
        obj = si.content.searchIndex.FindByInventoryPath(selector)
        matches = [obj] if obj in objects else []
    else:
        matches = [obj for obj in objects if obj._moId == selector]
        if not matches:
            matches = [obj for obj in objects if obj.name == selector]
    if len(matches) != 1:
        raise ValueError(f"Select one {label} by exact inventory path or ID. Could not resolve {selector!r}.")
    return matches[0]


def vm_folder(si, selector):
    if selector.startswith("/"):
        folder = si.content.searchIndex.FindByInventoryPath(safe(selector))
    else:
        folders = inventory_objects(si, si.content.rootFolder, vim.Folder)
        folder = select(si, selector, [f for f in folders if "VirtualMachine" in f.childType], "VM folder")
    if not isinstance(folder, vim.Folder) or "VirtualMachine" not in folder.childType:
        raise ValueError(f"Select an existing VM folder. Could not resolve {selector!r}.")
    parent = folder.parent
    while isinstance(parent, vim.Folder):
        parent = parent.parent
    if not isinstance(parent, vim.Datacenter):
        raise ValueError(f"Could not find the datacenter for VM folder {selector!r}.")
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
            raise ValueError(f"Host {requested.name!r} cannot place this VM. It must be connected, out of maintenance, "
                             f"and have write access to disk datastore {disk_store.name!r}, "
                             f"read access to ISO datastore {iso_store.name!r}, and access to network {network.name!r}.")
        return requested
    if not compatible:
        raise ValueError(f"No host in the resource pool can access disk datastore {disk_store.name!r}, "
                         f"ISO datastore {iso_store.name!r}, and network {network.name!r}.")
    if len(compatible) == 1:
        return compatible[0]
    if len(compatible) != len(eligible):
        raise ValueError(f"ISO datastore {iso_store.name!r} is accessible to only some eligible hosts. "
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


def config_spec(vm_name, cpu, memory_mb, disk_gb, guest_id, disk_store, network, iso_backing):
    scsi = device.VirtualLsiLogicController(key=-100, busNumber=0, scsiCtlrUnitNumber=7, sharedBus="noSharing")
    disk = device.VirtualDisk(key=-101, controllerKey=scsi.key, unitNumber=0, capacityInKB=disk_gb * 1024 * 1024,
        backing=device.VirtualDisk.FlatVer2BackingInfo(fileName=f"[{disk_store.name}]", diskMode="persistent",
                                                       thinProvisioned=True))
    nic = device.VirtualE1000(key=-102, backing=network_backing(network),
        connectable=device.VirtualDevice.ConnectInfo(startConnected=True, allowGuestControl=True, connected=False))
    sata = device.VirtualAHCIController(key=-103, busNumber=0)
    cdrom = device.VirtualCdrom(key=-104, controllerKey=sata.key, unitNumber=0,
        backing=device.VirtualCdrom.IsoBackingInfo(fileName=iso_backing),
        connectable=device.VirtualDevice.ConnectInfo(startConnected=True, allowGuestControl=True, connected=False))
    changes = [
        device.VirtualDeviceSpec(operation="add", device=scsi),
        device.VirtualDeviceSpec(operation="add", device=disk, fileOperation="create"),
        device.VirtualDeviceSpec(operation="add", device=nic),
        device.VirtualDeviceSpec(operation="add", device=sata),
        device.VirtualDeviceSpec(operation="add", device=cdrom),
    ]
    return vim.vm.ConfigSpec(name=vm_name, guestId=guest_id, numCPUs=cpu, memoryMB=memory_mb,
                            files=vim.vm.FileInfo(vmPathName=f"[{disk_store.name}]"), deviceChange=changes)


def create_with_iso(vm_name, datastore, pool, folder, network, cpu, memory_mb, disk_gb, guest_id,
                    iso_datastore, iso_path, host):
    if (not iso_path.casefold().endswith(".iso") or iso_path.startswith("[") or re.match(r"^[A-Za-z]:", iso_path)
            or any(char in iso_path for char in "\\\x00\n\r")
            or any(part in {"", ".", ".."} for part in iso_path.split("/"))):
        raise ValueError("Use a datastore-relative .iso file path with forward slashes, such as images/linux.iso.")

    with session() as si:
        target_folder, dc = vm_folder(si, folder)
        pools = inventory_objects(si, dc.hostFolder, vim.ResourcePool)
        target_pool = select(si, pool, pools, "resource pool in the VM folder's datacenter")
        disk_store = select(si, datastore, dc.datastore, "disk datastore in the VM folder's datacenter")
        iso_store = select(si, iso_datastore, dc.datastore, "ISO datastore in the VM folder's datacenter")
        target_network = select(si, network, dc.network, "network in the VM folder's datacenter")
        hosts = target_pool.owner.host
        requested = select(si, host, hosts, "host in the selected resource pool") if host is not None else None
        target_host = placement_host(hosts, disk_store, iso_store, target_network, requested)

        backing = f"[{iso_store.name}] {iso_path}"
        entries = browse(si, iso_store, iso_store.name, posixpath.dirname(iso_path), recursive=False, extension=".iso")
        if not any(entry["path"] == iso_path for entry in entries):
            raise ValueError(f"Installer ISO {backing!r} was not found.")

        spec = config_spec(vm_name, cpu, memory_mb, disk_gb, guest_id, disk_store, target_network, backing)
        task = target_folder.CreateVM_Task(config=spec, pool=target_pool, host=target_host)
        results = []
        # Read task state without interpreting the simulator's managed method name.
        WaitForTasks([task], si=si, results=results)
        vm, = results
        config = vm.config
        for cdrom in config.hardware.device if config else ():
            if (isinstance(cdrom, device.VirtualCdrom) and isinstance(cdrom.backing, device.VirtualCdrom.IsoBackingInfo)
                    and cdrom.backing.fileName == backing and cdrom.connectable and cdrom.connectable.startConnected):
                return {"vm": vm.name, "vm_id": vm._moId, "iso_backing": cdrom.backing.fileName,
                        "start_connected": cdrom.connectable.startConnected}
        raise ValueError(f"VM {vm_name!r} ({vm._moId}) was created but the requested CD/DVD backing was not verified.")
