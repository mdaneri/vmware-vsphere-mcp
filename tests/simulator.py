"""Run disposable end-to-end tests over MCP. Requires vcsim."""
import argparse
import asyncio
import datetime
import hashlib
import ssl
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from unittest.mock import patch

from pyVim.connect import SmartConnection
from pyVim.task import WaitForTask
from pyVmomi import vim
import ipaddress
import json
import os
import socket
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession, StdioServerParameters
from mcp.types import ElicitResult
from mcp.client.stdio import stdio_client

from vm_lifecycle_checks import exercise_vm_lifecycle
from console_capture import exercise_console_capture
from guest_os_checks import exercise_guest_os_fixture
from placement_checks import exercise_placement, exercise_placement_fixtures

ROOT = Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere"


def certificate(directory):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1)).not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(key, hashes.SHA256()))
    (directory / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))


async def compare_inventory(si, call):
    content = si.content
    about = json.loads(await call("connection_status"))["about"]
    assert about["build"] == content.about.build
    for kind, cls in (("vm", vim.VirtualMachine), ("host", vim.HostSystem), ("network", vim.Network),
                      ("datastore", vim.Datastore), ("pool", vim.ResourcePool), ("folder", vim.Folder),
                      ("switch", vim.DistributedVirtualSwitch), ("datacenter", vim.Datacenter),
                      ("cluster", vim.ClusterComputeResource)):
        view = content.viewManager.CreateContainerView(content.rootFolder, [cls], True)
        try:
            expected = {obj._moId for obj in view.view}
        finally:
            view.Destroy()
        if cls == vim.Folder:
            expected.add(content.rootFolder._moId)
        rows = (await call("inventory", kind=kind)).splitlines()
        assert {line.split()[0] for line in rows} == expected, kind
        for line in rows:
            oid, path = line.split(maxsplit=1)
            assert (content.rootFolder if path == "/" else content.searchIndex.FindByInventoryPath(path))._moId == oid, path
    host = "/DC0/host/DC0_H0/DC0_H0"
    rows = (await call("inventory", kind="vm", root=host)).splitlines()
    assert {row.split()[0] for row in rows} == {v._moId for v in content.searchIndex.FindByInventoryPath(host).vm}
    oid, path = rows[0].split(maxsplit=1)
    vm = vim.VirtualMachine(oid, si._stub)
    info = json.loads(await call("vm_info", vm=oid))["virtualMachines"][0]
    assert info["self"] == {"type": "VirtualMachine", "value": oid}
    assert info["name"] == vm.name and info["runtime"]["host"]["value"] == content.searchIndex.FindByInventoryPath(host)._moId
    assert info["config"]["hardware"]["numCPU"] == vm.config.hardware.numCPU
    devices = await call("vm_devices", vm=path)
    assert "VirtualDisk" in devices and "disk-" in devices


