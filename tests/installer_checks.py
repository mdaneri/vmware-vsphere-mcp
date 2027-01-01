"""Offline installer and Guarded Guest checks with synthetic SDK objects."""
import asyncio
import hashlib
import io
import json
import os
import ssl
import sys
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mcp import types
from simulator import certificate
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from pyVmomi import vim

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import guest_environment as environment
import guest_sdk
import guarded_guest as guard
import installer
import main
import guest_ops
import installer_media as iso
import isolation
from sessions import SessionError, UnknownWrite

ORIGINAL_QUERY = environment.query
D = vim.vm.device
ABOUT = NS(instanceUuid="vc", build="123", apiType="VirtualCenter")


class Evidence(unittest.TestCase):
    def setUp(self):
        self.vm = vim.VirtualMachine("vm-1")
        host = vim.HostSystem("host-1")
        self.net = NS(name="isolated", host=[host], vm=[self.vm], summary=NS(accessible=True))
        stub = NS(InvokeAccessor=lambda obj, info: getattr(self.net, info.name))
        network = vim.Network("network-1", stub)
        self.nic = D.VirtualVmxnet3(key=4000, macAddress="00:11:22:33:44:55",
            connectable=D.VirtualDevice.ConnectInfo(startConnected=True, connected=False),
            backing=D.VirtualEthernetCard.NetworkBackingInfo(network=network, deviceName="isolated"))
        self.props = {"runtime.host": host, "runtime.powerState": "poweredOff",
            "runtime.connectionState": "connected", "config.changeVersion": "42", "config.uuid": "bios",
            "config.instanceUuid": "instance", "config.hardware.device": [self.nic, D.VirtualSerialPort(key=5)],
            "config.annotation": "private"}
        self.rows = {self.vm: self.props}
        self.enterContext(patch.object(isolation, "collect", return_value=self.rows))
        self.group = vim.host.PortGroup(key="pg", vswitch="vs", spec=vim.host.PortGroup.Specification(
            name="isolated", vswitchName="private", vlanId=0))
        switch = vim.host.VirtualSwitch(name="private", key="vs", portgroup=["pg"],
                                        spec=vim.host.VirtualSwitch.Specification())
        self.info = vim.host.NetworkInfo(vswitch=[switch], portgroup=[self.group])
        self.host = NS(_moId="host-1", runtime=NS(connectionState="connected"), network=[network], vm=[self.vm],
                       configManager=NS(networkSystem=NS(networkInfo=self.info)))
        self.props["runtime.host"] = self.host

    def read(self):
        return isolation.observe(NS(about=ABOUT), self.host, "network-1")

    def test_disconnected_powered_off_and_host_paths(self):
        self.info.vnic = [vim.host.VirtualNic(key="vnic", device="vmk1", portgroup="isolated",
                                              spec=vim.host.VirtualNic.Specification())]
        row = self.read()
        self.assertNotIn("annotation", json.dumps(row))
        self.assertEqual(row["vmkernel"][0]["group_key"], "pg")
        vm, = row["groups"]["network-1"]["vms"]
        self.assertEqual(vm["power"], "poweredOff")
        self.assertFalse(vm["nics"][0]["connected"])
        self.assertEqual(vm["other_devices"][0]["model"], "VirtualSerialPort")

    def test_inaccessible_partial_ambiguous_or_inconsistent(self):
        for obj, key, invalid in [(self.net, "vm", []), (self.net, "host", []),
                (self.group, "vswitch", "elsewhere"), (self.nic.backing, "network", None),
                (self.info, "portgroup", [self.group, self.group]), (self.nic, "connectable", None),
                (self.host, "network", [vim.dvs.DistributedVirtualPortgroup("dvportgroup-1")])]:
            with self.subTest(key=key), patch.object(obj, key, invalid), self.assertRaises(SessionError):
                self.read()
        self.rows.clear()
        with self.assertRaises(SessionError):
            self.read()

    def test_double_read_and_changed_state(self):
        with patch.object(isolation, "session", return_value=nullcontext(NS(content=None, _stub=None))), \
                patch.object(isolation, "observe", side_effect=[{}, {}, {}, {"vlan": 1}]):
            self.assertIn("observed_at", isolation.standard_network_evidence("host-1", "network-1"))
            with self.assertRaises(SessionError):
                isolation.standard_network_evidence("host-1", "network-1")

    def test_guard(self):
        approved = self.read() | {"observed_at": "then"}
        good = NS(isError=False, structuredContent=approved | {"observed_at": "now"})
        changed = NS(isError=False, structuredContent=approved | {"build": "456"})
        for replies, count, error in [([good, good, good], 3, None), ([changed], 1, RuntimeError),
                ([good, good, changed], 3, RuntimeError), ([good, TimeoutError(), good], 3, TimeoutError),
                ([good, NS(isError=True), good], 3, RuntimeError)]:
            client = NS(call_tool=AsyncMock(side_effect=replies))
            with self.assertRaises(error) if error else nullcontext():
                asyncio.run(guard.guarded_guest(client, approved, "guest_status", vm_id="vm-1"))
            self.assertEqual(client.call_tool.await_count, count)


