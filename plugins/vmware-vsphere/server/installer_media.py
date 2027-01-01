"""Receipt-scoped ISO files on a trusted vCenter /folder endpoint."""
import hashlib
import re
import secrets
import time
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPSConnection
from threading import Lock
from urllib.parse import quote, urlencode

from pyVmomi import vim

from backend import CREATE, MUTATE, READ_ONLY, endpoint, session, worker_tool
from datastores import browse
from guest_transfer import chunks, local_path, upload_source
from installer import Target, checked, inspect
from inventory import paths
from isolation import identity, require
from sessions import SessionError, sdk, transfer_tls, wait_task

MAX_BYTES = 16 * 1024**3
D = vim.vm.device
lock = Lock()
receipts = {}
attachments = {}
pending_deletes = set()


@dataclass(frozen=True)
class Store:
    vcenter_uuid: str
    datastore_id: str
    name: str
    url: str
    dc_id: str
    dc_path: str
    hosts: tuple


@dataclass(frozen=True)
class Media:
    store: Store
    path: str
    size: int
    sha256: str

    @property
    def backing(self):
        return f"[{self.store.name}] {self.path}"


def canonical(path):
    if (not path.endswith(".iso") or len(path) > 512 or any(
            not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. -]*", part) or part.endswith((" ", "."))
            for part in path.split("/"))):
        raise SessionError("Use an exact canonical datastore-relative .iso path.")
    return path


def locate(si, vcenter_uuid, datastore_id, write=True):
    require(identity(si.content)["vcenter_uuid"] == vcenter_uuid and re.fullmatch(r"datastore-[0-9]+", datastore_id))
    ds = vim.Datastore(datastore_id, si._stub)
    summary = ds.summary
    require(summary.accessible and summary.url and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. -]*", summary.name)
            and not summary.name.endswith((" ", ".")))
    dc = ds.parent
    while isinstance(dc, (vim.Folder, vim.StoragePod)):
        dc = dc.parent
    require(isinstance(dc, vim.Datacenter))
    same = [obj for obj in dc.datastore if obj.name.casefold() == summary.name.casefold()]
    require(same == [ds])
    _, dc_path = next(paths(si.content, {dc: {"name": dc.name, "parent": dc.parent}}))
    require(si.content.searchIndex.FindByInventoryPath(dc_path) == dc)
    mounts = ds.host
    hosts = tuple(sorted(m.key._moId for m in mounts))
    require(hosts and len(set(hosts)) == len(hosts))
    for m in mounts:
        require(m.mountInfo.mounted is not False and m.mountInfo.accessible is True
                and (not write or m.mountInfo.accessMode == "readWrite")
                and m.key.runtime.connectionState == "connected")
    return Store(vcenter_uuid, datastore_id, summary.name, summary.url, dc._moId, dc_path, hosts), ds, dc


def transfer(si, store, path, size, source=None, *, deadline=None):
    """No redirects, ambient proxies, alternate authorities or unbounded bodies."""
    server = endpoint()
    context, pin = transfer_tls()
    uri = "/folder/" + quote(canonical(path)) + "?" + urlencode({"dcPath": store.dc_path, "dsName": store.name})
    digest = hashlib.sha256()
    if deadline is None:
        deadline = time.monotonic() + 900
    require(time.monotonic() < deadline)
    require(0 < size <= MAX_BYTES)
    with closing(HTTPSConnection(server.hostname, server.port or 443, timeout=30, context=context)) as conn:
        conn.connect()
        require(not pin or conn.sock.getpeercert(binary_form=True) == pin)
        headers = {"Cookie": si._stub.cookie, "Accept-Encoding": "identity"}
        if source is not None:
            headers.update({"Content-Length": str(size), "If-None-Match": "*", "Content-Type": "application/octet-stream"})
            conn.request("PUT", uri, headers=headers)
            for block in chunks(source, size):
                require(time.monotonic() < deadline)
                digest.update(block)
                conn.send(block)
            require(not source.read(1))
            with conn.getresponse() as response:
                require(response.status in (200, 201, 204))
        else:
            conn.request("GET", uri, headers=headers)
            with conn.getresponse() as response:
                require(response.status == 200 and response.getheader("Content-Length") == str(size)
                        and not response.getheader("Transfer-Encoding") and not response.getheader("Content-Encoding"))
                for block in chunks(response, size):
                    require(time.monotonic() < deadline)
                    digest.update(block)
    return digest.hexdigest()


