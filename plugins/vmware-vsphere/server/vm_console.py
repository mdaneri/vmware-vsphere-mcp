"""Read still images from a vCenter VM console."""
import asyncio
import socket
import ssl
import time
from contextlib import closing, suppress
from http.client import HTTPSConnection
from io import BytesIO
from threading import Event
from urllib.parse import urlencode

from mcp.server.fastmcp import Image
from mcp.types import ToolAnnotations
from PIL import Image as Pillow
from pyVmomi import vim, vmodl

from backend import mcp, safe, session
from inventory import collect, resolve
from sessions import Expired, SessionError, endpoint, sdk

TIMEOUT = 30
MAX_BYTES = 32 * 1024 * 1024
MISSING = "No accessible VM was found at the selected inventory path."
DENIED = "The configured vCenter account lacks permission to capture this VM console."
TIMED_OUT = "Timed out while capturing the VM console."


def validate_png(data):
    try:
        # Pillow stops at IEND. Reject a missing terminator or trailing payload.
        if len(data) > MAX_BYTES or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
            raise ValueError
        with Pillow.open(BytesIO(data), formats=["PNG"]) as image:
            if image.width * image.height > 8192 * 4320 or image.is_animated:
                raise ValueError
            image.verify()
        # verify checks chunk integrity but does not decode the pixels.
        with Pillow.open(BytesIO(data), formats=["PNG"]) as image:
            image.load()
    except Exception:
        raise SessionError("vCenter did not return a PNG console screenshot.") from None
    return data


class CaptureDeadline:
    """Interrupt the worker's private socket even during a blocking header or body read."""

    def __init__(self):
        self.expires = time.monotonic() + TIMEOUT
        self.cancelled = Event()
        self.sock = None

    def remaining(self):
        seconds = self.expires - time.monotonic()
        if self.cancelled.is_set() or seconds <= 0:
            raise TimeoutError
        return seconds

    def cancel(self):
        self.cancelled.set()
        sock = self.sock
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)


def download(stub, vm_id, deadline):
    url = endpoint()
    # Use the leased SOAP client's TLS context and cookie only at its own
    # origin. HTTPSConnection never follows redirects or writes a file.
    with closing(HTTPSConnection(url.hostname, url.port or 443, timeout=deadline.remaining(),
                                 context=stub.schemeArgs["context"])) as conn:
        conn.connect()
        # HTTPConnection may detach the socket when the server sends Connection: close.
        deadline.sock = conn.sock
        conn.sock.settimeout(deadline.remaining())
        conn.request("GET", "/screen?" + urlencode({"id": vm_id}),
                     headers={"Cookie": stub.cookie.split(";", 1)[0], "Accept": "image/png"})
        with conn.getresponse() as response:
            if response.status == 401:
                raise Expired()
            if response.status == 403:
                raise SessionError(DENIED)
            if response.status != 200:
                raise SessionError("vCenter did not provide a console screenshot for the selected VM.")
            data = BytesIO()
            while data.tell() <= MAX_BYTES:
                deadline.remaining()
                chunk = response.read1(min(65536, MAX_BYTES + 1 - data.tell()))
                if not chunk:
                    break
                data.write(chunk)
    deadline.remaining()
    return validate_png(data.getvalue())


@sdk(read=True)
def capture(path, deadline):
    with session() as si:
        try:
            content = si.content
            try:
                vm = resolve(content, path, vim.VirtualMachine)
            except SessionError:
                raise SessionError(MISSING) from None
            state = collect(content, [vm], vim.VirtualMachine, [
                "runtime.connectionState", "runtime.powerState",
            ]).get(vm)
            if not state:
                raise SessionError(MISSING)
            if state.get("runtime.connectionState") != "connected":
                raise SessionError("The selected VM is inaccessible or disconnected.")
            if state.get("runtime.powerState") != "poweredOn":
                raise SessionError("The selected VM must be powered on to capture its console.")
            try:
                return download(si._stub, vm._moId, deadline)
            except Expired:
                # /screen also returns 401 for a valid session without console access.
                deadline.remaining()
                if content.sessionManager.currentSession is None:
                    raise
                raise SessionError(
                    "vCenter denied console capture. Check VirtualMachine.Interact.ConsoleInteract on this VM."
                ) from None
        except vim.fault.NotAuthenticated:
            raise
        except vim.fault.NoPermission:
            raise SessionError(DENIED) from None
        except vmodl.fault.ManagedObjectNotFound:
            raise SessionError(MISSING) from None
        except TimeoutError:
            raise SessionError(TIMED_OUT) from None
        except ssl.SSLCertVerificationError:
            raise SessionError("Check vCenter TLS trust with certificate_review.") from None


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True), structured_output=False)
async def vm_console_screenshot(vm: str) -> Image:
    """Return a PNG screenshot of one powered-on VM's console.

    Supply its exact absolute inventory path from inventory(kind="vm").
    """
    if not safe(vm).startswith("/") or not vm.rsplit("/", 1)[-1].strip():
        raise ValueError("Select one VM by its absolute inventory path from inventory.")

    deadline = CaptureDeadline()
    try:
        async with asyncio.timeout(TIMEOUT):
            image = await asyncio.to_thread(capture, vm, deadline)
    except asyncio.CancelledError:
        deadline.cancel()
        raise
    except TimeoutError:
        deadline.cancel()
        raise ValueError(TIMED_OUT) from None
    return Image(data=image, format="png")