class Credentials(unittest.TestCase):
    def setUp(self):
        self.si = NS(content=NS(about=ABOUT))
        self.vm = NS(_moId="vm-1", config=NS(uuid="bios", instanceUuid="instance"))
        self.binding = dict(vcenter_uuid="vc", vm_id="vm-1", bios_uuid="bios", instance_uuid="instance",
            variable="ACCOUNT", username="operator", url="https://vc.invalid", environment_id="a"*26,
            expires_at="2099-01-01T00:00:00Z")
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "guest-environments.json"
        self.enterContext(patch.object(environment, "profile_path", return_value=self.path))
        self.enterContext(patch.dict(os.environ, VSPHERE_GUEST_OP_CLI=str(self.path.with_name("op"))))
        self.query = self.enterContext(patch.object(environment, "query"))

    def resolve(self, concealed=True, env_id="a"*26, **changes):
        self.path.write_text(json.dumps({"op:test": self.binding | changes}))
        self.query.side_effect = [{"id": env_id}, {"name": "ACCOUNT", "value": "synthetic", "concealed": concealed}]
        return environment.resolve(self.si, self.vm, "https://vc.invalid", "op:test")

    def shared(self):
        first = dict(self.binding, allow_shared_source=True)
        second = dict(first, vm_id="vm-2", instance_uuid="instance2", bios_uuid="bios2",
                      username="second", expires_at="2098-01-01T00:00:00Z")
        return {"op:test": first, "op:other": second}

    def test_sdk_binding_and_pins(self):
        self.enterContext(patch.dict(os.environ, VSPHERE_GUEST_SDK_ENVIRONMENT_ID="a"*26,
                                     VSPHERE_GUEST_SDK_TOKEN_FILE="fixture"))
        self.enterContext(patch.object(guest_sdk.sys, "platform", "win32"))
        worker = self.enterContext(patch.object(guest_sdk, "run_worker"))
        worker.return_value = dict(name="ACCOUNT", value="synthetic", concealed=True)
        self.assertEqual(self.resolve(provider="sdk"), ("operator", "synthetic"))
        self.assertEqual(worker.call_args.args[1], ["fixture", "a"*26, "ACCOUNT"])
        for changes in [dict(provider="SDK"), dict(provider="sdk", environment_id="b"*26),
                        dict(provider="sdk", vm_id="vm-2"), dict(provider="sdk", vcenter_uuid="other"),
                        dict(provider="sdk", expires_at="2000-01-01T00:00:00Z")]:
            with self.assertRaises(ValueError):
                self.resolve(**changes)
        entries = self.shared()
        entries["op:test"]["provider"] = "sdk"
        self.path.write_text(json.dumps(entries))
        with self.assertRaises(ValueError):
            environment.resolve(self.si, self.vm, self.binding["url"], "op:test")
        worker.assert_called_once()
        entries["op:other"]["provider"] = "sdk"
        self.path.write_text(json.dumps(entries))
        self.assertEqual(environment.resolve(self.si, self.vm, self.binding["url"], "op:test")[0], "operator")
        worker.side_effect = lambda *_: (self.path.write_text("{}"), worker.return_value)[1]
        with self.assertRaises(ValueError):
            environment.resolve(self.si, self.vm, self.binding["url"], "op:test")
        worker.side_effect = RuntimeError("synthetic")
        with self.assertRaises(ValueError) as error:
            self.resolve(provider="sdk")
        self.assertNotIn("synthetic", str(error.exception))
        self.query.assert_not_called()

    def test_shared_source_rejects_conflicts_before_lookup(self):
        for changes in [dict(allow_shared_source=x) for x in (False, None, 1, "true")] + [
                dict(vm_id="vm-1"), dict(instance_uuid="INSTANCE"), dict(bios_uuid="bios"),
                dict(bios_uuid=""), dict(vcenter_uuid="other"), dict(url="https://other.invalid"),
                dict(expires_at="2099-01-01"), dict(vm_id="invalid")]:
            with self.subTest(changes=changes):
                entries = self.shared()
                entries["op:other"].update(changes)
                self.path.write_text(json.dumps(entries))
                with self.assertRaises(ValueError):
                    environment.resolve(self.si, self.vm, self.binding["url"], "op:test")
        entries = self.shared()
        for entry in entries.values():
            del entry["allow_shared_source"]
        self.path.write_text(json.dumps(entries))
        with self.assertRaises(ValueError):
            environment.resolve(self.si, self.vm, self.binding["url"], "op:test")
        self.query.assert_not_called()

    def test_shared_expiry_is_independent(self):
        entries = self.shared()
        entries["op:other"]["expires_at"] = "2000-01-01T00:00:00Z"
        self.path.write_text(json.dumps(entries))
        other = NS(_moId="vm-2", config=NS(uuid="bios2", instanceUuid="instance2"))
        with self.assertRaises(ValueError):
            environment.resolve(self.si, other, self.binding["url"], "op:other")
        self.query.assert_not_called()
        self.query.side_effect = [{"id": "a"*26}, {"name": "ACCOUNT", "value": "synthetic", "concealed": True}]
        self.assertEqual(environment.resolve(self.si, self.vm, self.binding["url"], "op:test")[0], "operator")

    def test_shared_rechecks_after_lookup(self):
        def lookup(cli, action, *args):
            if action == "get":
                return {"id": "a"*26}
            mutate()
            return {"name": "ACCOUNT", "value": "synthetic", "concealed": True}

        self.query.side_effect = lookup
        for mutate in (lambda: self.path.write_text("{}"),
                       lambda: setattr(self.vm.config, "uuid", "changed"),
                       lambda: setattr(self.si.content, "about", NS(instanceUuid="changed"))):
            self.vm.config.uuid = "bios"
            self.path.write_text(json.dumps(self.shared()))
            with self.assertRaises(ValueError) as caught:
                environment.resolve(self.si, self.vm, self.binding["url"], "op:test")
            self.assertNotIn("synthetic", str(caught.exception))
        self.assertEqual(self.query.call_count, 6)

    def test_guest_status_private_pipe(self):
        from urllib.parse import urlsplit
        self.path.write_text(json.dumps(self.shared()))
        guests = {"vm-1": self.vm, "vm-2": NS(_moId="vm-2", config=NS(uuid="bios2", instanceUuid="instance2"))}
        manager = Mock()
        self.si._stub = None
        self.si.content.guestOperationsManager = NS(authManager=manager)
        self.enterContext(patch.object(guest_ops, "session", return_value=nullcontext(self.si)))
        self.enterContext(patch.object(guest_ops, "endpoint", return_value=urlsplit(self.binding["url"])))
        self.enterContext(patch.object(guest_ops.vim, "VirtualMachine", side_effect=lambda key, stub: guests[key]))
        self.enterContext(patch.object(guest_ops, "properties", return_value={
            "runtime.powerState": "poweredOn", "guest.guestOperationsReady": True}))
        self.query.side_effect = ORIGINAL_QUERY
        rows = [{"id": "a"*26}, {"name": "ACCOUNT", "concealed": True, "value": "synthetic-value"}]
        replies = [NS(stdout=json.dumps(r).encode()) for r in rows * 2]
        with patch.object(environment.subprocess, "run", side_effect=replies) as run:
            for key, alias, user in [("vm-1", "op:test", "operator"), ("vm-2", "op:other", "second")]:
                result = guest_ops.guest_status(key, alias)
                self.assertTrue(result["authenticated"])
                call = manager.ValidateCredentialsInGuest.call_args.kwargs
                self.assertIs(call["vm"], guests[key])
                self.assertEqual(call["auth"].username, user)
                self.assertEqual(call["auth"].password, "synthetic-value")
                self.assertNotIn("synthetic-value", str(result) + str(run.call_args_list))
            rejected = guest_ops.guest_status("vm-2", "op:test")
            self.assertFalse(rejected["authenticated"])
            self.assertNotIn("synthetic-value", str(rejected))
            self.assertEqual(manager.ValidateCredentialsInGuest.call_count, 2)
            self.assertEqual(run.call_count, 4)

    def test_bound_and_sanitized(self):
        self.assertEqual(self.resolve(), ("operator", "synthetic"))
        for changes in [dict(concealed=False), dict(env_id="different"), dict(vm_id="vm-2"),
                dict(instance_uuid="new"), dict(vcenter_uuid="other"), dict(variable="OTHER"),
                dict(expires_at="2000-01-01T00:00:00Z")]:
            with self.assertRaises(ValueError) as caught:
                self.resolve(**changes)
            self.assertNotIn("synthetic", str(caught.exception))
        self.path.write_text('{"op:test": {}, "op:test": {}}')
        with self.assertRaises(ValueError):
            environment.resolve(self.si, self.vm, "https://vc.invalid", "op:test")