def readback(si, store, ds, path, *, deadline=None):
    folder = canonical(path).rpartition("/")[0]
    entries = browse(si, ds, store.name, folder, False, "")
    matches = [e for e in entries if e["path"].casefold() == path.casefold()]
    require(len(matches) == 1 and matches[0]["path"] == path and matches[0]["type"] == "file")
    size = matches[0]["size_bytes"]
    digest = transfer(si, store, path, size, deadline=deadline)
    return Media(store, path, size, digest)


def details(media):
    return dict(vcenter_uuid=media.store.vcenter_uuid, datastore_id=media.store.datastore_id,
                path=media.path, size_bytes=media.size, sha256=media.sha256)


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def installer_iso_verify(vcenter_uuid: str, datastore_id: str, path: str) -> dict:
    """Hash a selected datastore ISO without acquiring ownership."""
    with session() as si:
        store, ds, _ = locate(si, vcenter_uuid, datastore_id, False)
        return details(readback(si, store, ds, path))


@worker_tool(annotations=CREATE)
@sdk()
def installer_iso_stage(vcenter_uuid: str, datastore_id: str, source: str, sha256: str) -> dict:
    """Verify local bytes, reserve a new directory and verify the uploaded ISO. Retain the server-session receipt."""
    with lock, session() as si, upload_source(local_path(source)) as (file, size):
        require(0 < size <= MAX_BYTES and re.fullmatch("[a-f0-9]{64}", sha256))
        digest = hashlib.sha256()
        for block in chunks(file, size):
            digest.update(block)
        require(digest.hexdigest() == sha256 and not file.read(1))
        file.seek(0)
        store, ds, dc = locate(si, vcenter_uuid, datastore_id)
        require(ds.summary.freeSpace >= size)
        folder = "installer-" + secrets.token_hex(16)
        path = folder + "/installer.iso"
        media = Media(store, path, size, sha256)
        try:
            si.content.fileManager.MakeDirectory(name=f"[{store.name}] {folder}", datacenter=dc,
                                                 createParentDirectories=False)
            require(not browse(si, ds, store.name, folder, False, ""))
            require(transfer(si, store, path, size, file) == sha256)
            require(readback(si, store, ds, path) == media and locate(si, vcenter_uuid, datastore_id)[0] == store)
        except Exception:
            raise SessionError(f"Stage unverified. Inspect {datastore_id} at {path}. No ownership granted.") from None
        receipt = secrets.token_hex(24)
        receipts[receipt] = media
        return dict(details(media), receipt=receipt)


def owned(si, receipt, *, deadline=None):
    media = receipts.get(receipt)
    if not media or receipt in pending_deletes:
        raise SessionError("Unknown or expired staging receipt.")
    store, ds, dc = locate(si, media.store.vcenter_uuid, media.store.datastore_id)
    require(store == media.store and readback(si, store, ds, media.path, deadline=deadline) == media)
    return media, ds, dc


def drives(config, media, ds):
    result = []
    require(config and config.hardware.device)
    for device in config.hardware.device:
        if not isinstance(device, D.VirtualCdrom):
            continue
        backing = device.backing
        require(backing)
        if isinstance(backing, D.VirtualCdrom.IsoBackingInfo):
            require(backing.datastore and backing.fileName)
            if backing.datastore == ds or backing.fileName.startswith(f"[{media.store.name}]"):
                require(backing.datastore == ds and backing.fileName.startswith(f"[{media.store.name}] "))
                path = canonical(backing.fileName.split("] ", 1)[1])
                if path.casefold() == media.path.casefold():
                    require(path == media.path)
                    result.append(device)
    return result


def device_change(config, media, ds, attach, owned_key=None):
    matches = drives(config, media, ds)
    if not attach:
        require(len(matches) == 1 and matches[0].key == owned_key)
        return D.VirtualDeviceSpec(operation="remove", device=matches[0])
    require(not matches)
    key, unit = free_slot(config)
    drive = D.VirtualCdrom(key=-1, controllerKey=key, unitNumber=unit,
        backing=D.VirtualCdrom.IsoBackingInfo(fileName=media.backing, datastore=ds),
        connectable=D.VirtualDevice.ConnectInfo(startConnected=True, connected=False,
                                                allowGuestControl=False))
    return D.VirtualDeviceSpec(operation="add", device=drive)


