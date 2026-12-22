"""Shared vCenter connection helpers."""
import asyncio
from contextlib import asynccontextmanager
from functools import wraps

from mcp.server.fastmcp import FastMCP
from sessions import SessionError, Sessions, endpoint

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


mcp = FastMCP("vmware-vsphere", lifespan=lifespan)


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
