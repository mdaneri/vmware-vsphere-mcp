"""Native OVA round trip using disposable HTTPS and pyVmomi fixtures."""
import asyncio
import hashlib
import io
import json
import ssl
import sys
import tarfile
import tempfile
import unittest
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from pyVmomi import vim
from simulator import certificate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import ova_transfer as ova
import transfers
from sessions import SessionError

DATA = b"disk data" * 200000
XML = (Path(__file__).with_name("fixture.ovf").read_text()
       .replace("<References/>", '<References><File ovf:id="f" ovf:href="appliance-1.vmdk"/></References>')
       .replace("<VirtualHardwareSection>", """<ProductSection ovf:class="app" ovf:instance="one">
       <Property ovf:key="host" ovf:userConfigurable="true" ovf:value="demo"/>
       <Property ovf:key="hidden"/></ProductSection><VirtualHardwareSection>"""))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(DATA)))
        self.end_headers()
        self.wfile.write(self.server.payload)

    def do_POST(self):
        self.server.received = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()


class RoundTrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        certificate(root)
        cls.cert = (root / "cert.pem").read_text()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root / "cert.pem", root / "key.pem")
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.server.payload = DATA
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "test.ova"
        self.device = vim.HttpNfcLease.DeviceUrl(
            url=f"https://127.0.0.1:{self.server.server_port}/ticket?private", disk=True,
            key="export", importKey="import", sslCertificate=self.cert)
        self.lease = Mock(state="ready", info=NS(deviceUrl=[self.device], totalDiskCapacityInKB=2048, leaseTimeout=30))
        self.lease.GetManifest.return_value = [vim.HttpNfcLease.ManifestEntry(
            key="export", size=len(DATA), disk=True, checksumType="sha256", checksum=hashlib.sha256(DATA).hexdigest())]
        self.vm = Mock()
        self.vm.ExportVm.return_value = self.lease
        self.pool = Mock()
        self.pool.ImportVApp.return_value = self.lease
        self.manager = Mock()
        self.manager.CreateDescriptor.return_value = NS(error=[], ovfDescriptor=XML)
        self.manager.CreateImportSpec.return_value = NS(error=[], importSpec=object(), fileItem=[
            vim.OvfManager.FileItem(deviceId="import", path="appliance-1.vmdk")])
        si = NS(content=NS(ovfManager=self.manager, rootFolder=object()))
        self.enterContext(patch.object(ova, "session", return_value=nullcontext(si)))
        self.enterContext(patch.object(ova, "vm_folder", return_value=(object(), Mock())))
        self.enterContext(patch.object(ova, "inventory_objects", return_value=[]))
        self.enterContext(patch.object(ova, "resolve", return_value=self.vm))
        self.power = self.enterContext(patch.object(ova, "collect", return_value={self.vm: {"runtime.powerState":"poweredOff"}}))
        objects = {"vm": self.vm, "pool": self.pool, "ds": vim.Datastore("ds-1"), "pg": vim.Network("network-1")}
        self.enterContext(patch.object(ova, "select", side_effect=lambda si, key, *_: objects[key]))
        self.enterContext(patch.object(transfers, "run", side_effect=AssertionError("unexpected CLI")))

    def export(self):
        return ova.export_ova(Event(), "vm", self.path)

    def deploy(self):
        return ova.import_ova(Event(), self.path, "copy", "ds", "pool", "folder",
                              {"inside":"pg"}, {"app.host.one":"guest"})

    def test_round_trip(self):
        self.assertEqual(self.export(), str(self.path))
        with tarfile.open(self.path) as archive:
            self.assertEqual(archive.getnames(), ["appliance.ovf", "appliance.mf", "appliance-1.vmdk"])
            self.assertIn(hashlib.sha256(DATA).hexdigest().encode(), archive.extractfile("appliance.mf").read())
        spec = json.loads(asyncio.run(transfers.ova_inspect(str(self.path))))
        self.assertEqual(spec["NetworkMapping"], [{"Name":"inside", "Network":""}])
        self.assertEqual(spec["PropertyMapping"], [{"Key":"app.host.one", "Value":"demo"}])
        self.device.sslCertificate = None
        self.device.sslThumbprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(self.cert)).hexdigest()
        self.assertEqual(self.deploy(), "copy")
        self.assertEqual(self.server.received, DATA)
        params = self.manager.CreateImportSpec.call_args.args[-1]
        self.assertEqual(params.propertyMapping[0].value, "guest")
        self.assertEqual(params.networkMapping[0].network._moId, "network-1")
        self.assertEqual(self.lease.Complete.call_count, 2)
        self.lease.Abort.assert_not_called()
        self.lease.Progress.assert_called_with(100)

    def test_mapping_and_corruption(self):
        self.export()
        with self.assertRaisesRegex(SessionError, "network"):
            ova.import_ova(Event(), self.path, "copy", "ds", "pool", "folder", {}, {})
        self.pool.ImportVApp.assert_not_called()
        with tarfile.open(self.path) as archive:
            offset = archive.getmember("appliance-1.vmdk").offset_data
        with self.path.open("r+b") as file:
            file.seek(offset)
            file.write(b"!")
        with self.assertRaisesRegex(SessionError, "checksum"):
            self.deploy()
        self.lease.Abort.assert_called_once()
        self.vm.Destroy_Task.assert_not_called()

    def test_invalid_archives(self):
        for path, data in [("../bad.ovf", XML.encode()), ("bad.ovf", b"<!DOCTYPE x><x/>"),
                           ("bad.ovf", XML.encode()), ("bad.ovf", b"not XML")]:
            with tarfile.open(self.path, "w") as archive:
                item = tarfile.TarInfo(path)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
            with self.assertRaises(SessionError):
                asyncio.run(transfers.ova_inspect(str(self.path)))
        self.path.write_bytes(b"not tar")
        with self.assertRaises(SessionError):
            self.deploy()

    def test_interrupt_and_pin(self):
        self.server.payload = DATA[:10]
        with self.assertRaisesRegex(SessionError, "Incomplete"):
            self.export()
        self.lease.Abort.assert_called_once()
        self.device.sslCertificate = None
        self.device.sslThumbprint = "0" * 64
        with self.assertRaisesRegex(SessionError, "certificate"):
            self.export()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_power_and_publication_race(self):
        self.power.return_value[self.vm]["runtime.powerState"] = "poweredOn"
        with self.assertRaisesRegex(SessionError, "Power off"):
            self.export()
        self.vm.ExportVm.assert_not_called()
        self.power.return_value[self.vm]["runtime.powerState"] = "poweredOff"
        self.lease.Complete.side_effect = lambda: self.path.write_bytes(b"original")
        with self.assertRaisesRegex(SessionError, "already exists"):
            self.export()
        self.assertEqual(self.path.read_bytes(), b"original")
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_host_checksum_mismatch(self):
        self.lease.GetManifest.return_value[0].checksum = "0" * 64
        with self.assertRaisesRegex(SessionError, "checksum"):
            self.export()
        self.lease.Abort.assert_called_once()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_expiry_and_unknown_abort(self):
        self.lease.state = "error"
        with self.assertRaisesRegex(SessionError, "expired"):
            self.export()
        self.lease.state = "ready"
        self.lease.Abort.side_effect = IOError("private")
        self.server.payload = b""
        with self.assertRaisesRegex(SessionError, "outcome unknown") as error:
            self.export()
        self.assertNotIn("private", str(error.exception))
        self.lease.Complete.assert_not_called()

    def test_heartbeat_failure(self):
        self.lease.info.leaseTimeout = 1
        pulse = Event()

        def fail(percent):
            if percent:
                pulse.set()
                raise IOError("private")

        self.lease.Progress.side_effect = fail
        with self.assertRaisesRegex(SessionError, "expired"):
            with ova.active(self.lease, Event()) as (_, progress):
                progress.sent = progress.total // 2
                self.assertTrue(pulse.wait(3))
        self.lease.Progress.assert_called_with(50)
        self.lease.Abort.assert_called_once()
        self.lease.Complete.assert_not_called()

    def test_lost_completion_response(self):
        def lost_response():
            self.lease.state = "done"
            raise ConnectionError("private")

        self.lease.Complete.side_effect = lost_response
        self.export()
        self.lease.Complete.assert_called_once()
        self.lease.Abort.assert_not_called()
        self.assertTrue(self.path.exists())

    def test_cancel_waits_for_lease(self):
        entered, release = Event(), Event()

        def pending():
            entered.set()
            release.wait(5)
            return self.lease

        self.vm.ExportVm.side_effect = pending

        async def run():
            key = (await transfers.ova_export("vm", str(self.path)))["job_id"]
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            cancellation = asyncio.create_task(transfers.job_cancel(key))
            await asyncio.sleep(.05)
            self.assertEqual((await transfers.job_status(key))["state"], "running")
            release.set()
            self.assertEqual((await cancellation)["state"], "cancelled")

        asyncio.run(run())
        self.lease.Abort.assert_called_once()
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
