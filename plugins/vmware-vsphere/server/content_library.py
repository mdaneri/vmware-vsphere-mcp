"""Content Library operations. A job owns its worker through reconciliation."""
import asyncio
import tarfile
import time
from pathlib import Path
from threading import Event, Lock
from urllib.parse import quote
from uuid import uuid4

from pyVmomi import vim

import backend
from backend import name
from sessions import SessionError, UnknownWrite, execute, sdk, current_config

# Keep this branch usable before the shared inventory resolver (#18) lands.
if Path(__file__).with_name("inventory.py").is_file():
    from inventory import resolve as shared_resolve

    def resolve_inventory(si, selector, cls):
        return shared_resolve(si.content, selector, cls)

else:
    from vm_creation import inventory_objects, select, vm_folder

    def resolve_inventory(si, selector, cls):
        if cls == vim.Folder:
            return vm_folder(si, selector)[0]
        root = si.content.rootFolder
        dc = current_config().datacenter
        if dc and cls != vim.Datacenter:
            root = resolve_inventory(si, dc, vim.Datacenter)
        return select(si, selector, inventory_objects(si, root, cls), cls.__name__)

LIB = "/content/library"
ITEM = LIB + "/item"
UPDATE = ITEM + "/update-session"
OVF = "/vcenter/ovf/library-item"
_busy = set()
_uncertain = set()
_lock = Lock()


def request(method, route, identifier=None, *, action=None, body=None, suffix="", query="", token=None):
    """Map the same operation to the current or legacy Automation binding."""
    def call():
        with backend.sessions.lease("rest") as client:
            key = quote(identifier, safe="") if identifier else ""
            data = body
            if client.legacy:
                path = "/rest/com/vmware" + route
                if suffix and route == ITEM:
                    path += "/file?library_item_id=" + key
                elif suffix and route == UPDATE:
                    path = "/rest/com/vmware" + ITEM + "/updatesession/file/id:" + key + "?~action=add"
                    data = {"file_spec": body}
                elif key:
                    path += "/id:" + key
                elif method == "POST" and route in (ITEM, UPDATE):
                    data = {"create_spec": body}
                if action:
                    path += "?~action=" + action
                if action == "deploy":
                    spec = dict(body["deployment_spec"])
                    spec["network_mappings"] = [dict(key=k, value=v) for k, v in spec["network_mappings"].items()]
                    spec["accept_all_EULA"] = spec.pop("accept_all_eula")
                    data = dict(body, deployment_spec=spec)
            else:
                path = "/api" + route + ("/" + key if key else "") + suffix
                if action:
                    path += "?action=" + action
            result = client.request(method, path + query, data, token=token)
            if method == "POST" and route in (ITEM, UPDATE) and not identifier:
                if not isinstance(result, str) or not result:
                    raise UnknownWrite()
            return result
    return execute(call, method == "GET")


def objects(parent=None):
    route = ITEM if parent else LIB
    query = "?library_id=" + quote(parent, safe="") if parent else ""
    for key in request("GET", route, query=query) or []:
        obj = request("GET", route, key)
        if parent and obj["library_id"] != parent:
            raise SessionError("Library item changed during lookup.")
        yield key, obj["name"]


def resolve(label, parent=None):
    name(label)
    matches = [key for key, value in objects(parent) if value == label]
    if len(matches) != 1:
        raise SessionError("Expected one exact library or item name.")
    return matches[0]


def parts(path):
    return [name(p) for p in path.strip("/").split("/")] if path and path.strip("/") else []


def run(operation, *args):
    # Pin the identity and trust configuration across reads, writes and cleanup.
    # Individual requests borrow again so expired clients can be replaced.
    with backend.sessions.transfer():
        try:
            return operation(*args)
        except SessionError:
            raise
        except Exception:
            raise SessionError("Content Library operation failed. Check the source and destination.") from None


def list_path(path):
    labels = parts(path)
    if len(labels) > 2:
        raise SessionError("Expected /library/item.")
    parent = None
    for label in labels:
        parent = resolve(label, parent)
    if len(labels) == 2:
        entries = [f["name"] for f in request("GET", ITEM, parent, suffix="/file") or []]
    else:
        entries = [value for _, value in objects(parent)]
    return "\n".join(sorted("/" + "/".join([*labels, value]) for value in entries)) or "Completed"


@sdk(read=True)
def inventory(operation):
    with backend.session() as si:
        def lookup(kind, selector):
            return resolve_inventory(si, selector, kind)
        return operation(si, lookup)


def placement(datastore, pool, folder, networks):
    def read(si, lookup):
        target = lookup(vim.Folder, folder)
        if "VirtualMachine" not in target.childType:
            raise SessionError("Select a VM folder.")
        configured = current_config().datacenter
        if configured:
            dc = target.parent
            while isinstance(dc, vim.Folder):
                dc = dc.parent
            if dc != lookup(vim.Datacenter, configured):
                raise SessionError("VM folder is outside the configured datacenter.")
        return ({"folder_id": target._moId, "resource_pool_id": lookup(vim.ResourcePool, pool)._moId},
                lookup(vim.Datastore, datastore)._moId,
                {k: lookup(vim.Network, v)._moId for k, v in networks.items()})
    return inventory(read)


def deployed(folder_id, label):
    def read(si, lookup):
        folder = vim.Folder(folder_id, si._stub)
        return [vm._moId for vm in folder.childEntity if isinstance(vm, vim.VirtualMachine) and vm.name == label]
    return inventory(read)


def check(stop):
    if stop.is_set():
        raise asyncio.CancelledError()


