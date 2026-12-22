"""Exercise VM write safety over MCP without a vCenter connection."""
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from mcp.shared.memory import create_connected_server_and_client_session
from pyVmomi import vim


async def exercise_vm_lifecycle():
    server = Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"
    with patch.object(sys, "path", [str(server), *sys.path]), patch.dict(os.environ, {}, clear=True):
        import inventory
        import main
        import vm_lifecycle as lifecycle

        vm = Mock(spec=vim.VirtualMachine)
        vm.name = "Fixture VM"
        vm._moId = "vm-42"
        vm.config.changeVersion = "1"
        vm.config.hardware.numCPU = 3
        other = Mock()
        other.name = vm.name
        other._moId = "vm-43"
        objects = [vm, other]
        with (patch.object(lifecycle, "session", return_value=nullcontext(Mock())),
              patch.object(inventory, "configured_dc", return_value=None),
              patch.object(inventory, "descendants", side_effect=lambda *args: {o: {"name": o.name} for o in objects})):
            async with create_connected_server_and_client_session(main.mcp) as client:
                async def call(tool, error=None, **args):
                    result = await client.call_tool(tool, {"vm": vm.name, **args})
                    assert result.isError == bool(error), result
                    assert (error or "Completed") in result.content[0].text, result
                    assert "private-detail" not in result.model_dump_json()

                await call("vm_delete", "Ambiguous")
                vm.Destroy_Task.assert_not_called()
                other.Destroy_Task.assert_not_called()
                objects.pop()

                for method, action in ((vm.ShutdownGuest, "shutdown_guest"), (vm.RebootGuest, "restart_guest")):
                    method.side_effect = vim.fault.ToolsUnavailable(msg="private-detail")
                    await call("vm_power", "ToolsUnavailable", action=action)
                    method.assert_called_once()
                vm.PowerOffVM_Task.assert_not_called()
                vm.ResetVM_Task.assert_not_called()

                task = vm.ReconfigVM_Task.return_value
                task._moId = "task-17"
                task.info = Mock(state="error", error=vim.fault.NoPermission(msg="private-detail"))
                await call("vm_reconfigure", "task-17 failed", cpu=3)
                vm.ReconfigVM_Task.assert_called_once()

                # A lost poll can be retried, but only against the submitted task.
                type(task).info = PropertyMock(side_effect=[TimeoutError(), Mock(state="success")])
                await call("vm_reconfigure", cpu=3)
                assert vm.ReconfigVM_Task.call_count == 2
                type(task).info = PropertyMock(side_effect=TimeoutError("private-detail"))
                await call("vm_reconfigure", "task-17. Write outcome unknown", cpu=3)
                assert vm.ReconfigVM_Task.call_count == 3

                first, second = Mock(), Mock()
                for node in (first, second):
                    node.name = "duplicate"
                    node.childSnapshotList = []
                with patch.object(lifecycle, "properties", return_value={
                    "snapshot": Mock(rootSnapshotList=[first, second])
                }):
                    await call("snapshot_change", "unique name", action="remove", snapshot="duplicate")
                    first.snapshot.RemoveSnapshot_Task.assert_not_called()
                    second.snapshot.RemoveSnapshot_Task.assert_not_called()

                vm.CreateSnapshot_Task.side_effect = TimeoutError("private-detail")
                await call("snapshot_change", "Write outcome unknown", action="create", snapshot="test")
                vm.CreateSnapshot_Task.assert_called_once()

                d = vim.vm.device
                disk = d.VirtualDisk(key=2000, controllerKey=1000, unitNumber=2, capacityInKB=1024)
                before = vim.vm.ConfigInfo(changeVersion="2", hardware=vim.vm.VirtualHardware(device=[disk]))
                after = vim.vm.ConfigInfo(hardware=vim.vm.VirtualHardware())
                type(vm).config = PropertyMock(side_effect=[before, after])
                type(task).info = PropertyMock(return_value=Mock(state="success"))
                await call("disk_detach", device="disk-1000-2")
                spec = vm.ReconfigVM_Task.call_args.kwargs["spec"]
                change, = spec.deviceChange
                assert spec.changeVersion == "2" and change.device.key == 2000
                assert change.operation == "remove" and change.fileOperation is None
    print("VM lifecycle MCP fixtures OK", flush=True)