def free_slot(config):
    devices = config.hardware.device
    occupied = {(d.controllerKey, d.unitNumber) for d in devices}
    for controller in devices:
        if isinstance(controller, (D.VirtualAHCIController, D.VirtualIDEController)):
            for unit in range(2 if isinstance(controller, D.VirtualIDEController) else 30):
                if (controller.key, unit) not in occupied:
                    return controller.key, unit
    raise SessionError("No free IDE or SATA slot. Existing drives were preserved.")


@worker_tool(annotations=MUTATE)
@sdk()
def installer_iso_change(receipt: str, expected: Target, attach: bool) -> dict:
    """Add a dedicated CD drive or remove the exact staged ISO drive on a powered-off VM."""
    with lock, session() as si:
        media, ds, _ = owned(si, receipt)
        require(expected.host_id in media.store.hosts)
        vm, config = checked(si, expected, "poweredOff")
        binding = (receipt, expected.vm_id, expected.instance_uuid, expected.bios_uuid)
        if attach:
            require(binding not in attachments)
        change = device_change(config, media, ds, attach, attachments.get(binding))
        spec = vim.vm.ConfigSpec(changeVersion=expected.change_version, deviceChange=[change])
        wait_task(vm.ReconfigVM_Task(spec=spec))
        try:
            _, config, current = inspect(si, expected.vm_id)
            require(current.change_version != expected.change_version
                    and current.model_copy(update={"change_version": expected.change_version}) == expected)
            found = drives(config, media, ds)
            require((len(found) == 1 and found[0].connectable.startConnected) if attach else not found)
        except Exception:
            raise SessionError("Media change completed but readback failed. Inspect VM devices before retrying.") from None
        if attach:
            attachments[binding] = found[0].key
        else:
            del attachments[binding]
        return dict(target=current.model_dump(), backing=media.backing if attach else None,
                    drive_key=found[0].key if attach else None)


def unused(ds, media):
    """Include disconnected devices, powered-off VMs, templates and historical snapshot configurations."""
    objects = set(ds.vm)
    mounts = ds.host
    require(tuple(sorted(m.key._moId for m in mounts)) == media.store.hosts)
    for mount in mounts:
        require(mount.key.runtime.connectionState == "connected")
        objects.update(mount.key.vm)
    versions = {}
    for vm in objects:
        require(vm.runtime.connectionState == "connected")
        config = vm.config
        require(config.changeVersion and not drives(config, media, ds))
        snapshots = vm.snapshot
        pending = list(snapshots.rootSnapshotList) if snapshots else []
        seen = set()
        while pending:
            node = pending.pop()
            require(node.snapshot not in seen and not drives(node.snapshot.config, media, ds))
            seen.add(node.snapshot)
            pending.extend(node.childSnapshotList)
        versions[vm._moId] = (config.changeVersion, seen)
    return versions


@worker_tool(annotations=MUTATE)
@sdk()
def installer_iso_release(receipt: str) -> dict:
    """Delete only the unchanged staged file after two agreeing attachment scans. Leave the directory intact."""
    with lock, session() as si:
        media = receipts.get(receipt)
        require(media and not any(binding[0] == receipt for binding in attachments))
        store, ds, dc = locate(si, media.store.vcenter_uuid, media.store.datastore_id)
        require(store == media.store)
        if receipt not in pending_deletes:
            before = unused(ds, media)
            require(before == unused(ds, media))
            owned(si, receipt)
            pending_deletes.add(receipt)
            try:
                wait_task(si.content.fileManager.DeleteDatastoreFile_Task(name=media.backing, datacenter=dc))
            except Exception:
                raise SessionError("Deletion outcome unknown. Inspect task and call release only to verify absence.") from None
        folder = media.path.rpartition("/")[0]
        entries = browse(si, ds, media.store.name, folder, False, "")
        if any(e["path"].casefold() == media.path.casefold() for e in entries):
            raise SessionError("Deletion unconfirmed. No resubmission. Inspect the task and file.")
        pending_deletes.remove(receipt)
        del receipts[receipt]
        return dict(details(media), released=True)