class Keyboard(unittest.TestCase):
    def test_mcp_rejects_extra_and_invalid_without_echo(self):
        target = dict(vcenter_uuid="vc", build="1", vm_id="vm-1", change_version="2",
            instance_uuid="instance", bios_uuid="bios", host_id="host-1", power="poweredOn", boot_time="now")
        handler = main.mcp._mcp_server.request_handlers[types.CallToolRequest]
        with patch.object(installer, "session", side_effect=lambda: nullcontext(None)) as session:
            for bad in [{"extra": "synthetic"}, {"key": "synthetic"}, {"authorized": "true"}]:
                args = dict(expected=target, key="Enter", authorized=True) | bad
                params = types.CallToolRequestParams(name="vm_installer_key", arguments=args)
                reply = asyncio.run(handler(types.CallToolRequest(method="tools/call", params=params))).root
                self.assertTrue(reply.isError)
                self.assertNotIn("synthetic", reply.content[0].text)
            session.assert_not_called()

    def test_one_event_and_no_replay(self):
        target = installer.Target(vcenter_uuid="vc", build="1", vm_id="vm-1", change_version="2",
            instance_uuid="instance", bios_uuid="bios", host_id="host-1", power="poweredOn", boot_time="now")
        vm = Mock()
        put = vm.PutUsbScanCodes
        put.return_value = 1
        with patch.object(installer, "session", side_effect=lambda: nullcontext(None)), \
                patch.object(installer, "inspect", return_value=(vm, None, target)):
            for key, auth, state in [("Enter", False, target), ("text", True, target),
                    ("Up", True, target.model_copy(update={"boot_time": "old"})),
                    ("Down", True, target.model_copy(update={"power": "poweredOff"}))]:
                with self.assertRaises(SessionError):
                    installer.vm_installer_key(state, key, auth)
            put.assert_not_called()
            installer.vm_installer_key(target, "Enter", True)
            self.assertEqual(put.call_args.kwargs["spec"].keyEvents[0].usbHidCode, 0x280007)
            put.side_effect = [0, TimeoutError()]
            for _ in range(2):
                with self.assertRaises(UnknownWrite):
                    installer.vm_installer_key(target, "Up", True)
            self.assertEqual(put.call_count, 3)