async def exercise_datastores(si, upload, call):
    primary = "/DC0/datastore/LocalDS_0"
    secondary = "/DC0/datastore/LocalDS_1"
    mkdir = si.content.fileManager.MakeDirectory
    dc = si.content.rootFolder.childEntity[0]
    mkdir("[LocalDS_0] Install Media/folder.iso", dc, True)
    mkdir("[LocalDS_1] Install Media", dc, True)
    upload("LocalDS_0", "Install Media/folder.iso/Linux.ISO")
    upload("LocalDS_0", "Install Media/notes.iso.txt")

    inventory = await call("inventory", kind="datastore")
    ids = {path: object_id for object_id, path in (line.split(maxsplit=1) for line in inventory.splitlines())}

    async def browse(datastores, **kwargs):
        return json.loads(await call("datastore_list", datastores=datastores, **kwargs))["datastores"]

    root, = await browse([primary])
    assert root["status"] == "ok", root
    assert {"datastore": "LocalDS_0", "path": "Install Media", "type": "directory"} in root["entries"], root

    shallow, = await browse([ids[primary]], folder="Install Media/")
    assert {entry["path"]: entry["type"] for entry in shallow["entries"]} == {
        "Install Media/folder.iso": "directory", "Install Media/notes.iso.txt": "file",
    }, shallow
    shallow_filtered, = await browse([primary], folder="Install Media", extension=".iso")
    assert shallow_filtered["status"] == "ok" and shallow_filtered["entries"] == [], shallow_filtered

    missing, matched, empty = await browse(
        ["/DC0/datastore/Missing", primary, secondary], folder="Install Media", recursive=True, extension=".iso",
    )
    assert missing["status"] == "error" and missing["error"], missing
    assert matched["status"] == "ok" and matched["entries"] == [{
        "datastore": "LocalDS_0", "path": "Install Media/folder.iso/Linux.ISO", "type": "file",
        "size_bytes": len(b"media fixture"),
    }], matched
    assert empty["status"] == "ok" and empty["entries"] == [], empty

    root_recursive, = await browse([primary], recursive=True, extension="ISO")
    assert root_recursive["entries"] == matched["entries"], root_recursive
    missing_folder, = await browse([secondary], folder="Missing Folder", recursive=True)
    assert missing_folder["datastore"] == "LocalDS_1", missing_folder
    assert missing_folder["status"] == "error" and "FileNotFound" in missing_folder["error"], missing_folder


async def exercise_iso_creation(si, upload, call, client, place):
    disk_store = "/DC0/datastore/LocalDS_0"
    iso_store = "/DC0/datastore/LocalDS_1"
    iso_path = "ISO Fixtures/Installer.ISO"
    si.content.fileManager.MakeDirectory("[LocalDS_1] ISO Fixtures", si.content.rootFolder.childEntity[0], True)
    upload("LocalDS_1", iso_path)
    host = "/DC0/host/DC0_C0/DC0_C0_H0"
    pool = place["pool"] + "/McpIsoPool"
    parent = si.content.searchIndex.FindByInventoryPath(place["pool"])
    allocation = vim.ResourceAllocationInfo(reservation=0, expandableReservation=True, limit=-1,
                                            shares=vim.SharesInfo(level="normal"))
    parent.CreateResourcePool("McpIsoPool", vim.ResourceConfigSpec(cpuAllocation=allocation, memoryAllocation=allocation))
    args = {**place, "datastore": disk_store, "pool": pool, "network": "VM Network", "vm_name": "McpIso",
            "iso_datastore": iso_store, "iso_path": iso_path, "host": host}

    for changes, error in [
        ({"iso_datastore": None}, "Supply both iso_datastore and iso_path"),
        ({"iso_path": "../Installer.ISO"}, "Use a datastore-relative .iso file path"),
        ({"iso_path": f"[LocalDS_1] {iso_path}"}, "Use a datastore-relative .iso file path"),
        ({"iso_path": "ISO Fixtures/missing.iso"}, "was not found"),
        ({"host": "/DC0/host/DC0_H0/DC0_H0"}, "host in the selected resource pool"),
    ]:
        result = await client.call_tool("vm_create", {**args, **changes})
        assert result.isError and error in result.content[0].text, result
    assert args["vm_name"] not in await call("inventory", kind="vm")

    result = json.loads(await call("vm_create", **args))
    info = json.loads(await call("vm_info", vm=args["vm_name"]))["virtualMachines"][0]
    assert result == {"vm": args["vm_name"], "vm_id": info["self"]["value"],
                      "iso_backing": f"[LocalDS_1] {iso_path}", "start_connected": True}, result
    hardware = info["config"]["hardware"]["device"]
    cdrom, = [dev for dev in hardware if dev.get("backing", {}).get("fileName") == result["iso_backing"]]
    assert cdrom["connectable"]["startConnected"] is True, cdrom
    disk, = [dev for dev in hardware if "capacityInKB" in dev]
    assert disk["backing"]["fileName"].startswith("[LocalDS_0] "), disk
    assert disk["capacityInKB"] == 16 * 1024 * 1024, disk
    assert any(dev.get("backing", {}).get("deviceName") == "VM Network" for dev in hardware), hardware
    assert info["runtime"]["powerState"] == "poweredOff", info["runtime"]
    host_id = (await call("inventory", kind="host", root=host)).split(maxsplit=1)[0]
    pool_id = (await call("inventory", kind="pool", root=pool)).split(maxsplit=1)[0]
    assert info["runtime"]["host"]["value"] == host_id
    assert info["resourcePool"]["value"] == pool_id
    await call("vm_delete", vm=args["vm_name"])

    shared = json.loads(await call("vm_create", **{**args, "vm_name": "McpIsoShared", "host": None,
                                                  "datastore": "LocalDS_1", "iso_datastore": "LocalDS_1"}))
    assert shared["iso_backing"] == result["iso_backing"], shared
    await call("vm_delete", vm=shared["vm"])


