"""Read still images from a vCenter VM console."""
import asyncio

from mcp.server.fastmcp import Image
from mcp.types import ToolAnnotations

from backend import mcp, run_govc, safe


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True), structured_output=False)
async def vm_console_screenshot(vm: str) -> Image:
    """Return a PNG screenshot of one powered-on VM's console.

    Supply its exact absolute inventory path from inventory(kind="vm").
    """
    if not safe(vm).startswith("/") or not vm.rsplit("/", 1)[-1].strip():
        raise ValueError("Select one VM by its absolute inventory path from inventory.")

    try:
        async with asyncio.timeout(30):
            image, error, returncode = await run_govc("vm.console", "-capture=-", f"-vm.ipath={vm}")
    except TimeoutError:
        raise ValueError("Timed out while capturing the VM console.") from None
    except OSError:
        raise ValueError("Could not run govc or connect to vCenter for the VM console capture.") from None

    if returncode:
        # Classify failures without returning any of the upstream diagnostic text.
        error = error.lower()
        if b"vm is not powered on" in error:
            raise ValueError("The selected VM must be powered on to capture its console.")
        if any(reason in error for reason in (
            b"nopermission", b"permission denied", b"permission to perform this operation was denied", b"403 forbidden",
        )):
            raise ValueError("The configured vCenter account lacks permission to capture this VM console.")
        if b"401 unauthorized" in error or b"incorrect user name or password" in error:
            raise ValueError("vCenter did not authorize the console capture. Check the configured account.")
        if b"no such vm" in error or b"expected virtualmachine entity" in error:
            raise ValueError("No accessible VM was found at the selected inventory path.")
        if b"certificate signed by unknown authority" in error:
            raise ValueError("vCenter's certificate is untrusted. Use certificate_review or configure a trusted CA.")
        if b"404 not found" in error:
            raise ValueError("vCenter did not provide a console screenshot for the selected VM.")
        raise ValueError("Could not capture the VM console. Check the vCenter connection and console permissions.")
    if not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("vCenter did not return a PNG console screenshot.")
    return Image(data=image, format="png")
