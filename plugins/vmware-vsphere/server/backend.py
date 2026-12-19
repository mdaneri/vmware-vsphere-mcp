"""Shared vCenter connection and govc execution helpers."""
import asyncio
import os
import shutil
import ssl
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from pyVim.connect import Disconnect, SmartConnect
from trust import ca_file
from local_profile import local_credentials

mcp = FastMCP("vmware-vsphere")

for govc_key, profile_key in (("GOVC_URL", "VCENTER_URL"), ("GOVC_USERNAME", "VCENTER_USER"),
                              ("GOVC_PASSWORD", "VCENTER_PASSWORD")):
    if profile_key in os.environ:
        os.environ.setdefault(govc_key, os.environ[profile_key])

if not any(os.environ.get(k) for k in ("GOVC_URL", "GOVC_USERNAME", "GOVC_PASSWORD")):
    os.environ.update(local_credentials())


def executable():
    cache = Path(os.getenv("LOCALAPPDATA", ".")) / "vsphere-plugin/tools/0.56.2/govc.exe"
    path = os.getenv("VSPHERE_GOVC") or shutil.which("govc")
    if path:
        return path
    if os.name == "nt" and cache.is_file():
        return str(cache)
    raise ValueError("Install govc or set VSPHERE_GOVC to its executable.")


def endpoint():
    url = urlsplit(os.environ.get("GOVC_URL", ""))
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("Set GOVC_URL to an HTTPS vCenter URL without credentials.")
    return url


@contextmanager
def session():
    url = endpoint()
    ctx = ssl.create_default_context(cafile=ca_file(url))
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    si = SmartConnect(host=url.hostname, port=url.port or 443, user=os.environ["GOVC_USERNAME"],
                      pwd=os.environ["GOVC_PASSWORD"], sslContext=ctx)
    try:
        yield si
    finally:
        Disconnect(si)


def safe(value):
    if not value or value.startswith("-") or any(c in value for c in "*?[]\x00\r\n"):
        raise ValueError("Expected a single exact inventory selector or name.")
    return value


def name(value):
    safe(value)
    if "/" in value or "\\" in value or value in {".", ".."}:
        raise ValueError("Expected a single object name.")
    return value


def flags(**kwargs):
    return [f"-{key}={safe(str(value))}" for key, value in kwargs.items() if value is not None]


async def run_govc(*args, binary=None, local=False):
    env = os.environ.copy()
    if not local:
        trusted_ca = await asyncio.to_thread(ca_file, endpoint())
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
    return out, err, proc.returncode


async def run(*args, binary=None, local=False):
    credentials = (os.getenv("GOVC_PASSWORD"), os.getenv("GOVC_USERNAME"))
    out, err, returncode = await run_govc(*args, binary=binary, local=local)
    if returncode:
        msg = err.decode(errors="replace").strip()[-3000:]
        if "certificate signed by unknown authority" in msg:
            msg += " Use certificate_review to inspect and approve this endpoint, or configure a trusted CA."
        for credential in credentials:
            if credential:
                msg = msg.replace(credential, "[redacted]")
        raise ValueError(msg or f"Command failed with status {returncode}")
    return out.decode(errors="replace").strip() or "Completed"