async def exercise_boot_order(si, client, call, vm):
    async def read(selector=vm):
        return json.loads(await call("vm_boot_order", vm=selector))

    async def reject(tool, message, **args):
        result = await client.call_tool(tool, args)
        assert result.isError and message in result.content[0].text, result

    async def change(action, **args):
        return json.loads(await call("vm_boot_order_change", vm=vm, action=action, **args))

    initial = await read()
    assert initial["uses_default"] and initial["boot_order"] == [], initial
    assert initial["power_state"] == "poweredOff", initial
    assert await read(f"VirtualMachine:{initial['vm_id']}") == initial
    await reject("vm_boot_order", "absolute inventory path", vm="/DC0/vm/missing")
    await reject("vm_boot_order", "single exact inventory selector", vm="/DC0/vm/*")
    await reject("vm_boot_order_change", "nonempty order", vm=vm, action="set", order=[])
    await reject("vm_boot_order_change", "Omit order", vm=vm, action="reset", order=[])
    await reject("vm_boot_order_change", "unavailable or unsupported", vm=vm, action="set", order=["disk:999999"])

    target = si.content.searchIndex.FindByInventoryPath(vm)
    spec = vim.vm.ConfigSpec(bootOptions=vim.vm.BootOptions(bootDelay=1250))
    if not any(device["selector"] == "cdrom" for device in initial["available_devices"]):
        await reject("vm_boot_order_change", "unavailable or unsupported", vm=vm, action="set", order=["cdrom"])
        ide = next(d for d in target.config.hardware.device if isinstance(d, vim.vm.device.VirtualIDEController))
        cd = vim.vm.device.VirtualCdrom(key=-1, controllerKey=ide.key, unitNumber=0,
                                        backing=vim.vm.device.VirtualCdrom.RemotePassthroughBackingInfo(deviceName=""))
        spec.deviceChange = [vim.vm.device.VirtualDeviceSpec(operation="add", device=cd)]
    WaitForTask(target.ReconfigVM_Task(spec=spec))

    devices = [device["selector"] for device in (await read())["available_devices"]]
    disk, = (selector for selector in devices if selector.startswith("disk:"))
    nic, = (selector for selector in devices if selector.startswith("ethernet:"))
    await reject("vm_boot_order_change", "only once", vm=vm, action="set", order=[disk, disk])
    order = ["cdrom", disk, nic]
    configured = await change("set", order=order)
    assert configured["boot_order"] == order and not configured["uses_default"], configured
    assert await read(initial["vm_id"]) == configured

    await call("vm_power", vm=vm, action="on")
    await reject("vm_boot_order_change", "poweredOn", vm=vm, action="set", order=[disk])
    await reject("vm_boot_order_change", "poweredOn", vm=vm, action="reset")
    still_running = await read()
    assert still_running["power_state"] == "poweredOn" and still_running["boot_order"] == order, still_running
    await call("vm_power", vm=vm, action="off")

    reset = await change("reset")
    assert reset["boot_order"] == [] and reset["uses_default"], reset
    assert reset["power_state"] == "poweredOff" and await read() == reset, reset
    options = json.loads(await call("vm_info", vm=vm))["virtualMachines"][0]["config"]["bootOptions"]
    assert options["bootDelay"] == 1250, options


