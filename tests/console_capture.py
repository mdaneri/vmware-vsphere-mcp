"""Cover console image and error responses that vcsim cannot generate."""
import base64
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ImageContent

SERVER = Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOwWPgfAALtAdkHtvGyAAAAAElFTkSuQmCC"
)


async def exercise_console_capture():
    with patch.object(sys, "path", [str(SERVER), *sys.path]), patch.dict(os.environ, {
        "GOVC_URL": "https://127.0.0.1:1/sdk",
        "GOVC_USERNAME": "fixture-console-user",
        "GOVC_PASSWORD": "fixture-console-password",
    }, clear=True):
        import vm_console

        govc = AsyncMock(return_value=(PNG, b"", 0))
        with patch.object(vm_console, "run_govc", govc):
            async with create_connected_server_and_client_session(vm_console.mcp) as client:
                args = {"vm": "/DC0/vm/VM with spaces"}
                for invalid in ({}, {"vm": ""}, {"vm": "default"}, {"vm": "/DC0/vm/*"}, {"vm": "-h5"}):
                    assert (await client.call_tool("vm_console_screenshot", invalid)).isError
                govc.assert_not_called()

                result = await client.call_tool("vm_console_screenshot", args)
                assert not result.isError and result.structuredContent is None
                image, = result.content
                assert isinstance(image, ImageContent) and image.mimeType == "image/png"
                assert base64.b64decode(image.data) == PNG
                govc.assert_awaited_once_with("vm.console", "-capture=-", "-vm.ipath=/DC0/vm/VM with spaces")

                sensitive = b"fixture-console-user fixture-console-password fixture-session-ticket"
                cases = [
                    (b"", b"download(url): 403 Forbidden " + sensitive, 1, "lacks permission"),
                    (b"", b"NoPermission: " + sensitive, 1, "lacks permission"),
                    (b"", b"vm is not powered on (suspended) " + sensitive, 1, "must be powered on"),
                    (sensitive, b"unexpected failure " + sensitive, 1, "Could not capture"),
                    (sensitive, b"", 0, "did not return a PNG"),
                ]
                for out, err, code, message in cases:
                    govc.return_value = (out, err, code)
                    result = await client.call_tool("vm_console_screenshot", args)
                    assert result.isError and message in result.content[0].text
                    assert "fixture-" not in result.model_dump_json()
    print("Console MCP fixtures OK (PNG, exact selector, power state, permission and sanitized errors)", flush=True)
