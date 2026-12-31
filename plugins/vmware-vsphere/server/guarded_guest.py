"""Public async client for the plugin's stdio MCP interface."""
import os
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

GUEST_TOOLS = frozenset({"guest_default_status", "guest_default_bind", "guest_default_release",
                         "guest_status", "guest_process_list", "guest_process_start", "guest_process_stop",
                         "guest_file_list", "guest_file_upload", "guest_file_download"})


@asynccontextmanager
async def connect():
    """Launch the packaged server with its normal local profile and MCP client environment."""
    launch = Path(__file__).with_name("launch.cjs")
    env = {k: os.environ[k] for k in ("VSPHERE_CONFIG_DIR", "VSPHERE_GUEST_OP_CLI",
                                       "VSPHERE_GUEST_SDK_ENVIRONMENT_ID", "VSPHERE_GUEST_SDK_TOKEN_FILE",
                                       "APPDATA", "LOCALAPPDATA", "XDG_RUNTIME_DIR",
                                       "DBUS_SESSION_BUS_ADDRESS") if k in os.environ}
    params = StdioServerParameters(command="node", args=[str(launch.resolve())], env=env)
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as client:
            await client.initialize()
            yield client


async def evidence(client, host_id, network_id):
    result = await client.call_tool("standard_network_evidence", {"host_id": host_id, "network_id": network_id})
    row = result.structuredContent
    if (result.isError or not row or row.get("host_id") != host_id or row.get("network_id") != network_id
            or not row.get("observed_at")):
        raise RuntimeError("Fresh network evidence unavailable.")
    return row


async def guarded_guest(client, approved, tool, **arguments):
    """Compare an operator-approved observation before and after one call, including error returns."""
    expected = deepcopy(approved)
    expected.pop("observed_at")
    network = expected["network_id"]
    if tool not in GUEST_TOOLS or arguments.get("vm_id") not in expected["groups"][network]["vm_ids"]:
        raise ValueError("Select a Guest Operation and a member of the approved network.")

    async def check():
        row = await evidence(client, expected["host_id"], network)
        if {k: v for k, v in row.items() if k != "observed_at"} != expected:
            raise RuntimeError("Inventory changed. Stop and review.")
        return row

    before = await check()
    try:
        result = await client.call_tool(tool, arguments)
    finally:
        try:
            after = await check()
        except Exception:
            raise RuntimeError("Post-check failed. Operation may have completed. Stop and reconcile.") from None
    if result.isError:
        raise RuntimeError("Guest operation failed or outcome unknown. Inspect state before retrying.")
    return before, result, after