class Media(unittest.TestCase):
    def setUp(self):
        self.store = iso.Store("vc", "datastore-1", "store", "unique", "dc", "/dc", ("host-1",))
        self.ds = vim.Datastore("datastore-1")
        self.si = Mock()
        self.enterContext(patch.object(iso, "session", side_effect=lambda: nullcontext(self.si)))
        self.enterContext(patch.object(iso, "locate", return_value=(self.store, self.ds, "dc")))
        self.enterContext(patch.object(iso, "receipts", {}))
        self.media = iso.Media(self.store, "staged/installer.iso", 3, hashlib.sha256(b"iso").hexdigest())
        self.config = NS(hardware=NS(device=[D.VirtualIDEController(key=200)]), changeVersion="1")

    def test_exact_host_create_to_owned_drive(self):
        create = main.vm_creation
        boot = main.boot_order
        stub = NS(InvokeAccessor=lambda obj, info: getattr(data[obj._moId], info.name))
        host = vim.HostSystem("host-1", stub)
        net = vim.Network("network-1", stub)
        store = vim.Datastore("datastore-1", stub)
        pool = vim.ResourcePool("resgroup-1", stub)
        vm = vim.VirtualMachine("vm-1", stub)
        guest = NS(id="otherGuest64", supportedForCreate=True, supportedFirmware=["efi"])
        browser = Mock()
        browser.QueryConfigOption.return_value = NS(guestOSDescriptor=[guest])
        mount = NS(mounted=True, accessible=True, accessMode="readWrite")
        runtime = NS(host=host, powerState="poweredOff", connectionState="connected", bootTime=None)
        data = {
            host._moId: NS(runtime=NS(connectionState="connected", inMaintenanceMode=False),
                           network=[net], parent=NS(environmentBrowser=browser)),
            net._moId: NS(host=[host], name="private", summary=NS(accessible=True)),
            store._moId: NS(name="store", host=[NS(key=host, mountInfo=mount)], summary=NS(freeSpace=10)),
            pool._moId: NS(owner=NS(host=[host])),
            vm._moId: NS(name="fixture", runtime=runtime, resourcePool=pool),
        }
        self.si._stub = stub
        self.si.content.about = ABOUT
        folder = Mock()
        dc = NS(datastore=[store], network=[net], hostFolder=Mock())
        for module in (create, boot, installer):
            self.enterContext(patch.object(module, "session", side_effect=lambda: nullcontext(self.si)))
        self.enterContext(patch.object(create, "vm_folder", return_value=(folder, dc)))
        self.enterContext(patch.object(create, "inventory_objects", return_value=[pool]))
        self.enterContext(patch.object(create, "power_state", return_value="poweredOff"))

        def complete(task):
            spec = folder.CreateVM_Task.call_args.kwargs["config"]
            self.assertEqual(spec.firmware, "efi")
            self.assertEqual(spec.deviceChange[1].fileOperation, "create")
            devices = [change.device for change in spec.deviceChange]
            scsi, disk, nic, sata = devices
            self.assertIsInstance(sata, D.VirtualAHCIController)
            scsi.key = disk.controllerKey = 1000
            disk.key, nic.key, sata.key = 2000, 4000, 15000
            disk.backing.datastore = store
            nic.macAddress = "00:11:22:33:44:55"
            data[vm._moId].config = NS(template=False, uuid="bios", instanceUuid="instance", changeVersion="1",
                guestId=spec.guestId, firmware=spec.firmware, bootOptions=None,
                hardware=NS(device=devices, numCPU=spec.numCPUs, memoryMB=spec.memoryMB))
            return vm

        self.enterContext(patch.object(create, "complete", side_effect=complete))
        def provision(**kwargs):
            return asyncio.run(main.vm_create("fixture", store._moId, pool._moId, "folder", net._moId,
                                              firmware="efi", **kwargs))

        with self.assertRaises(ValueError):
            provision()
        with patch.object(data[host._moId], "name", "host-2", create=True), self.assertRaises(SessionError):
            provision(host="host-2")
        with patch.object(data[pool._moId].owner, "host", [host, host]), self.assertRaises(SessionError):
            provision(host=host._moId)
        for obj, attr, value in [(mount, "accessMode", "readOnly"), (data[host._moId], "network", []),
                                 (guest, "supportedFirmware", ["bios"]), (host.runtime, "inMaintenanceMode", True)]:
            with patch.object(obj, attr, value), self.assertRaises(SessionError):
                provision(host=host._moId)
        folder.CreateVM_Task.assert_not_called()
        result = provision(host=host._moId)
        self.assertEqual(folder.CreateVM_Task.call_args.kwargs["host"], host)
        self.assertEqual(result["nic"]["network_id"], net._moId)
        self.assertEqual(result["free_slot"], {"controller_key": 15000, "unit": 0})
        config = vm.config
        self.enterContext(patch.object(boot, "vm_state", return_value=(config, "poweredOff")))
        read = lambda: boot.boot_order(result["vm_id"])
        self.assertEqual(read()["firmware"], "efi")
        self.assertNotIn("cdrom", [d["selector"] for d in read()["available_devices"]])
        with patch.object(config, "firmware", "bios"), self.assertRaises(SessionError):
            create.staged_result(self.si, vm, config, host, pool, store, net, "efi")
        with patch.object(config.hardware, "device", config.hardware.device[:-1]), self.assertRaises(SessionError):
            create.staged_result(self.si, vm, config, host, pool, store, net, "efi")
        self.enterContext(patch.object(iso, "attachments", {}))
        self.enterContext(patch.object(iso, "locate", return_value=(self.store, store, "dc")))
        self.enterContext(patch.object(iso, "upload_source", return_value=nullcontext((io.BytesIO(b"iso"), 3))))
        self.enterContext(patch.object(iso, "browse", return_value=[]))
        self.enterContext(patch.object(iso, "transfer", return_value=self.media.sha256))
        self.enterContext(patch.object(iso, "readback", side_effect=lambda si, s, ds, path, **kw:
                                      iso.Media(s, path, 3, self.media.sha256)))
        self.enterContext(patch.object(iso, "wait_task"))
        receipt = iso.installer_iso_stage("vc", store._moId, str(Path.cwd() / "file.iso"), self.media.sha256)["receipt"]

        def reconfigure(obj, method, args):
            spec, = args
            self.assertEqual(spec.changeVersion, config.changeVersion)
            change, = spec.deviceChange
            if change.operation == "add":
                change.device.key = 3000
                config.hardware.device.append(change.device)
            else:
                config.hardware.device.remove(change.device)
            config.changeVersion = str(int(config.changeVersion) + 1)

        stub.InvokeMethod = reconfigure
        target = installer.Target(**installer.vm_installer_state(vm._moId))
        attached = iso.installer_iso_change(receipt, target, True)
        self.assertEqual(attached["drive_key"], 3000)
        self.assertTrue(read()["uses_default"])
        self.assertIn("cdrom", [d["selector"] for d in read()["available_devices"]])
        with self.assertRaises(SessionError):
            iso.installer_iso_change(receipt, target, False)
        current = installer.Target(**attached["target"])
        drive = config.hardware.device[-1]
        with patch.object(drive, "key", 3001), self.assertRaises(SessionError):
            iso.installer_iso_change(receipt, current, False)
        self.assertIsNone(iso.installer_iso_change(receipt, current, False)["drive_key"])
        self.assertFalse(iso.attachments)
        self.assertEqual(len(config.hardware.device), 4)

    def test_missing_mount_and_changed_content(self):
        with self.assertRaises(SessionError):
            iso.unused(NS(vm=[], host=[]), self.media)
        iso.receipts["owned"] = self.media
        with patch.object(iso, "unused", side_effect=[{}, {"vm-1": "new"}]), self.assertRaises(SessionError):
            iso.installer_iso_release("owned")
        self.si.content.fileManager.DeleteDatastoreFile_Task.assert_not_called()

    def test_transfer_origin_pin_and_redirect(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                requests.append(self.path)
                self.send_response(302 if "redirect" in self.path else 200)
                self.send_header("Content-Length", "3")
                self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(b"iso")

            def do_PUT(self):
                requests.append((self.headers["If-None-Match"], self.rfile.read(3)))
                self.send_response(201)
                self.end_headers()

        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        certificate(directory)
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(directory / "cert.pem", directory / "key.pem")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.si._stub.cookie = "synthetic"
        context = ssl.create_default_context(cafile=str(directory / "cert.pem"))
        pin = ssl.PEM_cert_to_DER_cert((directory / "cert.pem").read_text())
        self.enterContext(patch.object(iso, "endpoint", return_value=NS(hostname="127.0.0.1", port=server.server_port)))
        trust = self.enterContext(patch.object(iso, "transfer_tls", return_value=(context, pin)))
        self.assertEqual(iso.transfer(self.si, self.store, "a.iso", 3, io.BytesIO(b"iso")), self.media.sha256)
        self.assertEqual(iso.transfer(self.si, self.store, "a.iso", 3), self.media.sha256)
        with self.assertRaises(SessionError):
            iso.transfer(self.si, self.store, "redirect.iso", 3)
        trust.return_value = (context, b"changed")
        with self.assertRaises(SessionError):
            iso.transfer(self.si, self.store, "a.iso", 3)
        self.assertEqual(requests[0], ("*", b"iso"))
        self.assertEqual(len(requests), 3)

    def test_paths_and_devices(self):
        for path in ["../a.iso", "/a.iso", "a//b.iso", "a%2fb.iso", "[ds] a.iso", "a\\b.iso"]:
            with self.assertRaises(SessionError):
                iso.canonical(path)
        drive = iso.device_change(self.config, self.media, self.ds, True).device
        self.config.hardware.device.append(drive)
        self.assertTrue(drive.connectable.startConnected)
        with self.assertRaises(SessionError):
            iso.device_change(self.config, self.media, self.ds, False)
        self.assertEqual(iso.device_change(self.config, self.media, self.ds, False, drive.key).operation, "remove")
        with self.assertRaises(SessionError):
            iso.device_change(self.config, self.media, self.ds, True)
        vm = Mock(config=self.config, runtime=NS(connectionState="connected"), snapshot=None)
        with self.assertRaises(SessionError):
            ds = vim.Datastore("datastore-1", NS(InvokeAccessor=lambda obj, info: [vm] if info.name == "vm" else []))
            iso.unused(ds, self.media)
        drive.backing.fileName = "[store] other.iso"
        with self.assertRaises(SessionError):
            iso.device_change(self.config, self.media, self.ds, False)

    def test_stage_collision_partial_and_release(self):
        self.enterContext(patch.object(iso, "upload_source", side_effect=lambda p: nullcontext((io.BytesIO(b"iso"), 3))))
        self.enterContext(patch.object(iso, "locate", return_value=(self.store, NS(summary=NS(freeSpace=10)), "dc")))
        self.enterContext(patch.object(iso.secrets, "token_hex", return_value="1"))
        self.enterContext(patch.object(iso, "wait_task"))
        browse = self.enterContext(patch.object(iso, "browse", return_value=[]))
        transfer = self.enterContext(patch.object(iso, "transfer", return_value=self.media.sha256))
        media = iso.Media(self.store, "installer-1/installer.iso", 3, self.media.sha256)
        readback = self.enterContext(patch.object(iso, "readback", return_value=media))
        stage = lambda: iso.installer_iso_stage("vc", "datastore-1", str(Path.cwd() / "file.iso"), media.sha256)
        browse.return_value = [{"path": media.path}]
        with self.assertRaises(SessionError):
            stage()
        transfer.assert_not_called()
        browse.return_value = []
        transfer.side_effect = TimeoutError("private")
        with self.assertRaisesRegex(SessionError, "No ownership"):
            stage()
        self.assertFalse(iso.receipts)
        transfer.side_effect = None
        receipt = stage()["receipt"]
        readback.return_value = iso.Media(self.store, media.path, 3, "changed")
        with patch.object(iso, "unused", return_value={}), self.assertRaises(SessionError):
            iso.installer_iso_release(receipt)
        self.si.content.fileManager.DeleteDatastoreFile_Task.assert_not_called()
        readback.return_value = media
        with patch.object(iso, "unused", return_value={}):
            browse.return_value = [{"path": media.path}]
            with self.assertRaises(SessionError):
                iso.installer_iso_release(receipt)
            self.assertIn(receipt, iso.receipts)
            browse.return_value = []
            self.assertTrue(iso.installer_iso_release(receipt)["released"])
        with patch.object(iso, "unused", return_value={}), self.assertRaises(SessionError):
            iso.installer_iso_release(receipt)
        self.si.content.fileManager.DeleteDatastoreFile_Task.assert_called_once_with(name=media.backing, datacenter="dc")


class MaskedField(unittest.TestCase):
    def setUp(self):
        import installer_field as field
        self.f = field
        self.expected = installer.Target(vcenter_uuid="vc", build="123", vm_id="vm-1", change_version="2",
            instance_uuid="instance", bios_uuid="bios", host_id="host-1", power="poweredOn", boot_time="now")
        self.receipt = "b"*48
        self.media = iso.Media(iso.Store("vc", "datastore-1", "ds", "url", "dc", "path", ("host-1",)),
                               "stage/file.iso", 3, "a"*64)
        context = NS(check_hostname=True, verify_mode=ssl.CERT_REQUIRED)
        self.si = NS(content=NS(about=ABOUT, searchIndex=Mock()), _stub=NS(schemeArgs={"context": context}))
        ds = vim.Datastore("datastore-1", self.si._stub)
        self.drive = D.VirtualCdrom(key=8, backing=D.VirtualCdrom.IsoBackingInfo(
            fileName=self.media.backing, datastore=ds), connectable=D.VirtualDevice.ConnectInfo(
            connected=True, startConnected=True, allowGuestControl=False))
        config = NS(instanceUuid="instance", uuid="bios", hardware=NS(device=[self.drive]),
                    bootOptions=NS(bootOrder=[vim.vm.BootOptions.BootableCdromDevice()]))
        self.vm = NS(config=config, _moId="vm-1", guest=NS(toolsRunningStatus="guestToolsNotRunning"),
                     PutUsbScanCodes=Mock(return_value=4))
        self.si.content.searchIndex.FindAllByUuid.return_value = [self.vm]
        self.enterContext(patch.dict(iso.receipts, {self.receipt: self.media}))
        self.enterContext(patch.dict(iso.attachments, {(self.receipt, "vm-1", "instance", "bios"): 8}))
        self.enterContext(patch.dict(field.attempts, clear=True))
        self.enterContext(patch.object(field, "uncertain_boots", set()))
        self.enterContext(patch.object(field, "session", side_effect=lambda: nullcontext(self.si)))
        self.enterContext(patch.object(field, "endpoint", return_value=NS(geturl=lambda: "https://vc.invalid")))
        self.inspect = self.enterContext(patch.object(installer, "inspect", return_value=(self.vm, config, self.expected)))
        self.owned = self.enterContext(patch.object(iso, "owned", return_value=(self.media, ds, None)))
        self.real_approve = field.approve
        self.review = self.enterContext(patch.object(field, "approve"))
        self.frame = self.enterContext(patch.object(field, "frame", return_value=b"empty"))
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "guest-environments.json"
        for module in (field, environment):
            self.enterContext(patch.object(module, "profile_path", return_value=self.path))
        self.binding = dict(vcenter_uuid="vc", vm_id="vm-1", bios_uuid="bios", instance_uuid="instance",
            variable="ACCOUNT", username="operator", url="https://vc.invalid", environment_id="a"*26,
            expires_at="2099-01-01T00:00:00Z", provider="sdk", installer_fields=True)
        self.path.write_text(json.dumps({"op:test": self.binding}))
        self.secret = dict(name="ACCOUNT", concealed=True, value="aA0!")
        self.lookup = self.enterContext(patch.object(guest_sdk, "lookup", return_value=self.secret))
        self.query = self.enterContext(patch.object(environment, "query"))

    def send(self, **changes):
        args = dict(expected=self.expected, receipt=self.receipt, sha256=self.media.sha256,
                    credential_ref="op:test", field="password", authorized=True)
        return self.f.vm_installer_field(**(args | changes))

    def test_pair_and_encoding(self):
        self.assertEqual(self.send(), {"delivery": "accepted", "console_effect": "unverified"})
        events = self.vm.PutUsbScanCodes.call_args.kwargs["spec"].keyEvents
        self.assertEqual([(e.usbHidCode >> 16, e.modifiers.leftShift) for e in events],
                         [(4, False), (4, True), (39, False), (30, True)])
        with self.assertRaises(SessionError):
            self.send(field="confirmation")
        self.frame.return_value = b"confirm"
        self.secret["value"] = "ab12"
        with self.assertRaises(SessionError):
            self.send(field="confirmation")
        self.secret["value"] = "aA0!"
        self.send(field="confirmation")
        with self.assertRaises(SessionError):
            self.send(field="confirmation")
        self.assertEqual(self.vm.PutUsbScanCodes.call_count, 2)
        self.assertEqual(self.review.call_count, 2)
        self.assertNotIn("aA0!", str(self.review.call_args_list))

    def test_reject_before_delivery(self):
        for changes in (dict(field="confirmation"), dict(field="login"), dict(authorized=1),
                        dict(sha256="c"*64), dict(receipt="c"*48), dict(credential_ref="test"),
                        dict(expected=self.expected.model_copy(update={"boot_time": "then"}))):
            with self.assertRaises(SessionError):
                self.send(**changes)
        for change in (dict(provider="cli"), dict(installer_fields=False), dict(vm_id="vm-2")):
            self.path.write_text(json.dumps({"op:test": self.binding | change}))
            with self.assertRaises(SessionError):
                self.send()
        self.lookup.assert_not_called()
        self.query.assert_not_called()
        self.vm.PutUsbScanCodes.assert_not_called()

    def test_stale_or_ambiguous(self):
        for obj, attr, changed in (
            (self.vm.guest, "toolsRunningStatus", "guestToolsRunning"),
            (self.drive.connectable, "connected", False),
            (self.vm.config.bootOptions, "bootOrder", []),
            (self.si.content.searchIndex.FindAllByUuid, "return_value", [self.vm, self.vm]),
            (self.si._stub.schemeArgs["context"], "check_hostname", False),
            (self.owned, "side_effect", ValueError("synthetic")),
            (self.review, "side_effect", TimeoutError("synthetic")),
            (self.frame, "side_effect", [b"empty", b"changed"]),
            (self.lookup, "side_effect", [self.secret, self.secret | {"value": "synthetic"}]),
        ):
            with self.subTest(attr=attr), patch.object(obj, attr, changed), self.assertRaises(SessionError) as error:
                self.send()
            self.assertNotIn("synthetic", str(error.exception))
        self.vm.PutUsbScanCodes.assert_not_called()

    def test_invalid_secret(self):
        for change in (dict(concealed=False), dict(value="x"*65), dict(value="x\n"), dict(value="é")):
            self.lookup.return_value = self.secret | change
            with self.assertRaises(SessionError):
                self.send()
        self.review.assert_not_called()
        self.vm.PutUsbScanCodes.assert_not_called()

    def test_partial_or_transport_error(self):
        for outcome in (2, ConnectionError("synthetic")):
            self.f.attempts.clear()
            self.f.uncertain_boots.clear()
            put = self.vm.PutUsbScanCodes
            put.reset_mock()
            put.side_effect = [outcome]
            with self.assertRaises(UnknownWrite) as error:
                self.send()
            self.assertNotIn("synthetic", str(error.exception))
            with self.assertRaises(SessionError):
                self.send()
            with self.assertRaises(SessionError):
                self.send(credential_ref="op:other")
            put.assert_called_once()

    def test_review_transport_fails_closed(self):
        with patch.object(self.f, "approve", self.real_approve), patch.object(self.f.subprocess, "run",
                return_value=NS(stdout=b"", returncode=0)) as process, patch.object(
                self.f.subprocess, "CREATE_NO_WINDOW", 0, create=True), patch.dict(os.environ, SystemRoot="fixture"):
            with self.assertRaises(SessionError):
                self.send()
            process.assert_called_once()
            self.assertNotIn("aA0!", str(process.call_args))
            self.vm.PutUsbScanCodes.assert_not_called()

    def test_busy_and_expired_review(self):
        with iso.lock, self.assertRaises(SessionError):
            self.send()
        with installer.keyboard, self.assertRaises(SessionError):
            self.send()
        self.lookup.assert_not_called()
        with patch.object(self.f, "time", NS(monotonic=Mock(side_effect=[0, 121]))), self.assertRaises(SessionError):
            self.send()
        self.vm.PutUsbScanCodes.assert_not_called()

    def test_raw_arguments(self):
        args = dict(expected=self.expected.model_dump(), receipt=self.receipt, sha256=self.media.sha256,
                    credential_ref="op:test", field="password", authorized=True)
        handler = main.mcp._mcp_server.request_handlers[types.CallToolRequest]
        for bad in (dict(password="synthetic"), dict(authorized="true"), dict(field="synthetic")):
            params = types.CallToolRequestParams(name="vm_installer_field", arguments=args | bad)
            reply = asyncio.run(handler(types.CallToolRequest(method="tools/call", params=params))).root
            self.assertTrue(reply.isError)
            self.assertNotIn("synthetic", str(reply))
        self.lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
