"""PropertyCollector contract fixtures. No vCenter or CLI needed."""
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as Record
from unittest.mock import Mock, patch

from pyVmomi import vim

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import backend
import inventory
import sessions


def row(obj, **fields):
    return Record(obj=obj, propSet=[Record(name=k, val=v) for k, v in fields.items()], missingSet=[])


class Inventory(unittest.TestCase):
    def setUp(self):
        self.content = Mock(rootFolder=vim.Folder("group-d1"))
        self.collector = self.content.propertyCollector
        self.retrieve = self.collector.RetrievePropertiesEx
        self.vm = vim.VirtualMachine("vm-1")
        self.other = vim.VirtualMachine("vm-2")
        self.host = vim.HostSystem("host-3")
        self.view = vim.view.ContainerView("view-1")
        self.content.viewManager.CreateContainerView.return_value = self.view
        self.destroy = self.enterContext(patch.object(type(self.view), "Destroy"))
        self.enterContext(patch.dict(os.environ, GOVC_DATACENTER=""))

    def test_host_query(self):
        config = Mock(datacenter="")
        config.url.hostname = "vc.invalid"
        self.enterContext(patch.object(sessions.Config, "load", return_value=config))
        login = self.enterContext(patch.object(sessions, "SmartConnect", return_value=Record(content=self.content)))
        self.enterContext(patch.object(sessions, "Disconnect"))
        pool = sessions.Sessions()
        self.enterContext(patch.object(backend, "sessions", pool))
        self.addCleanup(pool.close)
        self.content.searchIndex.FindByInventoryPath.return_value = self.host
        rows = [row(vim.VirtualMachine(f"vm-{i}"), name=f"VM {i}", **{
            "runtime.host": self.host, "runtime.powerState": "poweredOn" if i % 2 else "poweredOff",
        }) for i in range(100)]
        self.retrieve.return_value = Record(objects=rows, token=None)
        with backend.session() as si:
            host = inventory.resolve(si.content, "/DC/host/ESX 1", vim.HostSystem)
            running = inventory.host_vms(si.content, host, powered_on=True)
        self.assertEqual(len(running), 50)
        self.assertEqual(running[self.vm]["name"], "VM 1")
        login.assert_called_once()
        self.retrieve.assert_called_once()
        spec = self.retrieve.call_args.kwargs["specSet"][0]
        self.assertEqual(spec.objectSet[0].obj, self.host)
        self.assertEqual(spec.objectSet[0].selectSet[0].path, "vm")
        self.assertEqual(set(spec.propSet[0].pathSet), {"name", "parent", "runtime.host", "runtime.powerState"})
        self.assertFalse(spec.propSet[0].all)

    def test_duplicate_across_pages(self):
        self.retrieve.return_value = Record(objects=[row(self.vm, name="Test VM")], token="next")
        more = self.collector.ContinueRetrievePropertiesEx
        more.return_value = Record(objects=[row(self.other, name="Test VM")], token=None)
        with self.assertRaisesRegex(sessions.SessionError, "Ambiguous"):
            inventory.resolve(self.content, "Test VM", vim.VirtualMachine)
        more.assert_called_once_with(token="next")
        self.destroy.assert_called_once()
        self.assertEqual(inventory.resolve(self.content, "VirtualMachine:vm-2", vim.VirtualMachine), self.other)
        self.content.searchIndex.FindByInventoryPath.return_value = self.vm
        self.assertEqual(inventory.resolve(self.content, "/DC/vm/Test VM", vim.VirtualMachine), self.vm)

    def test_fault_cleanup(self):
        bad = row(self.vm)
        bad.missingSet = [Record(fault=vim.fault.NoPermission())]
        self.retrieve.return_value = Record(objects=[bad], token="next")
        with self.assertRaises(vim.fault.NoPermission):
            inventory.resolve(self.content, "Test VM", vim.VirtualMachine)
        self.collector.CancelRetrievePropertiesEx.assert_called_once_with(token="next")
        self.destroy.assert_called_once()

    def test_scope_and_empty(self):
        dc = vim.Datacenter("datacenter-1")
        self.content.searchIndex.FindByInventoryPath.return_value = dc
        self.retrieve.return_value = Record(objects=[], token=None)
        with patch.dict(os.environ, GOVC_DATACENTER="/Lab DC"):
            with self.assertRaisesRegex(sessions.SessionError, "unavailable"):
                inventory.resolve(self.content, "Test VM", vim.VirtualMachine)
        self.content.viewManager.CreateContainerView.assert_called_once_with(dc, [vim.VirtualMachine], True)
        with patch.object(inventory, "session") as lease:
            lease.return_value.__enter__.return_value.content = self.content
            self.assertEqual(inventory.listing("vm", "/"), "Completed")

    def test_vm_json_and_device_projection(self):
        self.content.searchIndex.FindByInventoryPath.return_value = self.vm
        runtime = vim.vm.RuntimeInfo(host=self.host, powerState="poweredOn")
        disk = vim.vm.device.VirtualDisk(controllerKey=1000, unitNumber=0,
                                        deviceInfo=vim.Description(label="Hard disk 1", summary="1 GB"))
        config = vim.vm.ConfigInfo(firmware="efi", hardware=vim.vm.VirtualHardware(numCPU=2, device=[disk]))
        self.retrieve.side_effect = [
            Record(objects=[row(self.vm, name="Test VM", runtime=runtime, config=config)], token=None),
            Record(objects=[row(self.vm, **{"config.hardware.device": [disk]})], token=None),
        ]
        with patch.object(inventory, "session") as lease:
            lease.return_value.__enter__.return_value.content = self.content
            result = json.loads(inventory.inspect_vm("/DC/vm/Test VM"))["virtualMachines"][0]
            self.assertEqual(result["self"], {"type": "VirtualMachine", "value": "vm-1"})
            self.assertEqual(result["runtime"]["host"], {"type": "HostSystem", "value": "host-3"})
            self.assertEqual(result["config"]["firmware"], "efi")
            self.assertEqual(result["config"]["hardware"]["numCPU"], 2)
            self.assertEqual(inventory.inspect_vm("/DC/vm/Test VM", devices=True), "disk-1000-0  VirtualDisk  1 GB")
        spec = self.retrieve.call_args.kwargs["specSet"][0]
        self.assertEqual(spec.propSet[0].pathSet, ["config.hardware.device"])

    def test_leaf_inventory_root(self):
        with patch.object(inventory, "session") as lease:
            lease.return_value.__enter__.return_value.content = self.content
            for kind in ("vm", "datastore", "network", "switch"):
                leaf = inventory.KINDS[kind]("leaf-1")
                self.content.searchIndex.FindByInventoryPath.return_value = leaf
                self.retrieve.return_value = Record(objects=[
                    row(leaf, name="Test leaf", parent=self.content.rootFolder)], token=None)
                self.assertEqual(inventory.listing(kind, "/Test leaf"), "leaf-1  /Test leaf")
                self.assertEqual(inventory.listing("host", "/Test leaf"), "Completed")
        self.content.viewManager.CreateContainerView.assert_not_called()

    def test_selectors(self):
        device = vim.vm.device
        self.assertEqual(inventory.device_name(device.VirtualDisk(controllerKey=1000, unitNumber=2)), "disk-1000-2")
        self.assertEqual(inventory.device_name(device.VirtualVmxnet3(unitNumber=9)), "ethernet-2")
        self.assertEqual(inventory.device_name(device.VirtualSriovEthernetCard(unitNumber=44)), "ethernet-sriov-1")


if __name__ == "__main__":
    unittest.main()
