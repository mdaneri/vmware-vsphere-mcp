"""Isolated SDK fixtures for operations vcsim cannot apply or fault reliably."""
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from pyVmomi import vim

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import networks as net


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.si = Mock()
        self.enterContext(patch.object(net, "session", return_value=nullcontext(self.si)))

    def test_scope(self):
        dc = vim.Datacenter("dc-1")
        hosts = [vim.HostSystem("host-1"), vim.HostSystem("host-2")]
        lookup = self.si.content.searchIndex.FindByInventoryPath
        lookup.return_value = hosts[1]
        rows = {host: {"name": "same host"} for host in hosts}
        with patch.object(net, "_datacenter", return_value=NS(hostFolder=object())), \
             patch.object(net, "descendants", return_value=rows), \
             patch("inventory.configured_dc", return_value=dc), \
             patch("inventory.descendants", return_value=rows):
            self.assertIs(net._resolve(self.si, "host-1", vim.HostSystem), hosts[0])
            self.assertIs(net._resolve(self.si, "/DC A/host/same host", vim.HostSystem), hosts[1])
            lookup.return_value = vim.HostSystem("host-3")
            for selector in ("same host", "/DC B/host/same host", "host-3", "same*"):
                with self.assertRaises(net.SessionError):
                    net._resolve(self.si, selector, vim.HostSystem)
            rows[hosts[1]]["name"] = "unique"
            with self.assertRaises(net.SessionError):
                net._resolve(self.si, "unique", vim.HostSystem, by_id=True)

    def test_standard_edits(self):
        system = Mock()
        self.enterContext(patch.object(net, "_system", return_value=system))
        switch = vim.host.VirtualSwitch.Specification(numPorts=64, mtu=1500,
            bridge=vim.host.VirtualSwitch.BondBridge(nicDevice=["vmnic1"]))
        policy = vim.host.NetworkPolicy()
        group = vim.host.PortGroup.Specification(name="test", vswitchName="lab", vlanId=12, policy=policy)
        system.networkInfo = NS(pnic=[NS(device="vmnic1")], vswitch=[NS(name="lab", spec=switch)],
                                portgroup=[NS(spec=group)])
        net.standard_switch_create("host-1", "test", 1700, "vmnic1")
        created = system.AddVirtualSwitch.call_args.kwargs["spec"]
        self.assertEqual(created.bridge.nicDevice, ["vmnic1"])
        self.assertEqual(created.numPorts, 128)  # ESXi rejects the SDK default of zero.
        self.assertEqual(created.mtu, 1700)
        net.standard_switch_edit("host-1", "lab", 1600)
        self.assertEqual((switch.numPorts, switch.mtu, switch.bridge.nicDevice), (64, 1600, ["vmnic1"]))
        net.standard_switch_edit("host-1", "lab", uplinks=[])
        self.assertIsNone(switch.bridge)
        with self.assertRaises(net.SessionError):
            net.standard_switch_edit("host-1", "lab", uplinks=["vmnic9"])
        self.assertEqual(system.UpdateVirtualSwitch.call_count, 2)
        net.standard_portgroup("host-1", "test", "edit", vlan=0)
        edited = system.UpdatePortGroup.call_args.kwargs["portgrp"]
        self.assertEqual((edited.vswitchName, edited.vlanId), ("lab", 0))
        self.assertIs(edited.policy, policy)
        system.RemoveVirtualSwitch.side_effect = vim.fault.ResourceInUse(msg="private detail")
        with self.assertRaisesRegex(net.SessionError, "ResourceInUse") as error:
            net.standard_switch_remove("host-1", "lab")
        self.assertNotIn("private detail", str(error.exception))

    def test_conflicts(self):
        obj = Mock()
        obj.config.configVersion = "17"
        self.enterContext(patch.object(net, "_resolve", return_value=obj))
        for tool, method, value in [(net.distributed_switch_edit, obj.ReconfigureDvs_Task, 1650),
                                    (net.distributed_portgroup_edit, obj.ReconfigureDVPortgroup_Task, 0)]:
            method.return_value.info = NS(state="error", error=vim.fault.ConcurrentAccess())
            with self.assertRaisesRegex(net.SessionError, "ConcurrentAccess"):
                tool("lab", value)
            method.assert_called_once()
            spec = method.call_args.kwargs["spec"]
            self.assertEqual(spec.configVersion, "17")
        self.assertEqual(obj.ReconfigureDvs_Task.call_args.kwargs["spec"].maxMtu, 1650)
        self.assertEqual(spec.defaultPortConfig.vlan.vlanId, 0)

    def test_membership(self):
        dvs = Mock()
        dvs.config.configVersion = "2"
        dvs.ReconfigureDvs_Task.return_value.info = NS(state="success", result=None)
        host = vim.HostSystem("host-1")
        with patch.object(net, "_resolve", side_effect=[dvs, host] * 2):
            for uplinks in (None, []):
                net.distributed_switch_host("dvs-1", "host-1", "edit", uplinks)
                member = dvs.ReconfigureDvs_Task.call_args.kwargs["spec"].host[0]
                if uplinks is None:
                    self.assertIsNone(member.backing)
                else:
                    self.assertEqual(member.backing.pnicSpec, [])


if __name__ == "__main__":
    unittest.main()
