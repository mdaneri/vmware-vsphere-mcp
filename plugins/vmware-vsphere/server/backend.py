"""Shared vCenter connection helpers."""
import asyncio
from contextlib import asynccontextmanager
from functools import wraps

from jsonschema import Draft202012Validator
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from sessions import SessionError, Sessions, endpoint

# Advertise the effects of the entire tool, including optional overwrite and
# removal paths. Only job_status is confined to the in-memory job table.
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
LOCAL_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
CREATE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
# Reapplying an absolute setting has no further effect, even if the API rejects a repeat.
SET_STATE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True)
MUTATE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)

sessions = Sessions()


@asynccontextmanager
async def lifespan(server):
    global sessions
    if sessions.closed:
        sessions = Sessions()
    try:
        yield sessions
    finally:
        from transfers import jobs

        sessions.stopping.set()
        pending = [job["task"] for job in jobs.values() if not job["task"].done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.to_thread(sessions.close)


class PluginServer(FastMCP):
    """Check raw arguments before FastMCP string coercion or value-bearing validation errors."""

    async def call_tool(self, name, arguments):
        if name.startswith(("customization_", "vm_installer_", "installer_iso_", "guest_")):
            schema = next((t.inputSchema for t in await self.list_tools() if t.name == name), None)
            if not schema or not Draft202012Validator(dict(schema, additionalProperties=False)).is_valid(arguments):
                raise ValueError("Invalid tool arguments. Use the published schema and no secret values.")
        return await super().call_tool(name, arguments)


mcp = PluginServer("vmware-vsphere", lifespan=lifespan)


def session():
    return sessions.lease()


def worker_tool(**options):
    """Keep the synchronous Python API while registering an async MCP handler."""
    def register(fn):
        @wraps(fn)
        async def handler(*args, **kwargs):
            return await asyncio.to_thread(fn, *args, **kwargs)
        mcp.tool(**options)(handler)
        return fn
    return register


def safe(value):
    if not value or value.startswith("-") or any(c in value for c in "*?[]\x00\r\n"):
        raise SessionError("Expected a single exact inventory selector or name.")
    return value


def name(value):
    safe(value)
    if "/" in value or "\\" in value or value in {".", ".."}:
        raise SessionError("Expected a single object name.")
    return value
