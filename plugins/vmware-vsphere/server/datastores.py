"""Read datastore placement and file metadata."""
import asyncio
import posixpath
import re
from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import Field
from pyVmomi import vim, vmodl

from backend import mcp, session, worker_tool
from sessions import SessionError, sdk, wait_task


def relative_folder(folder):
    if (folder.startswith(("/", "[")) or re.match(r"^[A-Za-z]:", folder)
            or any(char in folder for char in "\\\x00\r\n") or ".." in folder.split("/")):
        raise SessionError("Use a datastore-relative folder with forward slashes, such as images/linux.")
    normalized = posixpath.normpath(folder)
    return "" if normalized == "." else normalized


def resolve_datastore(si, selector):
    if selector.startswith("/"):
        datastore = si.content.searchIndex.FindByInventoryPath(selector)
        if isinstance(datastore, vim.Datastore):
            return datastore
    elif re.fullmatch(r"[A-Za-z0-9_-]+", selector):
        return vim.Datastore(selector, si._stub)
    raise SessionError("Select an existing datastore by its absolute inventory path or Datastore ID from inventory.")


def describe_datastore(datastore):
    summary = datastore.summary
    return {
        "id": datastore._GetMoId(),
        "name": summary.name,
        "type": summary.type,
        "accessible": summary.accessible,
        "capacity_bytes": summary.capacity if summary.accessible else None,
        "free_space_bytes": summary.freeSpace if summary.accessible else None,
        "host_mounts": [
            {
                "host_id": mount.key._GetMoId(),
                # The vSphere API defaults an omitted mounted flag to true.
                "mounted": mount.mountInfo.mounted is not False,
                "accessible": mount.mountInfo.accessible,
                "access_mode": mount.mountInfo.accessMode,
            }
            for mount in datastore.host
        ],
    }


@worker_tool(annotations=ToolAnnotations(readOnlyHint=True))
@sdk(read=True)
def datastore_info(datastore: str) -> dict:
    """Read capacity, free space and accessibility, including mount and access mode per host.

    Use an absolute datastore inventory path or a Datastore ID from inventory.
    Capacity and free space are in bytes and are null if the datastore is inaccessible.
    A null host accessibility value means that vSphere did not report it.
    """
    with session() as si:
        return describe_datastore(resolve_datastore(si, datastore))


def browse(si, datastore, name, folder, recursive, extension):
    prefix = f"[{name}]"
    datastore_path = f"{prefix} {folder}" if folder else prefix
    spec = vim.host.DatastoreBrowser.SearchSpec(
        details=vim.host.DatastoreBrowser.FileInfo.Details(fileType=True, fileSize=True),
        matchPattern=["*"],
    )
    browser = datastore.browser
    search = browser.SearchDatastoreSubFolders_Task if recursive else browser.SearchDatastore_Task
    task = search(datastorePath=datastore_path, searchSpec=spec)
    wait_task(task)
    result = task.info.result
    folders = (result or []) if recursive else [result]
    entries = []
    for found in folders:
        if found.datastore is not None and found.datastore != datastore:
            raise SessionError("vCenter returned results for a different datastore.")
        parent = found.folderPath or datastore_path
        if parent.startswith(prefix):
            parent = parent.removeprefix(prefix).removeprefix(" ")
        parent = parent.strip("/")
        for item in found.file:
            is_directory = isinstance(item, vim.host.DatastoreBrowser.FolderInfo)
            if extension and (is_directory or not item.path.casefold().endswith(extension)):
                continue
            entry = {"datastore": name, "path": posixpath.join(parent, item.path),
                     "type": "directory" if is_directory else "file"}
            if not is_directory and item.fileSize is not None:
                entry["size_bytes"] = item.fileSize
            entries.append(entry)
    return sorted(entries, key=lambda entry: entry["path"])


@sdk(read=True)
def search_datastores(datastores, folder, recursive, extension):
    results = []
    with session() as si:
        for selector in datastores:
            name = None
            try:
                datastore = resolve_datastore(si, selector)
                name = datastore.name
                entries = browse(si, datastore, name, folder, recursive, extension)
            except vim.fault.NotAuthenticated:
                raise
            except (vmodl.MethodFault, SessionError) as exc:
                if isinstance(exc, vmodl.MethodFault):
                    error = type(exc).__name__.rsplit(".", 1)[-1]
                else:
                    error = str(exc)
                results.append({"selector": selector, "datastore": name, "status": "error", "error": error})
            else:
                results.append({"selector": selector, "datastore": name, "status": "ok", "entries": entries})
    return results


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def datastore_list(
    datastores: Annotated[list[str], Field(min_length=1)],
    folder: str = "",
    recursive: bool = False,
    extension: str | None = None,
) -> dict:
    """List files and directories in selected datastores without downloading file contents.

    Use absolute datastore inventory paths or datastore IDs from inventory. Omit folder
    to start at the root. An extension such as .iso matches files case-insensitively.
    Each datastore has an independent status. An OK result may have zero entries.
    """
    folder = relative_folder(folder)
    if extension is not None:
        extension = extension.strip().removeprefix(".").casefold()
        if not extension or any(char in extension for char in "/\\*?[]\x00\r\n"):
            raise SessionError("Supply a file extension such as .iso.")
        extension = "." + extension

    results = await asyncio.to_thread(search_datastores, datastores, folder, recursive, extension)
    return {"datastores": results}
