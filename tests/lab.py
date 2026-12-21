"""Opt-in lab validation against explicitly selected placement. Creates and removes unique test resources."""
import argparse
import asyncio
import json
import sys
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import main as api
import networks
import transfers
from guest_checks import run_guest_checks
from backend import run


async def job(response):
    while True:
        status = await transfers.job_status(response["job_id"])
        if status["state"] != "running":
            if status["state"] != "completed":
                raise RuntimeError(status)
            return status["result"]
        await asyncio.sleep(1)


async def check(args):
    tag = "vsphere-mcp-" + uuid4().hex[:10]
    print("Lab resources use prefix", tag, flush=True)
    vm = tag + "-vm"
    std = tag + "-std"
    dvs = tag + "-dvs"
    pg = tag + "-pg"
    dist_pg = tag + "-dpg"
    folder = args.folder.rstrip("/") + "/" + tag
    place = dict(datastore=args.datastore, pool=args.pool, folder=folder)

    async def checked(label, work):
        result = await work
        print(label, "OK", flush=True)
        return result

    async def object_id(kind, selector):
        data = await run("find", "-i", "/", "-type", kind, "-name", selector)
        if len(data.splitlines()) != 1 or ":" not in data:
            raise ValueError("Expected one matching object: " + selector)
        return data.split(":", 1)[1].strip()

    async def destroy_network(kind, oid):
        await asyncio.to_thread(networks.distributed_network_remove, kind, oid)

    async with AsyncExitStack() as cleanup:
        await checked("Create test folder", run("folder.create", folder))
        # Remove the folder only after checking it contains no remaining children.
        async def empty_folder():
            contents = await run("ls", folder + "/")
            if contents != "Completed":
                raise RuntimeError("Test folder is not empty: " + folder)
            await run("object.destroy", folder)
        cleanup.push_async_callback(empty_folder)
        await checked("Standard switch", asyncio.to_thread(networks.standard_switch_create, args.host, std))
        cleanup.push_async_callback(asyncio.to_thread, networks.standard_switch_remove, args.host, std)
        await checked("Standard switch MTU", asyncio.to_thread(networks.standard_switch_edit, args.host_id, std, 1600))
        await checked("Standard port group", asyncio.to_thread(networks.standard_portgroup, args.host, pg, "create", std, 42))
        cleanup.push_async_callback(asyncio.to_thread, networks.standard_portgroup, args.host, pg, "remove")
        await checked("Standard VLAN", asyncio.to_thread(networks.standard_portgroup, args.host, pg, "edit", vlan=43))
        await checked("Distributed switch", asyncio.to_thread(networks.distributed_switch_create, dvs))
        dvs_id = await object_id("DistributedVirtualSwitch", dvs)
        cleanup.push_async_callback(destroy_network, "switch", dvs_id)
        await checked("Distributed MTU", asyncio.to_thread(networks.distributed_switch_edit, dvs, 1600))
        await checked("Host membership without physical uplinks", asyncio.to_thread(networks.distributed_switch_host, dvs_id, args.host_id, "add", []))
        cleanup.push_async_callback(asyncio.to_thread, networks.distributed_switch_host, dvs_id, args.host_id, "remove")
        await checked("Distributed port group", asyncio.to_thread(networks.distributed_portgroup_create, dvs, dist_pg, 42))
        group_id = await object_id("DistributedVirtualPortgroup", dist_pg)
        cleanup.push_async_callback(destroy_network, "portgroup", group_id)
        await checked("Distributed VLAN", asyncio.to_thread(networks.distributed_portgroup_edit, dist_pg, 43))
        await checked("Create VM", api.vm_create(vm, network=dist_pg, disk_gb=1, **place))
        vm_path = folder + "/" + vm
        cleanup.push_async_callback(api.vm_delete, vm_path)
        await checked("Hardware", api.vm_reconfigure(vm_path, cpu=1, memory_mb=512))
        await checked("Power on", api.vm_power(vm_path, "on"))
        await checked("Power off", api.vm_power(vm_path, "off"))
        await checked("Snapshot", api.snapshot_change(vm_path, "create", "before"))
        await checked("Revert", api.snapshot_change(vm_path, "revert", "before"))
        await checked("Remove snapshot", api.snapshot_change(vm_path, "remove", "before"))
        clone = tag + "-clone"
        await checked("Full clone", api.vm_clone(vm_path, clone, **place))
        cleanup.push_async_callback(api.vm_delete, folder + "/" + clone)
        if args.guest_ova:
            await run_guest_checks(args.guest_ova, tag, place, pg, dist_pg, job)
        with tempfile.TemporaryDirectory(dir=args.transfer_directory) as temp:
            ova = str(Path(temp) / "test.ova")
            await checked("OVA export", job(await transfers.ova_export(vm_path, ova)))
            spec = json.loads(await transfers.ova_inspect(ova))
            mappings = {row["Name"]:dist_pg for row in spec.get("NetworkMapping", [])}
            imported = tag + "-import"
            await checked("Reimport OVA", job(await transfers.ova_import(ova, imported, networks=mappings, **place)))
            cleanup.push_async_callback(api.vm_delete, folder + "/" + imported)
            await checked("Read imported VM", api.vm_info(folder + "/" + imported))
            await checked("Create test library", run("library.create", "-ds="+args.datastore, tag))
            cleanup.push_async_callback(run, "library.rm", tag)
            await checked("Library upload", job(await transfers.library_upload(tag, ova, "upload")))
            await checked("Library capture", job(await transfers.library_capture(tag, vm_path, "capture")))
            for item in ["upload", "capture"]:
                dest = tag + "-" + item
                await checked("Deploy library " + item, job(await transfers.library_deploy("/"+tag+"/"+item, dest, networks=mappings, **place)))
                cleanup.push_async_callback(api.vm_delete, folder + "/" + dest)
                await checked("Read " + dest, api.vm_info(folder + "/" + dest))
    print("Lab test resources removed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("host", "host-id", "folder", "pool", "datastore"):
        parser.add_argument("--"+arg, required=True)
    parser.add_argument("--guest-ova", help="Optional Ubuntu cloud OVA with VMware Tools and cloud-init.")
    parser.add_argument("--transfer-directory", help="Existing local directory or network share for the export round trip.")
    asyncio.run(check(parser.parse_args()))
