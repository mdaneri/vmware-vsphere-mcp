"""Run disposable end-to-end tests over MCP. Requires govc and vcsim."""
import argparse
import asyncio
import datetime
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

from console_capture import exercise_console_capture
from guest_os_checks import exercise_guest_os_fixture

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


async def exercise_datastores(directory, env, call):
    setup_env = {**env, "GOVC_TLS_CA_CERTS": str(directory / "cert.pem")}
    primary = "/DC0/datastore/LocalDS_0"
    secondary = "/DC0/datastore/LocalDS_1"

    def seed(command, datastore, *args):
        subprocess.run([env["VSPHERE_GOVC"], command, f"-ds={datastore}", *args], env=setup_env, check=True)

    fixture = directory / "media-fixture"
    fixture.write_bytes(b"media fixture")
    seed("datastore.mkdir", primary, "-p", "Install Media/folder.iso")
    seed("datastore.mkdir", secondary, "Install Media")
    seed("datastore.upload", primary, str(fixture), "Install Media/folder.iso/Linux.ISO")
    seed("datastore.upload", primary, str(fixture), "Install Media/notes.iso.txt")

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


async def exercise(directory, env, server):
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
        print("Discovered", len(listed), "tools", flush=True)
        datastore_tool = next(tool for tool in listed if tool.name == "datastore_list")
        assert datastore_tool.annotations.readOnlyHint is True
        guest_os_tool = next(tool for tool in listed if tool.name == "vm_guest_ids")
        assert guest_os_tool.annotations.readOnlyHint is True
        console_tool = next(tool for tool in listed if tool.name == "vm_console_screenshot")
        assert console_tool.annotations.readOnlyHint is True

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
                if f"does not implement: {method}" not in str(exc):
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
                if "type object 'vim.SharesInfo.Level' has no attribute ''" not in str(exc):
                    raise
                print(f"Simulator {kind} config options could not be decoded; covered by SDK fixture", flush=True)
            else:
                assert result["placement"] == {"kind": kind, "id": object_id, "name": object_name}, result
        for invalid in ({}, {"host": host_path, "cluster": cluster_path}, {"host": cluster_path}):
            assert (await client.call_tool("vm_guest_ids", invalid)).isError, invalid
        assert (await client.call_tool("datastore_list", {
            "datastores": ["/DC0/datastore/LocalDS_0"], "folder": "../outside",
        })).isError
        await exercise_datastores(directory, env, call)
        place = dict(datastore="LocalDS_0", pool="/DC0/host/DC0_C0/Resources", folder="/DC0/vm")
        vm = "McpSmoke"
        await call("vm_create", vm_name=vm, network="VM Network", guest_id=guest_id, **place)
        await call("vm_reconfigure", vm=vm, cpu=3, memory_mb=3072)
        info = json.loads(await call("vm_info", vm=vm))["virtualMachines"][0]
        assert info["config"]["hardware"]["numCPU"] == 3
        assert info["config"]["guestId"] == guest_id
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
        await call("vm_power", vm=vm, action="off")
        await call("snapshot_change", vm=vm, action="create", snapshot="s1")
        assert "s1" in await call("snapshots", vm=vm)
        await call("snapshot_change", vm=vm, action="revert", snapshot="s1")
        await call("snapshot_change", vm=vm, action="remove", snapshot="s1")
        await call("vm_clone", vm=vm, clone_name="McpClone", **place)
        await call("vm_delete", vm="McpClone")
        await call("adapter_add", vm=vm, network="VM Network")
        devices = await call("vm_devices", vm=vm)
        nics = [line.split()[0] for line in devices.splitlines() if line.startswith("ethernet-")]
        assert len(nics) == 2
        await call("adapter_change", vm=vm, device=nics[-1], action="remove")
        await call("disk_add", vm=vm, disk_path=vm+"/data", size_gb=1)
        disks = [line.split()[0] for line in (await call("vm_devices", vm=vm)).splitlines() if line.startswith("disk-")]
        await call("disk_expand", vm=vm, device=disks[-1], size_gb=2)
        await call("disk_detach", vm=vm, device=disks[-1])
        host = "/DC0/host/DC0_C0/DC0_C0_H0"
        await call("host_networks", host=host)
        await call("standard_switch_create", host=host, switch="mcpStd")
        await call("standard_portgroup", host=host, switch="mcpStd", group="mcpPG", vlan=42, action="create")
        await simulator_optional("standard_portgroup", "UpdatePortGroup", host=host, group="mcpPG", vlan=43, action="edit")
        await call("standard_portgroup", host=host, group="mcpPG", action="remove")
        await call("standard_switch_remove", host=host, switch="mcpStd")
        await call("distributed_switch_create", switch="mcpDVS")
        await call("distributed_switch_edit", switch="mcpDVS", mtu=1600)
        await call("distributed_portgroup_create", switch="mcpDVS", group="mcpDPG", vlan=42)
        await call("distributed_portgroup_edit", group="mcpDPG", vlan=43)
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
        setup_env = {**env, "GOVC_TLS_CA_CERTS":str(directory / "cert.pem")}
        subprocess.run([env["VSPHERE_GOVC"], "library.create", "-ds=LocalDS_0", "McpLibrary"], env=setup_env, check=True)
        await transfer("library_upload", library="McpLibrary", item="upload", source=ova)
        assert "upload" in await call("library_list", path="/McpLibrary")
        await transfer("library_deploy", item_path="/McpLibrary/upload", vm_name="McpLibraryVM", networks=networks, **place)
        await call("vm_info", vm="McpLibraryVM")
        await transfer("library_capture", library="McpLibrary", vm=vm, item="capture")
        assert "capture" in await call("library_list", path="/McpLibrary")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--govc", required=True)
    parser.add_argument("--vcsim", required=True)
    parser.add_argument("--server", type=Path, help="Override the normal plugin manifest entry point.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        certificate(directory)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        address = f"127.0.0.1:{port}"
        env = {k:v for k,v in os.environ.items() if not k.startswith("GOVC_")}
        env.update(GOVC_URL="https://" + address + "/sdk", GOVC_USERNAME="user", GOVC_PASSWORD="pass",
                   VSPHERE_CONFIG_DIR=str(directory/"profile"), GOVC_PERSIST_SESSION="false",
                   VSPHERE_GOVC=args.govc, GOVC_DATACENTER="DC0", GOVC_DATASTORE="LocalDS_0")
        with subprocess.Popen([args.vcsim, "-l", address, "-api-version", "9.0.0.0", "-ds", "2", "-tlscert", str(directory/"cert.pem"),
                               "-tlskey", str(directory/"key.pem")], cwd=directory,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as sim:
            try:
                for _ in range(100):
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            break
                    except OSError:
                        time.sleep(.1)
                asyncio.run(exercise(directory, env, args.server))
                asyncio.run(exercise_console_capture())
            finally:
                sim.terminate()


if __name__ == "__main__":
    main()
