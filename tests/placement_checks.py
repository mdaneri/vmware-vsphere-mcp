"""Placement checks for the disposable simulator and SDK mount fixtures."""
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pyVmomi import vim


def exercise_placement_fixtures(server):
    # Loading the server module must use only the fixture environment.
    fixture_env = dict(GOVC_URL="https://127.0.0.1:1/sdk", GOVC_USERNAME="fixture", GOVC_PASSWORD="fixture")
    with patch.dict(os.environ, fixture_env, clear=True), patch.object(sys, "path", [str(server), *sys.path]):
        from datastores import describe_datastore
        from networks import describe_host_placement

    check_mounts(describe_datastore)
    check_host_state(describe_host_placement)
    print("Placement SDK fixtures OK", flush=True)


def check_mounts(describe_datastore):
    host_mounts = [
        vim.Datastore.HostMount(
            key=vim.HostSystem("host-1"),
            mountInfo=vim.host.MountInfo(accessMode="readOnly", mounted=True, accessible=True),
        ),
        vim.Datastore.HostMount(
            key=vim.HostSystem("host-2"),
            mountInfo=vim.host.MountInfo(accessMode="readWrite", mounted=False, accessible=False),
        ),
        vim.Datastore.HostMount(
            key=vim.HostSystem("host-3"),
            mountInfo=vim.host.MountInfo(accessMode="readWrite"),
        ),
    ]
    summary = vim.Datastore.Summary(name="Files", type="NFS", accessible=True, capacity=8192, freeSpace=0)
    datastore = SimpleNamespace(_GetMoId=lambda: "datastore-1", summary=summary, host=host_mounts)
    result = describe_datastore(datastore)
    assert result["accessible"] is True and result["free_space_bytes"] == 0, result
    assert result["host_mounts"] == [
        {"host_id": "host-1", "mounted": True, "accessible": True, "access_mode": "readOnly"},
        {"host_id": "host-2", "mounted": False, "accessible": False, "access_mode": "readWrite"},
        {"host_id": "host-3", "mounted": True, "accessible": None, "access_mode": "readWrite"},
    ], result
    summary.accessible = False
    result = describe_datastore(datastore)
    assert result["accessible"] is False and result["capacity_bytes"] is None and result["free_space_bytes"] is None, result


def check_host_state(describe_host_placement):
    uplink = Mock(spec=vim.dvs.DistributedVirtualPortgroup)
    uplink.config = vim.dvs.DistributedVirtualPortgroup.ConfigInfo(uplink=True)
    runtime = vim.host.RuntimeInfo(connectionState="disconnected", inMaintenanceMode=True)
    host = SimpleNamespace(_GetMoId=lambda: "host-1", name="ESXi", runtime=runtime, network=[uplink])
    assert describe_host_placement(host) == {
        "id": "host-1", "name": "ESXi", "connection_state": "disconnected",
        "in_maintenance_mode": True, "networks": [],
    }


async def exercise_placement(client, call, listed):
    for name in ("datastore_info", "host_placement"):
        tool = next(tool for tool in listed if tool.name == name)
        assert tool.annotations.readOnlyHint is True

    async def inventory_ids(kind):
        inventory = await call("inventory", kind=kind)
        return {path: object_id for object_id, path in (line.split(maxsplit=1) for line in inventory.splitlines())}

    datastore_path = "/DC0/datastore/LocalDS_0"
    host_path = "/DC0/host/DC0_C0/DC0_C0_H0"
    datastore_id = (await inventory_ids("datastore"))[datastore_path]
    host_id = (await inventory_ids("host"))[host_path]
    network_ids = await inventory_ids("network")

    datastore = json.loads(await call("datastore_info", datastore=datastore_path))
    assert datastore == json.loads(await call("datastore_info", datastore=datastore_id)), datastore
    assert (datastore["id"], datastore["name"], datastore["type"]) == (datastore_id, "LocalDS_0", "OTHER"), datastore
    assert datastore["accessible"] is True and 0 <= datastore["free_space_bytes"] <= datastore["capacity_bytes"], datastore
    assert {"host_id": host_id, "mounted": True, "accessible": True, "access_mode": "readWrite"} in datastore["host_mounts"]

    host = json.loads(await call("host_placement", host=host_path))
    assert host == json.loads(await call("host_placement", host=host_id)), host
    assert (host["id"], host["name"]) == (host_id, "DC0_C0_H0"), host
    assert host["connection_state"] == "connected" and host["in_maintenance_mode"] is False, host
    networks = {net["id"]: (net["name"], net["type"]) for net in host["networks"]}
    # vcsim 0.56.2 includes this group in HostSystem.network and omits config.uplink.
    assert networks == {
        network_ids["/DC0/network/VM Network"]: ("VM Network", "Network"),
        network_ids["/DC0/network/DC0_DVPG0"]: ("DC0_DVPG0", "DistributedVirtualPortgroup"),
        network_ids["/DC0/network/DVS0-DVUplinks-8"]: ("DVS0-DVUplinks-8", "DistributedVirtualPortgroup"),
    }, host
    assert "/DC0/network/mcpDPG" in network_ids
    assert (await client.call_tool("host_placement", {"host": datastore_path})).isError
    assert (await client.call_tool("datastore_info", {"datastore": host_path})).isError
