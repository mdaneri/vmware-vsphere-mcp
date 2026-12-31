"""Prepared-template Linux customization. No remote spec writes or guest access."""
from dataclasses import dataclass
from functools import wraps
import hmac
import re
import secrets
import threading
import time

from pyVmomi import vim, VmomiSupport

from backend import CREATE, MUTATE, READ_ONLY, session, worker_tool
from inventory import collect
from isolation import adapter, identity, observe, require, unique, vm_identity
from sessions import SessionError, verified_scope
from vm_creation import inventory_objects, vm_folder

C = vim.vm.customization
D = vim.vm.device
GUEST = "ubuntu64Guest"
DOMAIN = "isolated.invalid"
KEY = secrets.token_bytes()
LOCK = threading.Lock()
plans = {}
deployments = {}


def guarded(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        try:
            with LOCK:
                return fn(*args, **kwargs)
        except Exception:
            # Even SDK fault names, managed object names and task details are untrusted.
            raise SessionError("Customization refused or unverifiable. Check scope, prerequisites and receipts.") from None
    return call


def digest(*parts):
    return hmac.digest(KEY, repr(parts).encode(), "sha256").hex()


def scope(si):
    content = si.content
    require(re.fullmatch(r"9\.[01](?:\.[0-9]+)*", content.about.apiVersion))
    return digest(verified_scope(), identity(content))


def public_identity(ident):
    # Never echo an opaque changeVersion or free-form SDK text.
    return dict(vm_id=ident["vm_id"], instance_uuid=ident["instance_uuid"],
                bios_uuid=ident["bios_uuid"], power=ident["power"])


def specification(hostname):
    return C.Specification(
        identity=C.LinuxPrep(hostName=C.FixedName(name=hostname), domain=DOMAIN),
        globalIPSettings=C.GlobalIPSettings(),
        nicSettingMap=[C.AdapterMapping(adapter=C.IPSettings(ip=C.DhcpIpGenerator()))])


def exact(actual, expected):
    """Compare every SDK field, including unset optional and dynamic fields."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, VmomiSupport.DataObject):
        return all(exact(getattr(actual, p.name), getattr(expected, p.name))
                   for p in expected._GetPropertyList())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(map(exact, actual, expected))
    return actual == expected


def catalog(si):
    manager = si.content.customizationSpecManager
    boundary = scope(si)
    rows = unique(manager.info, lambda i: i.name.casefold())
    return {digest(boundary, i.name, i.changeVersion): i for i in rows.values()
            if i.name and i.changeVersion}


@worker_tool(annotations=READ_ONLY)
@guarded
def customization_catalog() -> dict:
    """List opaque shared revisions with redacted OS family. No spec contents or names."""
    with session() as si:
        return dict(revisions=[dict(reference=k, linux=i.type == "Linux") for k, i in catalog(si).items()])


@dataclass(frozen=True)
class Request:
    template: str
    folder: str
    pool: str
    host: str
    datastore: str
    network: str
    hostname: str
    reference: str | None


@dataclass(frozen=True)
class Plan:
    request: Request
    boundary: str
    evidence: str
    source: str
    expires: float


@dataclass
class Deployment:
    plan: Plan
    task_id: str | None = None
    binding: tuple | None = None
    failed: bool = False


def machine(vm, host, network, store, template):
    config, runtime = vm.config, vm.runtime
    ident = vm_identity(vm, config, runtime)
    require(ident["power"] in ("poweredOn", "poweredOff") and all(
        re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value)
        for value in (config.uuid, config.instanceUuid)))
    require(config.template is template and runtime.host == host and config.guestId == GUEST
            and config.vAppConfig is None and not config.keyId and not vm.snapshot
            and list(vm.datastore) == [store] and list(vm.network) == [network])
    devices = unique(config.hardware.device, lambda d: d.key)
    cards = [d for d in devices.values() if isinstance(d, D.VirtualEthernetCard)]
    disks = [d for d in devices.values() if isinstance(d, D.VirtualDisk)]
    require(len(cards) == len(disks) == 1 and type(cards[0]) is D.VirtualVmxnet3)
    disk = disks[0].backing
    require(type(disk) is D.VirtualDisk.FlatVer2BackingInfo and disk.diskMode == "persistent"
            and not disk.parent and disk.datastore == store and disk.sharing in (None, "sharingNone"))
    for d in devices.values():
        require(d in cards or d in disks or type(d) in (
            D.VirtualPCIController, D.VirtualPS2Controller, D.VirtualSIOController,
            D.VirtualIDEController, D.VirtualAHCIController, D.ParaVirtualSCSIController,
            D.VirtualLsiLogicSASController, D.VirtualKeyboard, D.VirtualPointingDevice,
            D.VirtualVideoCard, D.VirtualVMCIDevice))
    nic = adapter(cards[0], {network: network.name})
    require(nic.get("network_id") == network._moId and not nic["connected"]
            and not nic["start_connected"] and not nic["guest_control"]
            and cards[0].addressType in ("generated", "assigned"))
    return ident, nic, config


def isolated(content, host, network, expected):
    evidence = observe(content, host, network._moId)
    switch = evidence["switch"]
    require(not any(switch[k] for k in ("bridge", "bridge_devices", "uplinks", "physical_keys"))
            and len(evidence["groups"]) == 1)
    group = evidence["groups"][network._moId]
    require(group["vm_ids"] == sorted(expected) and group["vlan"] == 0)
    for row in evidence["vmkernel"] + evidence["service_console"]:
        require(row.get("group") != group["name"])
    return evidence


def validate(si, r):
    content = si.content
    boundary = scope(si)
    manager = content.customizationSpecManager
    spec = specification(r.hostname)
    if r.reference is not None:
        info = catalog(si)[r.reference]
        item = manager.Get(name=info.name)
        require(info.type == "Linux" and item.info.name == info.name
                and item.info.changeVersion == info.changeVersion and item.info.type == info.type
                and exact(item.spec, spec))
    require(manager.IsGuestOsCustomizable(guestId=GUEST) is True)
    folder, dc = vm_folder(si, r.folder)
    require(folder._moId == r.folder)

    def resolve(kind, key):
        return unique(inventory_objects(si, dc, kind), lambda o: o._moId)[key]

    host = resolve(vim.HostSystem, r.host)
    store = resolve(vim.Datastore, r.datastore)
    pool = resolve(vim.ResourcePool, r.pool)
    network = resolve(vim.Network, r.network)
    require(type(network) is vim.Network and pool == host.parent.resourcePool
            and host.runtime.inMaintenanceMode is False and store in host.datastore
            and store.summary.accessible is True and store.summary.maintenanceMode == "normal")
    mount = unique(store.host, lambda m: m.key)[host].mountInfo
    require(mount.mounted is True and mount.accessible is True and mount.accessMode == "readWrite")
    vms = unique(inventory_objects(si, dc, vim.VirtualMachine), lambda v: v._moId)
    source = vms[r.template]
    ident, nic, config = machine(source, host, network, store, True)
    require(ident["power"] == "poweredOff" and not config.tools.pendingCustomization
            and config.tools.afterPowerOn is False
            and not any(opt.key.lower().startswith(("guestinfo.", "isolation.tools.deploypkg.disable"))
                        for opt in config.extraConfig)
            and config.tools.toolsInstallType == "guestToolsTypeOpenVMTools"
            and 12000 <= config.tools.toolsVersion < 2147483647)
    guest = source.guest
    require(guest.guestId == GUEST and guest.toolsVersionStatus2 in ("guestToolsCurrent", "guestToolsUnmanaged")
            and guest.toolsVersion == str(config.tools.toolsVersion))
    rows = collect(content, list(vms.values()), vim.VirtualMachine,
                   ["name", "guest.hostName", "config.instanceUuid", "config.uuid"])
    require(set(rows) == set(vms.values()))
    for vm, props in rows.items():
        require(props["name"] and props["name"].casefold() != r.hostname)
        other = props.get("guest.hostName")
        require(not other or other.split(".")[0].casefold() != r.hostname)
        if vm != source:
            require(props["config.instanceUuid"] and props["config.uuid"]
                    and props["config.instanceUuid"].lower() != config.instanceUuid.lower()
                    and props["config.uuid"].lower() != config.uuid.lower())
    source.CheckCustomizationSpec(spec=spec)
    topology = isolated(content, host, network, [r.template])
    observed = topology["groups"][r.network]["vms"][0]
    require(all(observed[k] == v for k, v in ident.items()) and observed["nics"] == [nic])
    evidence = digest(r, dc._moId, folder.parent._moId, host.parent._moId, ident, nic,
                      config.version, config.tools.toolsVersion, topology)
    location = vim.vm.RelocateSpec(host=host, pool=pool, datastore=store,
                                   diskMoveType="moveAllDiskBackingsAndDisallowSharing")
    clone = vim.vm.CloneSpec(location=location, template=False, powerOn=False, customization=spec)
    return boundary, evidence, ident, source, folder, clone


def prune():
    for key, plan in list(plans.items()):
        if plan.expires <= time.monotonic():
            del plans[key]


@worker_tool(annotations=CREATE)
@guarded
def customization_plan(template: str, folder: str, pool: str, host: str, datastore: str,
                       network: str, hostname: str, reference: str | None = None) -> dict:
    """Create a 120s local LinuxPrep spec and plan using exact IDs. Optionally require an identical shared revision."""
    r = Request(template, folder, pool, host, datastore, network, hostname, reference)
    for prefix, key in (("vm-", template), ("group-v", folder), ("resgroup-", pool),
                        ("host-", host), ("datastore-", datastore), ("network-", network)):
        require(re.fullmatch(prefix + "[0-9]+", key))
    require(re.fullmatch("[a-z][a-z0-9-]{0,13}[a-z0-9]", hostname)
            and (reference is None or re.fullmatch("[a-f0-9]{64}", reference)))
    prune()
    require(len(plans) < 64 and len(deployments) < 256)
    expires = time.monotonic() + 120
    with session() as si:
        boundary, evidence, ident, *_ = validate(si, r)
        require(time.monotonic() < expires)
        receipt = secrets.token_hex(24)
        vc = identity(si.content)
        require(re.fullmatch(r"[0-9a-fA-F-]{36}", vc["vcenter_uuid"]) and vc["build"].isdigit())
        plans[receipt] = Plan(r, boundary, evidence, digest(ident), expires)
        return dict(receipt=receipt, **r.__dict__, source=public_identity(ident), **vc,
                    fqdn=hostname + "." + DOMAIN, network_policy="disconnected-dhcp",
                    power_on=False, remaining_seconds=int(expires - time.monotonic()))


@worker_tool(annotations=MUTATE)
@guarded
def customization_release(receipt: str, authorize_release: bool) -> dict:
    """Discard only an explicitly authorized, unused local plan and its inline specification."""
    prune()
    require(authorize_release is True and receipt in plans)
    del plans[receipt]
    return dict(released=True)


@worker_tool(annotations=CREATE)
@guarded
def customization_deploy(receipt: str, hostname: str, authorize_prepared_clone: bool,
                         confirm_exclusive_inventory: bool) -> dict:
    """Require approval of the prepared Ubuntu template and exclusive change window. Submit once, powered off."""
    prune()
    require(authorize_prepared_clone is True and confirm_exclusive_inventory is True
            and receipt in plans and len(deployments) < 256)
    plan = plans[receipt]
    r = plan.request
    require(hostname == r.hostname and all(d.plan.request.hostname != hostname for d in deployments.values()))
    del plans[receipt]
    with session() as si:
        require(scope(si) == plan.boundary)
        boundary, evidence, _, source, folder, clone = validate(si, r)
        require((boundary, evidence) == (plan.boundary, plan.evidence)
                and digest(vm_identity(source, source.config, source.runtime)) == plan.source
                and scope(si) == plan.boundary and time.monotonic() < plan.expires)
        # Reserve before entering the write. A lost reply must never reopen this plan.
        deployment = deployments[receipt] = Deployment(plan)
        try:
            task = source.CloneVM_Task(folder=folder, name=hostname, spec=clone)
            require(re.fullmatch("task-[0-9]+", task._moId))
            deployment.task_id = task._moId
        except Exception:
            return dict(receipt=receipt, clone="uncertain", customization="unknown")
        return dict(receipt=receipt, clone="accepted", customization="pending")


def reconcile(si, deployment):
    r = deployment.plan.request
    require(scope(si) == deployment.plan.boundary)
    if deployment.failed:
        return dict(clone="failed", customization="unknown")
    if not deployment.binding:
        require(deployment.task_id)
        info = vim.Task(deployment.task_id, si._stub).info
        require(info.key == deployment.task_id and info.entity._moId == r.template)
        if info.state in ("queued", "running"):
            return dict(clone="pending", customization="pending")
        if info.state == "error":
            deployment.failed = True
            return dict(clone="failed", customization="unknown")
        require(info.state == "success" and info.completeTime and isinstance(info.result, vim.VirtualMachine))
        vm, completed = info.result, info.completeTime
    else:
        vm = vim.VirtualMachine(deployment.binding[0], si._stub)
        completed = deployment.binding[-1]
    require(vm._moId != r.template and re.fullmatch("vm-[0-9]+", vm._moId)
            and vm.name == r.hostname and vm.parent._moId == r.folder and vm.resourcePool._moId == r.pool)
    host = vim.HostSystem(r.host, si._stub)
    network = vim.Network(r.network, si._stub)
    store = vim.Datastore(r.datastore, si._stub)
    ident, nic, config = machine(vm, host, network, store, False)
    topology = isolated(si.content, host, network, [r.template, vm._moId])
    rows = unique(topology["groups"][r.network]["vms"], lambda v: v["vm_id"])
    source = rows[r.template]
    require(digest({k: source[k] for k in ident}) == deployment.plan.source
            and source["instance_uuid"].lower() != config.instanceUuid.lower()
            and source["bios_uuid"].lower() != config.uuid.lower()
            and source["nics"][0]["mac"].lower() != nic["mac"].lower()
            and all(rows[vm._moId][k] == v for k, v in ident.items())
            and rows[vm._moId]["nics"] == [nic])
    binding = (vm._moId, config.instanceUuid, config.uuid, nic["mac"], completed)
    if not deployment.binding:
        require(ident["power"] == "poweredOff" and config.tools.pendingCustomization)
        deployment.binding = binding
    require(deployment.binding == binding)
    result = dict(clone="completed", vm=public_identity(ident), customization="pending")
    guest = vm.guest
    status = guest.customizationInfo
    if not status or status.customizationStatus in ("TOOLSDEPLOYPKG_PENDING", "TOOLSDEPLOYPKG_RUNNING"):
        return result
    result["customization"] = "unknown"
    if status.startTime and status.startTime >= completed:
        if status.customizationStatus == "TOOLSDEPLOYPKG_FAILED":
            result["customization"] = "failed"
        elif (status.customizationStatus == "TOOLSDEPLOYPKG_SUCCEEDED" and not status.errorMsg
              and status.endTime and status.endTime >= status.startTime
              and guest.toolsRunningStatus == "guestToolsRunning" and guest.guestId == GUEST
              and guest.hostName in (r.hostname, r.hostname + "." + DOMAIN)
              and ident["power"] == "poweredOn" and not config.tools.pendingCustomization):
            result["customization"] = "succeeded"
    return result


@worker_tool(annotations=READ_ONLY)
@guarded
def customization_status(receipt: str) -> dict:
    """Poll once. Bind the powered-off result before separate power authorization. Never resubmit."""
    deployment = deployments[receipt]
    try:
        with session() as si:
            return reconcile(si, deployment)
    except Exception:
        return dict(clone="uncertain", customization="unknown")
