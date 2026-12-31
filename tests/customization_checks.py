"""Offline template clone contract using pyVmomi managed objects and a synthetic stub."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from pyVmomi import vim

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import main
import customization as c
import isolation
from sessions import SessionError

D = vim.vm.device
ARGS = dict(template="vm-1", host="host-1", network="network-1", pool="resgroup-1",
            datastore="datastore-1", folder="group-v1", hostname="worker")
SECRET = "secret-canary"


class Deployment(unittest.TestCase):
    def InvokeAccessor(self, obj, info):
        return getattr(self.data[obj._moId], info.name)

    def InvokeMethod(self, obj, info, args):
        if info.wsdlName == "CheckCustomizationSpec":
            self.assertTrue(c.exact(args[0], c.specification("worker")))
            return
        if info.wsdlName == "CloneVM_Task":
            self.writes.append(args)
            if self.lost:
                raise ConnectionError(SECRET)
            return vim.Task("task-1", self)
        raise AssertionError(info.name)

    def setUp(self):
        c.plans.clear()
        c.deployments.clear()
        self.writes = []
        self.lost = False
        host = vim.HostSystem("host-1", self)
        network = vim.Network("network-1", self)
        store = vim.Datastore("datastore-1", self)
        pool = vim.ResourcePool("resgroup-1", self)
        folder = vim.Folder("group-v1", self)
        source = vim.VirtualMachine("vm-1", self)
        self.clone = vim.VirtualMachine("vm-2", self)
        self.mount = NS(mounted=True, accessible=True, accessMode="readWrite")
        self.switch = vim.host.VirtualSwitch(name="private", key="vs", portgroup=["pg"],
                                             spec=vim.host.VirtualSwitch.Specification())
        group = vim.host.PortGroup(key="pg", vswitch="vs", spec=vim.host.PortGroup.Specification(
            name="isolated", vswitchName="private", vlanId=0))
        self.netinfo = vim.host.NetworkInfo(vswitch=[self.switch], portgroup=[group])
        self.members = [source]
        self.task = NS(state="running", entity=source, key="task-1", result=self.clone,
                       completeTime=datetime.now(timezone.utc), error=SECRET)
        self.data = {
            "group-v1": NS(parent=NS(_moId="group-v0")),
            "host-1": NS(parent=NS(resourcePool=pool, _moId="domain-c1"), datastore=[store],
                         runtime=NS(inMaintenanceMode=False, connectionState="connected"),
                         network=[network], vm=self.members, configManager=NS(networkSystem=NS(networkInfo=self.netinfo))),
            "datastore-1": NS(summary=NS(accessible=True, maintenanceMode="normal"),
                              host=[NS(key=host, mountInfo=self.mount)]),
            "network-1": NS(name="isolated", host=[host], vm=self.members, summary=NS(accessible=True)),
            "task-1": NS(info=self.task)}
        for number in (1, 2):
            nic = D.VirtualVmxnet3(key=4000, addressType="assigned", macAddress=f"00:11:22:33:44:0{number}",
                connectable=D.VirtualDevice.ConnectInfo(startConnected=False, connected=False, allowGuestControl=False),
                backing=D.VirtualEthernetCard.NetworkBackingInfo(network=network, deviceName="isolated"))
            disk = D.VirtualDisk(key=2000, backing=D.VirtualDisk.FlatVer2BackingInfo(
                diskMode="persistent", datastore=store))
            cfg = NS(uuid=f"10000000-1234-5678-abcd-{number:012}",
                     instanceUuid=f"20000000-1234-5678-abcd-{number:012}", template=number == 1,
                     guestId=c.GUEST, version="vmx-21", changeVersion="42", keyId=None, vAppConfig=None,
                     hardware=NS(device=[disk, nic, D.VirtualVideoCard(key=500)]),
                     extraConfig=[], tools=NS(afterPowerOn=False, toolsVersion=12345, toolsInstallType="guestToolsTypeOpenVMTools", pendingCustomization=None))
            guest = NS(hostName=None, guestId=c.GUEST, toolsVersion="12345", toolsVersionStatus2="guestToolsUnmanaged",
                       customizationInfo=None, toolsRunningStatus="guestToolsRunning")
            self.data[f"vm-{number}"] = NS(config=cfg, guest=guest, datastore=[store], network=[network],
                name="base" if number == 1 else "worker", snapshot=None, resourcePool=pool, parent=folder,
                runtime=NS(host=host, powerState="poweredOff", connectionState="connected"))
        self.source, self.target = self.data["vm-1"], self.data["vm-2"]
        self.target.config.tools.pendingCustomization = SECRET
        self.item = vim.CustomizationSpecItem(info=vim.CustomizationSpecInfo(name=SECRET, type="Linux",
            description=SECRET, changeVersion="version"), spec=c.specification("worker"))
        self.manager = NS(info=[self.item.info], Get=lambda name: self.item, IsGuestOsCustomizable=lambda guestId: True)
        self.about = NS(instanceUuid="11111111-1111-1111-1111-111111111111", apiType="VirtualCenter", build="123", apiVersion="9.0")
        self.si = NS(content=NS(about=self.about, customizationSpecManager=self.manager), _stub=self)
        inventory = {type(x): [x] for x in (host, store, pool, network)}
        inventory[vim.VirtualMachine] = self.members
        self.enterContext(patch.object(c, "inventory_objects", side_effect=lambda si, dc, kind: inventory[kind]))
        self.enterContext(patch.object(c, "vm_folder", return_value=(folder, NS(_moId="datacenter-1"))))
        self.enterContext(patch.object(c, "session", side_effect=lambda: nullcontext(self.si)))
        self.trust = self.enterContext(patch.object(c, "verified_scope", return_value="tls"))
        self.enterContext(patch.object(c, "collect", side_effect=self.collect))
        self.enterContext(patch.object(isolation, "collect", side_effect=self.collect))

    def collect(self, content, objects, kind, properties):
        return {vm: {"name": vm.name, "guest.hostName": vm.guest.hostName, "runtime.host": vm.runtime.host, "runtime.connectionState": "connected",
                     "runtime.powerState": vm.runtime.powerState, "config.changeVersion": vm.config.changeVersion,
                     "config.uuid": vm.config.uuid, "config.instanceUuid": vm.config.instanceUuid,
                     "config.hardware.device": vm.config.hardware.device} for vm in objects}

    def plan(self):
        return c.customization_plan(**ARGS)["receipt"]

    def deploy(self, receipt):
        return c.customization_deploy(receipt, "worker", True, True)

    def test_mcp(self):
        def call(name, **kwargs):
            result = asyncio.run(main.mcp.call_tool("customization_" + name, kwargs))
            self.assertNotIn(SECRET, str(result))
            return json.loads(result[0].text)
        ref = call("catalog")["revisions"][0]["reference"]
        receipt = call("plan", **ARGS, reference=ref)["receipt"]
        self.assertEqual(call("deploy", receipt=receipt, hostname="worker", authorize_prepared_clone=True, confirm_exclusive_inventory=True)["clone"], "accepted")
        folder, name, spec = self.writes[0]
        self.assertFalse(spec.template or spec.powerOn)
        self.assertTrue(c.exact(spec.customization, self.item.spec))
        self.assertEqual(call("status", receipt=receipt)["clone"], "pending")
        self.members.append(self.clone)
        self.task.state = "success"
        self.assertEqual(call("status", receipt=receipt)["vm"]["vm_id"], "vm-2")
        self.target.runtime.powerState = "poweredOn"
        self.target.config.tools.pendingCustomization = None
        guest = self.target.guest
        guest.hostName = "worker"
        guest.customizationInfo = NS(customizationStatus="TOOLSDEPLOYPKG_SUCCEEDED", errorMsg=None,
                                     startTime=self.task.completeTime, endTime=self.task.completeTime)
        self.assertEqual(call("status", receipt=receipt)["customization"], "succeeded")
        guest.customizationInfo.startTime -= timedelta(days=1)
        self.assertEqual(call("status", receipt=receipt)["customization"], "unknown")
        self.target.config.uuid = "replaced"
        self.assertEqual(call("status", receipt=receipt)["clone"], "uncertain")

    def test_drift(self):
        for obj, key, value in [(self.source.config, "changeVersion", "43"), (self.about, "instanceUuid", "other"),
                (self.source.config, "guestId", "windows"), (self.source.config, "template", False),
                (self.source.config.tools, "toolsVersion", 0), (self.mount, "accessMode", "readOnly"),
                (self.source, "name", "Worker"), (self.source, "network", []),
                (self.source.config.hardware.device[1].connectable, "startConnected", True),
                (self.switch, "pnic", ["physical"]), (self.trust, "return_value", "other")]:
            with self.subTest(key=key):
                receipt = self.plan()
                with patch.object(obj, key, value), self.assertRaises(SessionError):
                    self.deploy(receipt)
        self.assertFalse(self.writes)

    def test_reject_sensitive_or_changed(self):
        ref = c.customization_catalog()["revisions"][0]["reference"]
        for obj, key in [(self.item.info, "changeVersion"), (self.item.spec.identity, "scriptText"),
                         (self.item.spec.identity, "timeZone")]:
            receipt = c.customization_plan(**ARGS, reference=ref)["receipt"]
            with patch.object(obj, key, SECRET), self.assertRaises(SessionError) as err:
                self.deploy(receipt)
            self.assertNotIn(SECRET, str(err.exception))
        for extra in [dict(password=SECRET), dict(hostname=[SECRET]), dict(spec={"script": SECRET})]:
            with self.assertRaises(ValueError) as err:
                asyncio.run(main.mcp.call_tool("customization_plan", ARGS | extra))
            self.assertNotIn(SECRET, str(err.exception))
        self.assertFalse(self.writes)

    def test_cleanup_authorization_expiry(self):
        receipt = self.plan()
        for fn, args in [(c.customization_release, (receipt, False)), (c.customization_release, ("other", True)),
                         (c.customization_deploy, (receipt, "worker", False, True)),
                         (c.customization_deploy, (receipt, "worker", True, False)), (self.deploy, ("other",))]:
            with self.assertRaises(SessionError):
                fn(*args)
        c.customization_release(receipt, True)
        with self.assertRaises(SessionError):
            self.deploy(receipt)
        receipt = self.plan()
        with patch.object(c.time, "monotonic", return_value=float("inf")), self.assertRaises(SessionError):
            self.deploy(receipt)
        self.assertFalse(self.writes)

    def test_concurrent_lost_reply(self):
        self.lost = True
        receipt = self.plan()
        with ThreadPoolExecutor(2) as workers:
            futures = [workers.submit(self.deploy, receipt) for _ in range(2)]
        self.assertEqual(sum(f.exception() is None for f in futures), 1)
        self.assertEqual(c.customization_status(receipt)["clone"], "uncertain")
        with self.assertRaises(SessionError):
            self.deploy(self.plan())
        self.assertEqual(len(self.writes), 1)

    def test_partial(self):
        receipt = self.plan()
        self.deploy(receipt)
        self.task.state = "error"
        self.assertEqual(c.customization_status(receipt), dict(clone="failed", customization="unknown"))
        with self.assertRaises(SessionError):
            c.customization_release(receipt, True)

    def test_missing_package_or_reused_identity(self):
        receipt = self.plan()
        self.deploy(receipt)
        self.members.append(self.clone)
        self.task.state = "success"
        for obj, key, value in [(self.target.config.tools, "pendingCustomization", None),
                                (self.target.config, "instanceUuid", self.source.config.instanceUuid),
                                (self.target.runtime, "powerState", "poweredOn"),
                                (self.target, "parent", vim.Folder("group-v2"))]:
            with self.subTest(key=key), patch.object(obj, key, value):
                self.assertEqual(c.customization_status(receipt)["clone"], "uncertain")
                self.assertIsNone(c.deployments[receipt].binding)

    def test_unavailable_assurances(self):
        for obj, key, value in [(self.manager, "IsGuestOsCustomizable", lambda guestId: False),
                                (self.about, "apiVersion", "8.0"),
                                (self.source.config, "extraConfig", [NS(key="guestinfo.userdata", value=SECRET)])]:
            with self.subTest(key=key), patch.object(obj, key, value), self.assertRaises(SessionError):
                self.plan()
        with patch.object(c, "verified_scope", side_effect=ValueError(SECRET)), self.assertRaises(SessionError) as err:
            self.plan()
        self.assertNotIn(SECRET, str(err.exception))
        self.assertFalse(self.writes)


if __name__ == "__main__":
    unittest.main()