def create(stop, key, existing, operation):
    # Serialize the preflight and write for a destination, including across job types.
    key = (current_config().url.netloc, *key)
    with _lock:
        if key in _busy:
            raise SessionError("Another job is writing this destination.")
        _busy.add(key)
    try:
        if existing():
            with _lock:
                _uncertain.discard(key)
            raise SessionError("Destination already exists. Check prior jobs before retrying.")
        with _lock:
            if key in _uncertain:
                raise SessionError("Prior write outcome unknown. Verify in vCenter before restarting the server.")
        check(stop)
        try:
            return operation()
        except SessionError as exc:
            try:
                found = existing()
            except SessionError:
                found = None
            if found:
                raise SessionError(f"Destination found ({', '.join(found)}). Verify its contents before retrying.") from None
            if found is None or isinstance(exc, UnknownWrite):
                with _lock:
                    _uncertain.add(key)
                raise UnknownWrite() from None
            raise
    finally:
        with _lock:
            _busy.remove(key)


def new_item(stop, library, item, operation):
    parent = resolve(name(library))
    name(item)
    return create(stop, (ITEM, parent, item),
                  lambda: [key for key, label in objects(parent) if label == item],
                  lambda: operation(parent))


def capture(stop, library, item, vm):
    source = inventory(lambda si, lookup: lookup(vim.VirtualMachine, vm)._moId)

    def submit(parent):
        result = request("POST", OVF, token=str(uuid4()), body={
            "source": {"type": "VirtualMachine", "id": source},
            "target": {"library_id": parent}, "create_spec": {"name": item}})
        if not isinstance(result, dict) or "succeeded" not in result:
            raise UnknownWrite()
        if not result["succeeded"]:
            raise SessionError("OVF capture failed.")
        if not result.get("ovf_library_item_id"):
            raise UnknownWrite()
        return result["ovf_library_item_id"]
    return new_item(stop, library, item, submit)


def deploy(stop, path, label, datastore, pool, folder, networks, properties):
    labels = parts(path)
    if len(labels) != 2:
        raise SessionError("Expected /library/item.")
    item = resolve(labels[1], resolve(labels[0]))
    target, store, mappings = placement(datastore, pool, folder, networks)
    spec = {"name": name(label), "default_datastore_id": store, "network_mappings": mappings,
            "accept_all_eula": True}
    if properties:
        spec["additional_parameters"] = [{
            "@class": "com.vmware.vcenter.ovf.property_params", "type": "PropertyParams",
            "properties": [{"id": k, "value": v} for k, v in properties.items()]}]

    def submit():
        result = request("POST", OVF, item, action="deploy", token=str(uuid4()),
                         body={"target": target, "deployment_spec": spec})
        if not isinstance(result, dict) or "succeeded" not in result:
            raise UnknownWrite()
        if not result["succeeded"]:
            raise SessionError("OVF deployment failed.")
        if not (result.get("resource_id") or {}).get("id"):
            raise UnknownWrite()
        return result["resource_id"]["id"]

    return create(stop, (OVF, target["folder_id"], label),
                  lambda: deployed(target["folder_id"], label), submit)


def push(stop, session, member, stream):
    info = request("POST", UPDATE, session, suffix="/file",
                   body={"name": member.name, "source_type": "PUSH", "size": member.size})

    def chunks():
        keep_alive = time.monotonic() + 60
        while True:
            check(stop)
            block = stream.read(1024 * 1024)
            if not block:
                break
            if time.monotonic() >= keep_alive:
                request("POST", UPDATE, session, action="keep-alive", body={})
                keep_alive = time.monotonic() + 60
            yield block

    def transfer():
        with backend.sessions.lease("rest") as client:
            client.upload(info["upload_endpoint"]["uri"], chunks(), member.size)
    execute(transfer, False)


def abort(session, item):
    state = request("GET", UPDATE, session)["state"]
    if state == "ACTIVE":
        try:
            request("POST", UPDATE, session, action="cancel")
        except UnknownWrite:
            pass
        state = request("GET", UPDATE, session)["state"]
    if state == "DONE":
        return True
    if state not in ("CANCELED", "ERROR"):
        raise UnknownWrite()
    # Only remove the item whose create response we received, never a name match.
    request("DELETE", ITEM, item)
    return False


def update(stop, item, archive):
    try:
        session = request("POST", UPDATE, body={"library_item_id": item}, token=str(uuid4()))
    except SessionError:
        # A lost create response can leave a session even though no bytes were sent.
        ids = request("GET", UPDATE, query="?library_item_id=" + quote(item, safe="")) or []
        matches = [key for key in ids if request("GET", UPDATE, key)["library_item_id"] == item]
        if len(matches) == 1 and not abort(matches[0], item):
            raise SessionError("Upload session interrupted. Partial item removed.") from None
        raise
    try:
        for member in archive:
            check(stop)
            if member.isdir():
                continue
            if not member.isfile():
                raise SessionError("Expected regular OVA files.")
            name(member.name)
            with archive.extractfile(member) as stream:
                push(stop, session, member, stream)
        check(stop)
        request("POST", UPDATE, session, action="complete")
        return item
    except (Exception, asyncio.CancelledError) as exc:
        if abort(session, item):
            return item
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise SessionError("Upload failed. Update session ended and partial item removed.") from None


def upload(stop, library, item, source):
    with tarfile.open(source, "r|") as archive:
        first = archive.next()
        if not first or not first.isfile() or not first.name.lower().endswith(".ovf"):
            raise SessionError("Expected an OVA starting with an OVF descriptor.")

        def submit(parent):
            key = request("POST", ITEM, body={"library_id": parent, "name": item, "type": "ovf"},
                          token=str(uuid4()))
            return update(stop, key, archive)
        return new_item(stop, library, item, submit)


async def job(operation, *args):
    stop = Event()
    worker = asyncio.create_task(asyncio.to_thread(run, operation, stop, *args))
    while True:
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            if worker.done():
                return worker.result()
