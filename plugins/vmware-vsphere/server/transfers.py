import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Awaitable, Callable
from uuid import uuid4

from backend import flags, mcp, name, run, safe

jobs = {}


def start(operation: str, work: Callable[[], Awaitable[str]]):
    for key, job in list(jobs.items()):
        if len(jobs) < 100:
            break
        if job["task"].done():
            del jobs[key]
    if len(jobs) >= 100:
        raise ValueError("All transfer slots are busy.")
    key = uuid4().hex
    record = {"operation": operation, "state": "running", "started": time.time()}

    async def execute():
        try:
            record["result"] = await work()
            record["state"] = "completed"
        except asyncio.CancelledError:
            record["state"] = "cancelled"
        except Exception as exc:
            record.update(state="failed", error=str(exc))

    record["task"] = asyncio.create_task(execute())
    jobs[key] = record
    return {"job_id": key, "state": "running"}


@mcp.tool()
async def job_status(job_id: str):
    """Read transfer state and final result or diagnostic for the current server session."""
    record = jobs[job_id]
    if record["task"].cancelled():
        record["state"] = "cancelled"
    return {k:v for k,v in record.items() if k != "task"}


@mcp.tool()
async def job_cancel(job_id: str):
    """Stop a local transfer worker. Check vCenter for tasks that already reached the server."""
    task = jobs[job_id]["task"]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return await job_status(job_id)


def ova_path(value: str, existing=True):
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != ".ova":
        raise ValueError("Specify an absolute .ova file path.")
    if existing and not path.is_file():
        raise ValueError("OVA does not exist.")
    return path


@mcp.tool()
async def ova_inspect(source: str):
    """Read the OVF deployment specification, including source networks and properties."""
    return await run("import.spec", str(ova_path(source)), local=True)


async def deploy(command, source, vm_name, datastore, pool, folder, networks, properties):
    with tempfile.TemporaryDirectory() as tmp:
        options = {"NetworkMapping":[{"Name":k, "Network":safe(v)} for k,v in networks.items()],
                   "PropertyMapping":[{"Key":k, "Value":v} for k,v in properties.items()], "PowerOn":False}
        path = Path(tmp) / "options.json"
        path.write_text(json.dumps(options), encoding="utf-8")
        placement = flags(ds=datastore, pool=pool, folder=folder)
        if command == "import.ova":
            return await run(command, *placement, "-options=" + str(path), "-name=" + name(vm_name), source)
        return await run(command, *placement, "-options=" + str(path), source, name(vm_name))


@mcp.tool()
async def ova_import(source: str, vm_name: str, datastore: str, pool: str, folder: str,
                     networks: dict[str,str], properties: dict[str,str] | None = None):
    """Start an OVA import. Map descriptor network names to destination port groups."""
    src = str(ova_path(source))
    return start("ova_import", lambda: deploy("import.ova", src, vm_name, datastore, pool, folder, networks, properties or {}))


@mcp.tool()
async def ova_export(vm: str, destination: str):
    """Export a VM as a single OVA file. Destination must be new; existing files are preserved."""
    target = ova_path(destination, existing=False)
    if target.exists() or not target.parent.is_dir():
        raise ValueError("Choose a new file in an existing directory.")

    async def work():
        with tempfile.TemporaryDirectory(prefix=".vsphere-", dir=target.parent) as tmp:
            out = Path(tmp)
            await run("export.ovf", *flags(vm=vm), "-sha=256", "-name=appliance", tmp)
            await run(str(Path(__file__).with_name("pack_ova.py")), tmp, binary=sys.executable, local=True)
            archive = out / "transfer.ova"
            if os.name == "nt":
                archive.rename(target)
            else:
                os.link(archive, target)
        return str(target)
    return start("ova_export", work)


@mcp.tool()
async def library_list(path: str | None = None):
    """List libraries, items in a library, or files in an item."""
    return await run("library.ls", *([safe(path).rstrip("/") + "/"] if path else []))


@mcp.tool()
async def library_upload(library: str, source: str, item: str):
    """Create an appliance item in a library from a local or network-share OVA."""
    src = str(ova_path(source))
    return start("library_upload", lambda: run("library.import", *flags(n=name(item)), name(library), src))


@mcp.tool()
async def library_capture(library: str, vm: str, item: str):
    """Capture a VM as an OVF item in the specified library."""
    return start("library_capture", lambda: run("library.clone", "-ovf", *flags(vm=vm), name(library), name(item)))


@mcp.tool()
async def library_deploy(item_path: str, vm_name: str, datastore: str, pool: str, folder: str,
                         networks: dict[str,str], properties: dict[str,str] | None = None):
    """Deploy an OVF library item by /library/item path with placement and network mappings."""
    return start("library_deploy", lambda: deploy("library.deploy", safe(item_path), vm_name, datastore,
                                                   pool, folder, networks, properties or {}))
