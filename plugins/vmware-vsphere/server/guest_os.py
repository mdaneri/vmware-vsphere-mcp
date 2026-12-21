"""Read guest OS choices for VM creation from a placement's environment browser."""
import asyncio

from mcp.types import ToolAnnotations
from pyVmomi import vim

from backend import mcp, safe, session
from sessions import SessionError, sdk


@sdk(read=True)
def _list_guest_ids(host, cluster, query):
    kind, selector, object_type = (
        ("host", host, vim.HostSystem) if host is not None
        else ("cluster", cluster, vim.ClusterComputeResource)
    )
    safe(selector)
    with session() as si:
        if selector.startswith("/"):
            placement = si.content.searchIndex.FindByInventoryPath(selector)
            if not isinstance(placement, object_type):
                raise SessionError(f"No {kind} found at inventory path {selector!r}.")
        else:
            placement = object_type(selector, si._stub)

        identity = {"kind": kind, "id": placement._GetMoId(), "name": placement.name}
        try:
            if host is not None:
                options = placement.parent.environmentBrowser.QueryConfigOption(host=placement)
            else:
                options = placement.environmentBrowser.QueryConfigOption()
        except AttributeError as exc:
            if exc.obj is vim.SharesInfo.Level and exc.name == "":
                raise SessionError("Invalid empty vim.SharesInfo.Level in vCenter response.") from None
            raise
        if options is None:
            raise SessionError(f"No default VM configuration options for {kind} {identity['name']!r}.")

        guests = [
            {"guest_id": guest.id, "display_name": guest.fullName}
            for guest in options.guestOSDescriptor
            if guest.supportedForCreate and (query in guest.id.casefold() or query in guest.fullName.casefold())
        ]
        return {"placement": identity, "guest_os": guests}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def vm_guest_ids(host: str | None = None, cluster: str | None = None, filter: str = "") -> dict:
    """List guest OS IDs for vm_create and their display names for one host or cluster.

    Specify exactly one host or cluster by absolute inventory path or managed object ID
    from inventory. Uses the selected placement's default VM configuration options.
    Filter optionally by a case-insensitive substring of the guest ID or display name.
    """
    if (host is None) == (cluster is None):
        raise SessionError("Specify exactly one host or cluster.")
    return await asyncio.to_thread(_list_guest_ids, host, cluster, filter.casefold())