async def exercise(si, upload, directory, env, server):
    guest_id = await exercise_guest_os_fixture()
    decision = "decline"
    async def approve_simulator(context, params):
        assert "127.0.0.1" in params.message and "SHA-256" in params.message
        if decision == "decline":
            return ElicitResult(action="decline")
        return ElicitResult(action="accept", content={"approve": True})

    if server:
        params = StdioServerParameters(command=sys.executable, args=[str(server)], env=env)
    else:
        entry = json.loads((ROOT / "mcp.json").read_text())["mcpServers"]["vmware-vsphere"]
        args = [arg.replace("${PLUGIN_ROOT}", str(ROOT)) for arg in entry["args"]]
        params = StdioServerParameters(command=entry["command"], args=args, env=env)
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer, elicitation_callback=approve_simulator) as client:
        await client.initialize()
        listed = (await client.list_tools()).tools
        # 0.1.2 (6e3ea8c), serialized using the locked MCP SDK.
        schemas = {tool.name: [tool.inputSchema, tool.outputSchema] for tool in listed}
        digest = hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest()
        assert len(listed) == 52 and digest == "2bcb68973e29c7b5a9298b15fcb69b878463daf13e5573c45133507d000dfd51", digest
        print("Discovered", len(listed), "tools", flush=True)
        datastore_tool = next(tool for tool in listed if tool.name == "datastore_list")
        assert datastore_tool.annotations.readOnlyHint is True
        guest_os_tool = next(tool for tool in listed if tool.name == "vm_guest_ids")
        assert guest_os_tool.annotations.readOnlyHint is True
        console_tool = next(tool for tool in listed if tool.name == "vm_console_screenshot")
        assert console_tool.annotations.readOnlyHint is True
        boot_order_tool = next(tool for tool in listed if tool.name == "vm_boot_order")
        assert boot_order_tool.annotations.readOnlyHint is True

        async def call(tool, **args):
            result = await client.call_tool(tool, args)
            value = result.content[0].text
            if result.isError:
                raise RuntimeError(f"{tool}: {value}")
            if tool != "job_status":
                print(tool, "OK", flush=True)
            return value

        async def transfer(tool, **args):
            record = json.loads(await call(tool, **args))
            async with asyncio.timeout(90):
                while True:
                    status = json.loads(await call("job_status", job_id=record["job_id"]))
                    if status["state"] != "running":
                        assert status["state"] == "completed", status
                        return status["result"]
                    await asyncio.sleep(.1)

        async def simulator_optional(tool, method, **args):
            try:
                return await call(tool, **args)
            except RuntimeError as exc:
                if "vmodl.fault.MethodNotFound" not in str(exc):
                    raise
                print("Simulator lacks", method, flush=True)

        assert (await client.call_tool("connection_status", {})).isError
        assert (await client.call_tool("datastore_list", {"datastores": ["/DC0/datastore/LocalDS_0"]})).isError
        assert not json.loads(await call("certificate_review"))["trusted"]
        assert (await client.call_tool("connection_status", {})).isError
        cluster_path = "/DC0/host/DC0_C0"
        assert (await client.call_tool("vm_guest_ids", {"cluster": cluster_path})).isError
        decision = "approve"
        assert json.loads(await call("certificate_review"))["trusted"]
        await compare_inventory(si, call)
        about = json.loads(await call("connection_status"))["about"]
        assert about["apiType"] == "VirtualCenter" and about["apiVersion"] == "9.0.0.0", about
        assert "/DC0" in await call("inventory", kind="datacenter")
        clusters = await call("inventory", kind="cluster")
        cluster_id = next(line.split()[0] for line in clusters.splitlines() if line.endswith(" " + cluster_path))
        hosts = await call("inventory", kind="host", root=cluster_path)
        host_id, host_path = hosts.splitlines()[0].split(maxsplit=1)
        for kind, selector, object_id, object_name in (
            ("cluster", cluster_id, cluster_id, "DC0_C0"),
            ("host", host_path, host_id, host_path.rsplit("/", 1)[-1]),
        ):
            try:
                result = json.loads(await call("vm_guest_ids", **{kind: selector}))
            except RuntimeError as exc:
                # vcsim serializes an empty SharesInfo.Level in its default config option.
                if "Invalid empty vim.SharesInfo.Level" not in str(exc):
                    raise
                print(f"Simulator {kind} config options could not be decoded; covered by SDK fixture", flush=True)
            else:
                assert result["placement"] == {"kind": kind, "id": object_id, "name": object_name}, result
        for invalid in ({}, {"host": host_path, "cluster": cluster_path}, {"host": cluster_path}):
            assert (await client.call_tool("vm_guest_ids", invalid)).isError, invalid
        assert (await client.call_tool("datastore_list", {
            "datastores": ["/DC0/datastore/LocalDS_0"], "folder": "../outside",
        })).isError
        await exercise_datastores(si, upload, call)
        place = dict(datastore="LocalDS_0", pool="/DC0/host/DC0_C0/Resources", folder="/DC0/vm")
        await exercise_iso_creation(si, upload, call, client, place)
        vm = "McpSmoke"
        assert await call("vm_create", vm_name=vm, network="VM Network", guest_id=guest_id, **place) == "Completed"
        original = json.loads(await call("vm_info", vm=vm))["virtualMachines"][0]
        assert original["runtime"]["powerState"] == "poweredOff", original["runtime"]
        await call("vm_reconfigure", vm=vm, cpu=3, memory_mb=3072)
        info = json.loads(await call("vm_info", vm=vm))["virtualMachines"][0]
        assert info["config"]["hardware"]["numCPU"] == 3
        assert info["config"]["guestId"] == guest_id
        vm_id = info["self"]["value"]
        await call("vm_reconfigure", vm="VirtualMachine:" + vm_id, new_name="Renamed VM")
        await call("vm_reconfigure", vm="/DC0/vm/Renamed VM", new_name=vm)
        guest = json.loads(await call("guest_status", vm_id=vm_id))
        assert guest["power_state"] == "poweredOff" and not guest["ready"], guest
        console_args = {"vm": f"/DC0/vm/{vm}"}
        powered_off = await client.call_tool("vm_console_screenshot", console_args)
        assert powered_off.isError and "must be powered on" in powered_off.content[0].text, powered_off
        for path in ("/DC0/vm/Missing", "/DC0/vm"):
            invalid_vm = await client.call_tool("vm_console_screenshot", {"vm": path})
            assert invalid_vm.isError and "No accessible VM" in invalid_vm.content[0].text, invalid_vm
        await call("vm_power", vm=vm, action="on")
        screenshot = await client.call_tool("vm_console_screenshot", console_args)
        if screenshot.isError:
            assert "did not provide a console screenshot" in screenshot.content[0].text, screenshot
            print("Simulator lacks /screen console images. MCP fixtures cover PNG and permission responses.", flush=True)
        else:
            assert screenshot.content[0].type == "image" and screenshot.content[0].mimeType == "image/png"
        guest = json.loads(await call("guest_status", vm_id=vm_id))
        assert guest["power_state"] == "poweredOn" and not guest["ready"] and "VMware Tools" in guest["error"], guest
        assert (await client.call_tool("guest_process_stop", {"vm_id": vm_id, "credential_ref": "fixture", "pid": 0})).isError
        await call("vm_power", vm=vm, action="off")
        await exercise_boot_order(si, client, call, f"/DC0/vm/{vm}")
        await call("snapshot_change", vm=vm, action="create", snapshot="s1")
        assert (await call("snapshots", vm=vm)).splitlines() == ["s1", "."]
        await call("snapshot_change", vm=vm, action="revert", snapshot="s1")
        await call("snapshot_change", vm=vm, action="remove", snapshot="s1")
        await call("vm_clone", vm=vm, clone_name="McpClone", **place)
        await call("vm_delete", vm="McpClone")
        await call("adapter_add", vm=vm, network="VM Network")
        devices = await call("vm_devices", vm=vm)
        nics = [line.split()[0] for line in devices.splitlines() if line.startswith("ethernet-")]
        assert len(nics) == 2
        for action in ("disconnect", "connect", "move"):
            await call("adapter_change", vm=vm, device=nics[-1], action=action, network="VM Network")
        await call("adapter_change", vm=vm, device=nics[0], action="remove")
        await call("adapter_change", vm=vm, device=nics[-1], action="connect")
        await call("disk_add", vm=vm, disk_path=vm+"/data", size_gb=1)
        disks = [line.split()[0] for line in (await call("vm_devices", vm=vm)).splitlines() if line.startswith("disk-")]
        await call("disk_expand", vm=vm, device=disks[-1], size_gb=2)
        shrink = await client.call_tool("disk_expand", dict(vm=vm, device=disks[-1], size_gb=1))
        assert shrink.isError and "larger" in shrink.content[0].text
        await call("disk_detach", vm=vm, device=disks[-1])
        assert disks[-1] not in await call("vm_devices", vm=vm)
        host = "/DC0/host/DC0_C0/DC0_C0_H0"
        async def standard_state():
            result = json.loads(await call("host_networks", host=host))
            switches = json.loads(result["switches"])["vswitch"]
            groups = json.loads(result["port_groups"])["portgroup"]
            return ({item["name"]: item for item in switches},
                    {item["spec"]["name"]: item["spec"] for item in groups})

        before = await standard_state()
        assert "Management Network" in before[1]
        for tool, args in [("standard_switch_create", dict(host=host, switch="invalid", mtu=9001)),
                           ("distributed_portgroup_edit", dict(group="invalid", vlan=4095))]:
            error = await client.call_tool(tool, args)
            assert error.isError and "validation" in error.content[0].text.lower()
        await call("standard_switch_create", host=host, switch="mcpStd")
        await call("standard_portgroup", host=host, switch="mcpStd", group="mcpPG", vlan=42, action="create")
        switches, groups = await standard_state()
        assert "mcpStd" in switches
        assert groups["mcpPG"]["vlanId"] == 42 and groups["mcpPG"]["vswitchName"] == "mcpStd"
        await simulator_optional("standard_portgroup", "UpdatePortGroup", host=host, group="mcpPG", vlan=43, action="edit")
        await call("standard_portgroup", host=host, group="mcpPG", action="remove")
        await call("standard_switch_remove", host=host, switch="mcpStd")
        assert await standard_state() == before
        await call("distributed_switch_create", switch="mcpDVS", mtu=1550)
        await call("distributed_switch_edit", switch="mcpDVS", mtu=1600)
        await call("distributed_portgroup_create", switch="mcpDVS", group="mcpDPG", vlan=42)
        await call("distributed_portgroup_edit", group="mcpDPG", vlan=43)
        find = si.content.searchIndex.FindByInventoryPath
        config = find("/DC0/network/mcpDVS").config
        # vcsim 0.56.2 accepts ReconfigureDvs but retains the creation MTU.
        assert config.maxMtu in (1550, 1600), config.maxMtu
        assert config.uplinkPortPolicy.uplinkPortName == ["Uplink 1", "Uplink 2"]
        group = find("/DC0/network/mcpDPG").config
        assert group.defaultPortConfig.vlan.vlanId == 43
        await exercise_placement(client, call, listed)
        ova = str(directory / "smoke.ova")
        try:
            await transfer("ova_export", vm=vm, destination=ova)
        except AssertionError as exc:
            if "does not implement: ExportVm" not in str(exc):
                raise
            print("Simulator lacks ExportVm; packing local OVF fixture for import tests.")
            staging = directory / "fixture"
            staging.mkdir()
            shutil.copyfile(Path(__file__).with_name("fixture.ovf"), staging / "fixture.ovf")
            subprocess.run([sys.executable, str(ROOT / "server/pack_ova.py"), str(staging)], check=True)
            (staging / "transfer.ova").rename(ova)
        spec = json.loads(await call("ova_inspect", source=ova))
        networks = {item["Name"]: "VM Network" for item in spec["NetworkMapping"]}
        await transfer("ova_import", source=ova, vm_name="McpImport", networks=networks, **place)
        await call("vm_info", vm="McpImport")
        sys.path.insert(0, str(ROOT / "server"))
        import backend
        from library_fixture import create_library
        with patch.dict(os.environ, dict(env, GOVC_TLS_CA_CERTS=str(directory / "cert.pem")), clear=True):
            try:
                create_library("McpLibrary", "/DC0/datastore/LocalDS_0")
            finally:
                backend.sessions.close()
        await transfer("library_upload", library="McpLibrary", item="upload", source=ova)
        assert "/McpLibrary" in await call("library_list")
        assert "/McpLibrary/upload" in await call("library_list", path="/McpLibrary")
        assert ".ovf" in await call("library_list", path="/McpLibrary/upload")
        await transfer("library_deploy", item_path="/McpLibrary/upload", vm_name="McpLibraryVM", networks=networks, **place)
        await call("vm_info", vm="McpLibraryVM")
        await transfer("library_capture", library="McpLibrary", vm=vm, item="capture")
        assert "capture" in await call("library_list", path="/McpLibrary")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vcsim", required=True)
    parser.add_argument("--server", type=Path, help="Override the normal plugin manifest entry point.")
    args = parser.parse_args()
    # Popen changes into the disposable directory before exec on POSIX.
    executable = shutil.which(args.vcsim)
    if not executable:
        parser.error("Cannot locate the vcsim executable")
    simulator = Path(executable).resolve()
    exercise_placement_fixtures(ROOT / "server")
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        certificate(directory)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        address = f"127.0.0.1:{port}"
        env = {k:v for k,v in os.environ.items() if not k.startswith(("GOVC_", "VCENTER_", "VSPHERE_"))}
        env.update(GOVC_URL="https://" + address + "/sdk", GOVC_USERNAME="user", GOVC_PASSWORD="pass",
                   VSPHERE_CONFIG_DIR=str(directory/"profile"), GOVC_DATACENTER="DC0")
        subprocess.run([sys.executable, str(Path(__file__).with_name("iso_placement.py"))], env=env, check=True)
        with subprocess.Popen([str(simulator), "-l", address, "-api-version", "9.0.0.0", "-ds", "2", "-tlscert", str(directory/"cert.pem"),
                               "-tlskey", str(directory/"key.pem")], cwd=directory,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as sim:
            try:
                for _ in range(100):
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            break
                    except OSError:
                        time.sleep(.1)
                context = ssl.create_default_context(cafile=str(directory / "cert.pem"))
                with SmartConnection(host="127.0.0.1", port=port, user="user", pwd="pass", sslContext=context) as si:
                    def upload(store, path):
                        query = urlencode(dict(dcPath="DC0", dsName=store))
                        url = f"https://{address}/folder/{quote(path)}?{query}"
                        req = Request(url, b"media fixture", {"Cookie": si._stub.cookie}, method="PUT")
                        with urlopen(req, context=context):
                            pass

                    asyncio.run(exercise(si, upload, directory, env, args.server))
                asyncio.run(exercise_console_capture())
                asyncio.run(exercise_vm_lifecycle())
            finally:
                sim.terminate()


if __name__ == "__main__":
    main()
