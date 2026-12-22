"""Inventory reads within a leased SOAP session."""
import base64
import datetime
import json
import re
from contextlib import suppress

from pyVmomi import VmomiSupport, vim, vmodl

from backend import safe, session
from sessions import SessionError, datacenter, sdk

PC = vmodl.query.PropertyCollector
KINDS = {
    "vm": vim.VirtualMachine, "host": vim.HostSystem, "network": vim.Network,
    "datastore": vim.Datastore, "pool": vim.ResourcePool, "folder": vim.Folder,
    "switch": vim.DistributedVirtualSwitch, "datacenter": vim.Datacenter,
    "cluster": vim.ClusterComputeResource,
}


def collect(content, objects, cls, fields, traversal=None):
    """Return property maps, consuming the continuation on the original collector."""
    collector = content.propertyCollector
    spec = PC.FilterSpec(
        objectSet=[PC.ObjectSpec(obj=obj, skip=bool(traversal),
                                 selectSet=[traversal] if traversal else []) for obj in objects],
        propSet=[PC.PropertySpec(type=cls, pathSet=fields, all=not fields)])
    page = collector.RetrievePropertiesEx(specSet=[spec], options=PC.RetrieveOptions(maxObjects=250))
    rows = {}
    token = None
    try:
        while page:
            token = page.token
            for row in page.objects:
                for missing in row.missingSet:
                    raise getattr(missing.fault, "fault", missing.fault)
                rows[row.obj] = {prop.name: prop.val for prop in row.propSet}
            if not token:
                break
            page = collector.ContinueRetrievePropertiesEx(token=token)
    finally:
        if token:
            with suppress(Exception):
                collector.CancelRetrievePropertiesEx(token=token)
    return rows


def descendants(content, root, cls, fields):
    view = content.viewManager.CreateContainerView(root, [cls], True)
    try:
        traversal = PC.TraversalSpec(name="members", type=vim.view.ContainerView, path="view", skip=False)
        return collect(content, [view], cls, fields, traversal)
    finally:
        view.Destroy()


def paths(content, rows):
    """Fetch missing ancestors one level at a time, shared across all rows."""
    nodes = dict(rows)
    root = content.rootFolder
    while parents := {v["parent"] for v in nodes.values() if v.get("parent")} - nodes.keys() - {root}:
        batch = collect(content, parents, vim.ManagedEntity, ["name", "parent"])
        if parents - batch.keys():
            raise SessionError("An inventory ancestor is unavailable.")
        nodes.update(batch)
    for obj in rows:
        parts = []
        seen = set()
        node = obj
        while node != root:
            if node in seen or node not in nodes or not nodes[node].get("name"):
                raise SessionError("Cannot determine the exact inventory path.")
            seen.add(node)
            parts.append(nodes[node]["name"])
            node = nodes[node].get("parent")
        yield obj, "/" + "/".join(reversed(parts))


def unique(matches):
    if len(matches) > 1:
        raise SessionError("Ambiguous inventory name. Select an exact path or managed object ID.")
    return next(iter(matches), None)


def configured_dc(content):
    dc = datacenter()
    if not dc:
        return None
    return resolve(content, "/" + dc.strip("/") if "/" in dc else dc, vim.Datacenter)


def resolve(content, selector, cls=vim.ManagedEntity):
    """Resolve an absolute path or ID globally, or a unique name in the configured DC."""
    safe(selector)
    if selector == "/":
        obj = content.rootFolder
    elif selector.startswith("/"):
        obj = content.searchIndex.FindByInventoryPath(selector)
    elif "/" in selector:
        center = configured_dc(content)
        if center:
            centers = collect(content, [center], vim.Datacenter, ["name", "parent"])
        else:
            centers = descendants(content, content.rootFolder, vim.Datacenter, ["name", "parent"])
        dc = unique([path for _, path in paths(content, centers)])
        if not dc:
            raise SessionError("Select an absolute inventory path.")
        folder = "vm/" if cls == vim.VirtualMachine and not selector.startswith("vm/") else ""
        obj = content.searchIndex.FindByInventoryPath("/" + dc.strip("/") + "/" + folder + selector)
    else:
        root = content.rootFolder
        prefix, sep, value = selector.partition(":")
        identifier = value if sep else selector
        # An ID returned by an unscoped inventory must work outside the default DC.
        by_id = bool(sep or re.fullmatch(r"[a-zA-Z]+-[a-zA-Z]*[0-9]+", selector))
        obj = None
        if by_id:
            lookup = vim.HostSystem if cls == vim.ManagedEntity and identifier.startswith("host-") else cls
            rows = descendants(content, root, lookup, ["name"])
            obj = unique([o for o in rows if o._moId == identifier and (not sep or o._wsdlName == prefix)])
        if obj is None:
            dc = configured_dc(content) if cls != vim.Datacenter else None
            rows = descendants(content, dc or root, cls, ["name"])
            obj = unique([o for o, props in rows.items() if props.get("name") == selector])
    if not isinstance(obj, cls):
        raise SessionError("Selected inventory object is unavailable or has the wrong type.")
    return obj


