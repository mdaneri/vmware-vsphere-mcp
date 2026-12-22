"""Cover console image and error responses that vcsim cannot generate."""
import asyncio
import base64
import os
import sys
from contextlib import suppress
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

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
        import sessions
        import vm_console
        from pyVmomi import vim, vmodl

        si = MagicMock()
        si._stub.cookie = 'vmware_soap_session="fixture-session-ticket"; Path=/sdk'
        lookup = si.content.searchIndex.FindByInventoryPath
        vm = vim.VirtualMachine("vm-123")
        connection = vmodl.DynamicProperty(name="runtime.connectionState", val="connected")
        power = vmodl.DynamicProperty(name="runtime.powerState", val="poweredOn")
        retrieve = si.content.propertyCollector.RetrievePropertiesEx
        retrieve.return_value = vmodl.query.PropertyCollector.RetrieveResult(objects=[
            vmodl.query.PropertyCollector.ObjectContent(obj=vm, propSet=[connection, power])
        ])
        lookup.return_value = vm
        with patch.object(sessions.Config, "context"), patch.object(sessions, "trust_material", return_value=(None, None)), \
                patch.object(sessions, "SmartConnect", return_value=si) as login, \
                patch.object(sessions, "Disconnect"), patch.object(vm_console, "HTTPSConnection") as https:
            conn = https.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            async with create_connected_server_and_client_session(vm_console.mcp) as client:
                args = {"vm": "/DC0/vm/VM with spaces"}
                for invalid in ({}, {"vm": ""}, {"vm": "default"}, {"vm": "/DC0/vm/*"}, {"vm": "-h5"}):
                    assert (await client.call_tool("vm_console_screenshot", invalid)).isError
                login.assert_not_called()

                async def success():
                    response.read1.side_effect = [PNG, b""]
                    result = await client.call_tool("vm_console_screenshot", args)
                    assert not result.isError and result.structuredContent is None, result
                    image, = result.content
                    assert isinstance(image, ImageContent) and image.mimeType == "image/png"
                    assert base64.b64decode(image.data) == PNG

                async def failure(message):
                    result = await client.call_tool("vm_console_screenshot", args)
                    assert result.isError and message in result.content[0].text, result
                    assert "fixture-" not in result.model_dump_json()

                await success()
                lookup.assert_called_once_with(args["vm"])
                spec, = retrieve.call_args.kwargs["specSet"]
                assert spec.objectSet[0].obj == vm
                assert list(spec.propSet[0].pathSet) == ["runtime.connectionState", "runtime.powerState"]
                assert https.call_args.args == ("127.0.0.1", 1)
                assert https.call_args.kwargs["context"] is si._stub.schemeArgs["context"]
                assert 0 < https.call_args.kwargs["timeout"] <= 30
                conn.request.assert_called_once_with("GET", "/screen?id=vm-123", headers={
                    "Cookie": 'vmware_soap_session="fixture-session-ticket"', "Accept": "image/png"})
                conn.close.assert_called_once()

                power.val = "suspended"
                await failure("must be powered on")
                connection.val = "inaccessible"
                await failure("inaccessible")
                connection.val = "connected"
                power.val = "poweredOn"
                lookup.return_value = None
                await failure("No accessible VM")
                lookup.return_value = vm
                lookup.side_effect = vim.fault.NoPermission(msg="fixture-session-ticket")
                await failure("lacks permission")
                lookup.side_effect = None
                assert conn.request.call_count == 1

                for status in (302, 403, 404):
                    response.status = status
                    await failure("lacks permission" if status == 403 else "did not provide")
                assert conn.request.call_count == 4
                response.status = 200
                for data in (b"fixture-session-ticket", PNG[:16], PNG + b"fixture-ticket", PNG[:-13] + b"fixture-password"):
                    response.read1.side_effect = [data, b""]
                    await failure("did not return a PNG")
                response.read1.side_effect = TimeoutError("fixture-password")
                await failure("Timed out")
                response.read1.side_effect = None
                login.assert_called_once()
                response.status = 401
                requests = conn.request.call_count
                si.content.sessionManager.currentSession = vim.UserSession()
                await failure("VirtualMachine.Interact.ConsoleInteract")
                assert conn.request.call_count == requests + 1
                login.assert_called_once()
                si.content.sessionManager.currentSession = None
                await failure("expired again")
                assert login.call_count == 2
                response.status = 200
                await success()
                assert login.call_count == 3

                # A socket timeout alone cannot bound a slow stream. Simulate a
                # read blocked until the MCP timeout interrupts the socket.
                started = Event()
                interrupted = Event()
                closed = Event()
                conn.sock.shutdown.side_effect = lambda how: interrupted.set()
                conn.close.side_effect = closed.set

                def stalled_read(size):
                    started.set()
                    interrupted.wait(3)
                    return b""

                response.read1.side_effect = stalled_read
                with patch.object(vm_console, "TIMEOUT", 0.3):
                    await failure("Timed out")
                assert interrupted.is_set()
                assert await asyncio.to_thread(closed.wait, 1)

                for event in (started, interrupted, closed):
                    event.clear()
                task = asyncio.create_task(vm_console.vm_console_screenshot(**args))
                assert await asyncio.to_thread(started.wait, 2)
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                assert task.cancelled() and interrupted.is_set()
                assert await asyncio.to_thread(closed.wait, 1)
                await success()

    print("Console MCP fixtures OK (PNG, exact path, session, power state and sanitized errors)", flush=True)


if __name__ == "__main__":
    asyncio.run(exercise_console_capture())
