"""vCenter-issued HTTP NFC leases. No redirects, ambient credentials or URL diagnostics."""
import hashlib
import os
import ssl
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

from pyVmomi import vim, vmodl

from backend import name, session
from guest_ops import properties as read_properties
from ova_archive import package
from pack_ova import pack
from sessions import SessionError, endpoint, sdk
from vm_creation import inventory_objects, select, vm_folder

CHUNK = 1024 * 1024


class Cancelled(SessionError):
    pass


def check(stop):
    if stop.is_set():
        raise Cancelled("Transfer cancelled.")


class Progress:
    def __init__(self, lease, stop, info):
        self.lease = lease
        self.stop = stop
        self.total = max(1, info.totalDiskCapacityInKB * 1024)
        self.sent = 0
        self.interval = max(0.5, min(10, (info.leaseTimeout or 30) / 3))
        self.finished = Event()
        self.failed = False

    def heartbeat(self):
        while not self.finished.wait(self.interval):
            try:
                self.lease.Progress(min(99, self.sent * 100 // self.total))
            except Exception:
                self.failed = True
                return

    def check(self):
        if self.failed:
            raise SessionError("NFC lease expired or progress update failed.")
        check(self.stop)


@contextmanager
def active(lease, stop):
    """Abort only our own lease. Never retry a submission or delete by VM name."""
    completing = False
    try:
        deadline = time.monotonic() + 300
        while lease.state == "initializing":
            if time.monotonic() >= deadline:
                raise SessionError("Timed out waiting for NFC lease.")
            stop.wait(.25)
            check(stop)
        check(stop)
        if lease.state != "ready":
            raise SessionError("NFC lease expired or failed to initialize.")
        info = lease.info
        progress = Progress(lease, stop, info)
        lease.Progress(0)
        thread = Thread(target=progress.heartbeat)
        thread.start()
        try:
            yield info, progress
        finally:
            progress.finished.set()
            thread.join()
        progress.check()
        if lease.state != "ready":
            raise SessionError("NFC lease expired during transfer.")
        lease.Progress(100)
        progress.check()
        completing = True
        lease.Complete()
    except Exception:
        try:
            state = lease.state
            if state == "done" and completing:
                return
            if state in ("ready", "initializing"):
                lease.Abort()
            elif state != "error":
                raise RuntimeError
        except Exception:
            raise SessionError("NFC lease outcome unknown. Check vCenter before retrying.") from None
        raise


@contextmanager
def connection(device):
    url = urlsplit(device.url)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.fragment
            or not url.path or any(ord(c) < 32 for c in device.url)):
        raise SessionError("Invalid HTTPS NFC endpoint.")
    host = endpoint().hostname if url.hostname == "*" else url.hostname
    # The authenticated SOAP lease identifies the ESXi certificate, which may
    # have a different issuer and name than the vCenter service certificate.
    certificate = device.sslCertificate
    pin = (device.sslThumbprint or "").replace(":", "").lower()
    algorithm = {40: "sha1", 64: "sha256", 128: "sha512"}.get(len(pin))
    if not certificate and not algorithm:
        raise SessionError("Missing NFC certificate pin.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    client = HTTPSConnection(host, url.port or 443, context=context, timeout=60)
    try:
        client.connect()
        der = client.sock.getpeercert(binary_form=True)
        if certificate:
            valid = der == ssl.PEM_cert_to_DER_cert(certificate)
        else:
            valid = hashlib.new(algorithm, der).hexdigest() == pin
        if not valid:
            raise SessionError("NFC certificate mismatch.")
        yield client, url.path + ("?" + url.query if url.query else "")
    except (HTTPException, OSError):
        raise SessionError("NFC transfer interrupted. Check connectivity and local storage.") from None
    finally:
        client.close()


def upload(device, item, parsed, key, progress):
    member = parsed.members[key]
    digest = parsed.hasher(key)
    progress.check()
    with connection(device) as (client, path), parsed.archive.extractfile(member) as stream:
        client.putrequest("PUT" if item.create else "POST", path)
        client.putheader("Content-Length", str(member.size))
        client.putheader("Content-Type", "application/octet-stream" if item.create else "application/x-vnd.vmware-streamVmdk")
        client.endheaders()
        while chunk := stream.read(CHUNK):
            progress.check()
            digest.update(chunk)
            client.send(chunk)
            progress.sent += len(chunk)
        with client.getresponse() as response:
            if response.status not in (200, 201, 204):
                raise SessionError("NFC upload rejected.")
        parsed.verify(key, digest)


def download(device, destination, progress):
    digests = {algo: hashlib.new(algo) for algo in ("sha1", "sha256", "sha512")}
    size = 0
    with connection(device) as (client, path), destination.open("xb") as stream:
        client.request("GET", path)
        with client.getresponse() as response:
            if response.status != 200:
                raise SessionError("NFC download rejected.")
            expected = response.length
            while chunk := response.read(CHUNK):
                progress.check()
                for digest in digests.values():
                    digest.update(chunk)
                stream.write(chunk)
                size += len(chunk)
            if not size or (expected is not None and expected != size):
                raise SessionError("Incomplete NFC download.")
    return size, {algo: digest.hexdigest() for algo, digest in digests.items()}


@sdk()
def import_ova(stop, source, vm_name, datastore, pool, folder, networks, properties):
    with package(source) as parsed:
        spec = parsed.spec
        if set(networks) != {row["Name"] for row in spec.get("NetworkMapping", [])}:
            raise SessionError("Map each OVF network exactly once.")
        if properties.keys() - {row["Key"] for row in spec.get("PropertyMapping", [])}:
            raise SessionError("Unknown or non-configurable OVF property.")
        check(stop)
        with session() as si:
            target, dc = vm_folder(si, folder)
            resource = select(si, pool, inventory_objects(si, dc.hostFolder, vim.ResourcePool), "resource pool")
            store = select(si, datastore, dc.datastore, "datastore")
            params = vim.OvfManager.CreateImportSpecParams(
                entityName=name(vm_name), deploymentOption=spec.get("Deployment", ""),
                networkMapping=[vim.OvfManager.NetworkMapping(name=k, network=select(si, v, dc.network, "network"))
                                for k, v in networks.items()],
                propertyMapping=[vim.KeyValue(key=k, value=v) for k, v in properties.items()])
            result = si.content.ovfManager.CreateImportSpec(parsed.xml, resource, store, params)
            if result.error or not result.importSpec:
                raise SessionError("vCenter rejected the OVF specification or mappings.")
            items = [(item, parsed.resolve(item.path)) for item in result.fileItem]
            if any(key not in parsed.files or item.chunkSize or item.compressionMethod for item, key in items):
                raise SessionError("Unsupported or undeclared OVF payload.")
            check(stop)
            with active(resource.ImportVApp(result.importSpec, target), stop) as (info, progress):
                progress.total = max(1, sum(parsed.members[key].size for _, key in items))
                for item, key in items:
                    matches = [d for d in info.deviceUrl if d.importKey == item.deviceId]
                    if len(matches) != 1:
                        raise SessionError("Missing or ambiguous NFC device mapping.")
                    upload(matches[0], item, parsed, key, progress)
            return vm_name


def export_files(si, vm, root, stop):
    try:
        lease = vm.ExportVm()
    except vmodl.fault.MethodNotFound:
        raise SessionError("Server does not implement: ExportVm") from None
    with active(lease, stop) as (info, progress):
        files, checksums, hashes = [], [], {}
        for index, device in enumerate(info.deviceUrl):
            progress.check()
            suffix = ".vmdk" if device.disk else Path(urlsplit(device.url).path).suffix.lower()
            if suffix not in (".vmdk", ".nvram", ".iso", ".flp"):
                suffix = ".bin"
            filename = f"appliance-{index + 1}{suffix}"
            size, hashes[device.key] = download(device, root / filename, progress)
            files.append(vim.OvfManager.OvfFile(deviceId=device.key, path=filename, size=size))
            checksums.append(f"SHA256({filename})= {hashes[device.key]['sha256']}")
        manifest = {entry.key: entry for entry in lease.GetManifest()}
        for file in files:
            entry = manifest.get(file.deviceId)
            if not entry or entry.size != file.size:
                raise SessionError("Missing NFC manifest entry or size mismatch.")
            algorithm = (entry.checksumType or "sha1").lower().replace("-", "")
            checksum = entry.checksum or entry.sha1
            if checksum and hashes[file.deviceId].get(algorithm) != checksum.lower():
                raise SessionError("NFC manifest checksum mismatch.")
            if entry.disk:
                file.capacity = entry.capacity
                file.populatedSize = entry.populatedSize
        params = vim.OvfManager.CreateDescriptorParams(ovfFiles=files, name="appliance")
        result = si.content.ovfManager.CreateDescriptor(vm, params)
        if result.error or not result.ovfDescriptor:
            raise SessionError("vCenter could not generate an OVF descriptor.")
        data = result.ovfDescriptor.encode()
        (root / "appliance.ovf").write_bytes(data)
        checksums.insert(0, f"SHA256(appliance.ovf)= {hashlib.sha256(data).hexdigest()}")
        (root / "appliance.mf").write_bytes(("\n".join(checksums) + "\n").encode())


@sdk()
def export_ova(stop, selector, target):
    with tempfile.TemporaryDirectory(prefix=".vsphere-", dir=target.parent) as tmp:
        root = Path(tmp)
        with session() as si:
            root_folder = si.content.rootFolder
            if dc := os.getenv("GOVC_DATACENTER"):
                centers = inventory_objects(si, root_folder, vim.Datacenter)
                root_folder = select(si, dc, centers, "datacenter").vmFolder
            objects = inventory_objects(si, root_folder, vim.VirtualMachine)
            vm = select(si, selector.removeprefix("VirtualMachine:"), objects, "VM")
            if read_properties(si, vm, "runtime.powerState").get("runtime.powerState") != "poweredOff":
                raise SessionError("Power off the VM before exporting it.")
            check(stop)
            export_files(si, vm, root, stop)
        pack(root, lambda: check(stop))
        archive = root / "transfer.ova"
        check(stop)
        try:
            if os.name == "nt":
                archive.rename(target)
            else:
                os.link(archive, target)
        except FileExistsError:
            raise SessionError("Destination already exists.") from None
    return str(target)
