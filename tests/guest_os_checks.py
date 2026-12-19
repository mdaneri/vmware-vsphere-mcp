"""Exercise guest discovery with pyVmomi objects and a local SDK stub."""
import asyncio
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pyVmomi import vim


async def exercise_guest_os_fixture():
    server = Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"
    with patch.object(sys, "path", [str(server), *sys.path]), patch.dict("os.environ", {
        "GOVC_URL": "https://127.0.0.1:1/sdk", "GOVC_USERNAME": "fixture", "GOVC_PASSWORD": "fixture",
    }, clear=True):
        import guest_os

    rocky = vim.vm.GuestOsDescriptor(id="rockylinux_64Guest", fullName="Rocky Linux (64-bit)", supportedForCreate=True)
    ubuntu = vim.vm.GuestOsDescriptor(id="ubuntu64Guest", fullName="Ubuntu Linux (64 bit)", supportedForCreate=True)
    legacy = vim.vm.GuestOsDescriptor(id="ubuntuGuest", fullName="Ubuntu Linux", supportedForCreate=False)

    class Stub:
        def InvokeAccessor(self, obj, info):
            return properties[type(obj), obj._GetMoId(), info.name]

        def InvokeMethod(self, obj, info, args):
            if info.name == "FindByInventoryPath":
                return paths.get(args[0])
            assert info.name == "QueryConfigOption" and isinstance(obj, vim.EnvironmentBrowser)
            key, host = args
            assert key is None and (host is None or isinstance(host, vim.HostSystem))
            return options[obj._GetMoId(), host._GetMoId() if host is not None else None]

    stub = Stub()
    cluster = vim.ClusterComputeResource("domain-c7", stub)
    host = vim.HostSystem("host-11", stub)
    peer = vim.HostSystem("host-12", stub)
    browser = vim.EnvironmentBrowser("envbrowser-7", stub)
    properties = {
        (vim.ClusterComputeResource, "domain-c7", "name"): "Cluster",
        (vim.ClusterComputeResource, "domain-c7", "environmentBrowser"): browser,
        (vim.HostSystem, "host-11", "name"): "ESXi One",
        (vim.HostSystem, "host-11", "parent"): cluster,
        (vim.HostSystem, "host-12", "name"): "ESXi Two",
        (vim.HostSystem, "host-12", "parent"): cluster,
    }
    paths = {"/DC/host/Cluster/ESXi One": host, "/DC/host/Cluster": cluster}
    options = {
        ("envbrowser-7", "host-11"): vim.vm.ConfigOption(guestOSDescriptor=[rocky, ubuntu, legacy]),
        ("envbrowser-7", "host-12"): vim.vm.ConfigOption(guestOSDescriptor=[ubuntu]),
        ("envbrowser-7", None): vim.vm.ConfigOption(guestOSDescriptor=[ubuntu, legacy]),
    }
    service = SimpleNamespace(_stub=stub, content=SimpleNamespace(searchIndex=vim.SearchIndex("SearchIndex", stub)))
    with patch.object(guest_os, "session", return_value=nullcontext(service)):
        host_result = await guest_os.vm_guest_ids(host="/DC/host/Cluster/ESXi One", filter="rOcKY LiNuX")
        assert host_result == {
            "placement": {"kind": "host", "id": "host-11", "name": "ESXi One"},
            "guest_os": [{"guest_id": "rockylinux_64Guest", "display_name": "Rocky Linux (64-bit)"}],
        }, host_result
        assert await guest_os.vm_guest_ids(host="host-11", filter="_64gUeSt") == host_result
        assert (await guest_os.vm_guest_ids(host=peer._GetMoId(), filter="rocky"))["guest_os"] == []
        cluster_result = await guest_os.vm_guest_ids(cluster="/DC/host/Cluster")
        assert cluster_result == {
            "placement": {"kind": "cluster", "id": "domain-c7", "name": "Cluster"},
            "guest_os": [{"guest_id": "ubuntu64Guest", "display_name": "Ubuntu Linux (64 bit)"}],
        }, cluster_result
        assert await guest_os.vm_guest_ids(cluster="domain-c7", filter="UBUNTU") == cluster_result

    print("Guest OS SDK fixtures OK", flush=True)
    return host_result["guest_os"][0]["guest_id"]


if __name__ == "__main__":
    asyncio.run(exercise_guest_os_fixture())
