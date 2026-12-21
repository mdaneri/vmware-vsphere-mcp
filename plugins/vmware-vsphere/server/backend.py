"""Shared vCenter connection and govc execution helpers."""
import asyncio
import os
import re
import shutil
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from sessions import SessionError, Sessions, configured_endpoint, credentials, endpoint
from trust import ca_file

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


def executable():
    cache = Path(os.getenv("LOCALAPPDATA", ".")) / "vsphere-plugin/tools/0.56.2/govc.exe"
    path = os.getenv("VSPHERE_GOVC") or shutil.which("govc")
    if path:
        return path
    if os.name == "nt" and cache.is_file():
        return str(cache)
    raise ValueError("Install govc or set VSPHERE_GOVC to its executable.")


def safe(value):
    if not value or value.startswith("-") or any(c in value for c in "*?[]\x00\r\n"):
        raise SessionError("Expected a single exact inventory selector or name.")
    return value


def name(value):
    safe(value)
    if "/" in value or "\\" in value or value in {".", ".."}:
        raise SessionError("Expected a single object name.")
    return value


def flags(**kwargs):
    return [f"-{key}={safe(str(value))}" for key, value in kwargs.items() if value is not None]


async def run_govc(*args, binary=None, local=False):
    env = os.environ.copy()
    if not local:
        values = await asyncio.to_thread(credentials)
        env.update(values)
        trusted_ca = await asyncio.to_thread(ca_file, configured_endpoint(values))
        if trusted_ca:
            env["GOVC_TLS_CA_CERTS"] = trusted_ca
    env.pop("GOVC_TLS_KNOWN_HOSTS", None)
    env.setdefault("GOVC_VIM_VERSION", "-")
    env.update(GOVC_INSECURE="false", GOVC_PERSIST_SESSION="false", GOVC_DEBUG="false", GOVC_TRACE="false")
    proc = await asyncio.create_subprocess_exec(binary or executable(), *args, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        raise
    if proc.returncode:
        for key in ("GOVC_PASSWORD", "GOVC_USERNAME", "VCENTER_PASSWORD", "VCENTER_USER"):
            if env.get(key):
                err = err.replace(env[key].encode(), b"[redacted]")
    return out, err, proc.returncode


async def run(*args, binary=None, local=False):
    out, err, returncode = await run_govc(*args, binary=binary, local=local)
    if returncode:
        msg = err.decode(errors="replace").strip()
        msg = re.sub(r"(?i)https?://\S+", "[redacted URL]", msg)
        msg = re.sub(r"(?im)(?:vmware-api-session-id|vmware_soap_session|authorization|cookie)[:=].*",
                     "[redacted]", msg)[-3000:]
        if "certificate signed by unknown authority" in msg:
            msg += " Use certificate_review to inspect and approve this endpoint, or configure a trusted CA."
        raise ValueError(msg or f"Command failed with status {returncode}")
    return out.decode(errors="replace").strip() or "Completed"