def host_vms(content, host, powered_on=False):
    """Read one host's VM summaries without fetching individual VM configurations."""
    traversal = PC.TraversalSpec(name="hostVMs", type=vim.HostSystem, path="vm", skip=False)
    rows = collect(content, [host], vim.VirtualMachine,
                   ["name", "parent", "runtime.powerState", "runtime.host"], traversal)
    return {vm: data for vm, data in rows.items() if data.get("runtime.host") in (None, host)
            and (not powered_on or data.get("runtime.powerState") == "poweredOn")}


@sdk(read=True)
def listing(kind, root):
    with session() as si:
        content = si.content
        target = resolve(content, root)
        cls = KINDS[kind]
        if kind == "vm" and isinstance(target, vim.HostSystem):
            rows = host_vms(content, target)
        elif isinstance(target, (vim.Folder, vim.Datacenter, vim.ComputeResource, vim.ResourcePool, vim.HostSystem)):
            rows = descendants(content, target, cls, ["name", "parent"])
        else:
            rows = {}
        if isinstance(target, cls):
            rows = {**collect(content, [target], cls, ["name", "parent"]), **rows}
        width = max((len(obj._moId) for obj in rows), default=0)
        return "\n".join(f"{obj._moId:<{width}}  {path}" for obj, path in paths(content, rows)) or "Completed"


def json_value(value):
    if isinstance(value, VmomiSupport.ManagedObject):
        return {"type": value._wsdlName, "value": value._moId}
    if isinstance(value, VmomiSupport.DataObject):
        return {field.name: item for field in value._GetPropertyList()
                if (item := getattr(value, field.name)) is not None and not (isinstance(item, list) and not item)}
    if isinstance(value, datetime.datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    if isinstance(value, type):
        return value.__name__
    return str(value)


@sdk(read=True)
def about():
    with session() as si:
        return json.dumps({"about": si.content.about}, default=json_value)


def device_name(device):
    unit = device.unitNumber or 0
    if isinstance(device, vim.vm.device.VirtualEthernetCard):
        return f"ethernet-sriov-{45-unit}" if 36 <= unit <= 45 else f"ethernet-{unit-7}"
    if isinstance(device, vim.vm.device.VirtualDisk):
        return f"disk-{device.controllerKey}-{unit}"
    name = device._wsdlName
    special = {"ParaVirtualSCSIController": "pvscsi", "VirtualLsiLogicSASController": "lsilogic-sas",
               "VirtualPrecisionClock": "clock"}
    match = re.fullmatch(r"(?:Virtual)?(?:Machine)?(\w+?)(?:Card|EthernetCard|Device|Controller)?", name)
    return f"{special.get(name, match[1].lower())}-{device.key}"


def vm_details(content, vm):
    # vm.info JSON exposes the entire selected VM, including optional top-level fields.
    try:
        return collect(content, [vm], vim.VirtualMachine, []).get(vm)
    except AttributeError as exc:
        # vcsim 0.56.2 emits invalid empty enums for both embedded RuntimeInfo objects.
        if "FaultToleranceState' has no attribute ''" not in str(exc):
            raise
    fields = [p.name for p in vim.VirtualMachine._GetPropertyList() if p.name not in ("runtime", "summary")]
    fields.extend("summary." + p.name for p in vim.vm.Summary._GetPropertyList()
                  if p.name not in ("runtime", "dynamicType", "dynamicProperty"))
    for prefix in ("runtime.", "summary.runtime."):
        fields.extend(prefix + name for name in (
            "host", "connectionState", "powerState", "toolsInstallerMounted", "bootTime",
            "numMksConnections", "onlineStandby", "consolidationNeeded"))
    props = collect(content, [vm], vim.VirtualMachine, fields).get(vm)
    if not props:
        return None
    result = {}
    for path, value in props.items():
        *ancestors, key = path.split(".")
        node = result
        for part in ancestors:
            node = node.setdefault(part, {})
        node[key] = value
    for runtime in (result["runtime"], result["summary"]["runtime"]):
        runtime.update(faultToleranceState="", recordReplayState="")
    return result


@sdk(read=True)
def inspect_vm(selector, devices=False):
    with session() as si:
        content = si.content
        vm = resolve(content, selector, vim.VirtualMachine)
        field = "config.hardware.device"
        props = collect(content, [vm], vim.VirtualMachine, [field]).get(vm) if devices else vm_details(content, vm)
        if not props:
            raise SessionError("Selected VM is unavailable.")
        if devices:
            lines = [(device_name(d), d._wsdlName, d.deviceInfo.summary or d.deviceInfo.label)
                     for d in props.get(field, [])]
            if not lines:
                return "Completed"
            left = max(len(row[0]) for row in lines)
            middle = max(len(row[1]) for row in lines)
            return "\n".join(f"{key:<{left}}  {kind:<{middle}}  {summary}" for key, kind, summary in lines)
        result = dict.fromkeys(p.name for p in vim.VirtualMachine._GetPropertyList())
        result.update({key: val for key, val in props.items() if not isinstance(val, list) or val})
        return json.dumps({"virtualMachines": [{"self": vm, **result}]}, default=json_value)
