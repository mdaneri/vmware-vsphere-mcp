"""Exercise guest tools with pyVmomi fixtures and a disposable loopback HTTPS endpoint."""
import json
import os
import shlex
import ssl
import sys
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from pyVmomi import vim
from simulator import certificate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
# Keep backend import independent of the installed plugin profile.
with patch.dict(os.environ, {"GOVC_URL": "https://vc.invalid/sdk"}):
    import guest_credentials
    import guest_default
    import guest_ops as ops

SERVER = "https://vc.invalid/sdk"
VM_ID = "vm-123"
REF = "test-operator"
USER, SECRET = "synthetic-guest-user", "synthetic-guest-secret"
DATA = b"synthetic configuration\x00\xff"


def read_property(obj, path):
    for part in path.split("."):
        obj = getattr(obj, part)
    return obj


class GuestOperationsTest(unittest.TestCase):
    def setUp(self):
        self.vm = SimpleNamespace(
            runtime=SimpleNamespace(powerState="poweredOn", host=None),
            guest=vim.vm.GuestInfo(guestState="running", guestFamily="linuxGuest",
                                   toolsRunningStatus="guestToolsRunning", guestOperationsReady=True),
        )
        self.managers = SimpleNamespace(authManager=Mock(), fileManager=Mock(), processManager=Mock())
        self.si = SimpleNamespace(_stub=object(), content=SimpleNamespace(guestOperationsManager=self.managers))
        self.store = Mock()
        self.store.get_password.side_effect = lambda *key: self.entries.get(key)
        self.entries = {}
        self.store.set_password.side_effect = lambda service, name, value: self.entries.update({(service, name): value})
        self.enterContext(patch.object(guest_credentials, "native_store", return_value=self.store))
        self.enterContext(patch.object(ops, "session", side_effect=lambda: nullcontext(self.si)))
        self.enterContext(patch.object(ops, "endpoint", return_value=urlsplit(SERVER)))
        self.enterContext(patch.object(ops, "properties", side_effect=lambda si, obj, *paths: {
            path: read_property(obj, path) for path in paths
        }))
        self.vm_reference = self.enterContext(patch.object(ops.vim, "VirtualMachine", return_value=self.vm))
        guest_credentials.register(SERVER, VM_ID, REF, USER, SECRET)

    def assert_guest_call(self, method):
        kwargs = method.call_args.kwargs
        self.assertIs(kwargs["vm"], self.vm)
        self.assertEqual((kwargs["auth"].username, kwargs["auth"].password), (USER, SECRET))
        self.assertIs(kwargs["auth"].interactiveSession, False)
        return kwargs

    def default_setup(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(guest_default, "profile_path", return_value=directory / "profile.json"))
        self.enterContext(patch.object(guest_default, "native_store", return_value=self.store))
        self.vm._moId = VM_ID
        self.vm.config = SimpleNamespace(uuid="11111111-1111-1111-1111-111111111111",
                                         instanceUuid="22222222-2222-2222-2222-222222222222")
        self.si.content.about = SimpleNamespace(instanceUuid="33333333-3333-3333-3333-333333333333")
        pins = ops.guest_default_status(VM_ID)
        self.assertFalse(pins.pop("available"))
        guest_default.register(SERVER, pins["vcenter_uuid"], USER, SECRET)
        self.assertEqual(ops.guest_default_status(VM_ID), dict(pins, available=True))
        return directory, pins

    def test_two_native_bindings_and_scoped_release(self):
        directory, pins = self.default_setup()
        first = ops.guest_default_bind(**pins, ttl_seconds=300)
        ref = first["credential_ref"]
        self.assertRegex(ref, "^" + guest_default.REFERENCE + "$")
        self.assertTrue(ops.guest_status(VM_ID, ref)["authenticated"])
        self.assert_guest_call(self.managers.authManager.ValidateCredentialsInGuest)
        self.managers.processManager.ListProcessesInGuest.return_value = []
        ops.guest_process_list(VM_ID, ref)
        self.assert_guest_call(self.managers.processManager.ListProcessesInGuest)
        self.vm._moId = "vm-456"
        self.vm.config.uuid = "44444444-4444-4444-4444-444444444444"
        with self.assertRaises(ops.GuestError):
            ops.guest_default_bind(**dict(pins, vm_id="vm-456", bios_uuid=self.vm.config.uuid), ttl_seconds=300)
        self.vm.config.instanceUuid = "55555555-5555-5555-5555-555555555555"
        second = ops.guest_default_bind(**dict(pins, vm_id="vm-456", bios_uuid=self.vm.config.uuid,
                                               instance_uuid=self.vm.config.instanceUuid), ttl_seconds=300)
        self.assertFalse(ops.guest_status("vm-456", ref)["authenticated"])
        self.assertFalse(ops.guest_default_release("vm-456", ref)["released"])
        self.assertTrue(ops.guest_default_release(VM_ID, ref)["released"])
        self.assertFalse(ops.guest_default_release(VM_ID, ref)["released"])
        self.assertTrue(ops.guest_status("vm-456", second["credential_ref"])["authenticated"])
        self.assertEqual(self.store.set_password.call_count, 2)  # legacy alias and one default
        for value in (USER, SECRET):
            self.assertNotIn(value, str((first, second, pins)))
            for path in directory.iterdir():
                self.assertNotIn(value.encode(), path.read_bytes())

    def test_native_refusals(self):
        _, pins = self.default_setup()
        for key, value in pins.items():
            changed = {"url": SERVER + "/other", "vm_id": "vm-2"}.get(key, "99999999-9999-9999-9999-999999999999")
            with self.assertRaises(ops.GuestError):
                ops.guest_default_bind(**dict(pins, **{key: changed}), ttl_seconds=60)
        ref = ops.guest_default_bind(**pins, ttl_seconds=60)["credential_ref"]
        for obj, field in [(self.si.content.about, "instanceUuid"), (self.vm.config, "uuid"),
                           (self.vm.config, "instanceUuid"), (self.vm, "_moId")]:
            with patch.object(obj, field, "99999999-9999-9999-9999-999999999999"):
                self.assertFalse(ops.guest_status(VM_ID, ref)["authenticated"])
        with patch.object(guest_default.time, "time", return_value=4102444800):
            self.assertFalse(ops.guest_status(VM_ID, ref)["authenticated"])
        guest_default.register(SERVER, pins["vcenter_uuid"], USER, SECRET)
        self.assertFalse(ops.guest_status(VM_ID, ref)["authenticated"])
        del self.entries[guest_default.target(SERVER, pins["vcenter_uuid"])]
        with self.assertRaises(ops.GuestError):
            ops.guest_default_bind(**pins, ttl_seconds=60)
        self.assertFalse(ops.guest_status(VM_ID, ref)["authenticated"])
        self.managers.authManager.ValidateCredentialsInGuest.assert_not_called()
        self.assertTrue(ops.guest_status(VM_ID, REF)["authenticated"])
        self.store.get_password.side_effect = RuntimeError(SECRET)
        self.assertFalse(ops.guest_default_status(VM_ID)["available"])
        self.assertNotIn(SECRET, str(ops.guest_status(VM_ID, ref)))

    def test_release_during_native_read(self):
        _, pins = self.default_setup()
        ref = ops.guest_default_bind(**pins, ttl_seconds=60)["credential_ref"]

        def read(*key):
            ops.guest_default_release(VM_ID, ref)
            return self.entries[key]

        self.store.get_password.side_effect = read
        self.assertFalse(ops.guest_status(VM_ID, ref)["authenticated"])
        self.managers.authManager.ValidateCredentialsInGuest.assert_not_called()

    def test_status_and_reference_scope(self):
        validate = self.managers.authManager.ValidateCredentialsInGuest
        self.assertIsNone(ops.guest_status(VM_ID)["authenticated"])
        validate.assert_not_called()
        self.assertTrue(ops.guest_status(VM_ID, REF)["authenticated"])
        self.assert_guest_call(validate)
        self.vm_reference.assert_called_with(VM_ID, self.si._stub)
        self.assertEqual(guest_credentials.resolve("https://VC.INVALID:443/", VM_ID, REF), (USER, SECRET))
        for url, vm in ((SERVER, "vm-124"), ("https://other.invalid", VM_ID)):
            with self.assertRaisesRegex(ValueError, "reference is missing"):
                guest_credentials.resolve(url, vm, REF)
        missing = ops.guest_status(VM_ID, "unknown")
        self.assertFalse(missing["ready"])
        self.assertIn("reference is missing", missing["error"])
        validate.side_effect = vim.fault.InvalidGuestLogin(msg=f"{USER}:{SECRET}")
        invalid = ops.guest_status(VM_ID, REF)
        self.assertFalse(invalid["ready"])
        self.assertIn("guest rejected", invalid["error"])
        self.assertNotIn(SECRET, json.dumps(invalid))
        self.vm.guest.guestOperationsReady = False
        with self.assertRaisesRegex(ValueError, "VMware Tools is unavailable"):
            ops.guest_process_list(VM_ID, REF)
        self.managers.processManager.ListProcessesInGuest.assert_not_called()

    def test_file_listing_uses_sdk_pagination(self):
        sdk = vim.vm.guest.FileManager
        listing = self.managers.fileManager.ListFilesInGuest
        listing.return_value = sdk.ListFileInfo(remaining=7, files=[
            sdk.FileInfo(path="/etc/example", type="file", size=5, attributes=sdk.FileAttributes()),
            sdk.FileInfo(path="/etc/other", type="directory", size=0, attributes=sdk.FileAttributes()),
        ])
        page = ops.guest_file_list(VM_ID, REF, "/etc", offset=4, limit=2)
        self.assertEqual(page["next_offset"], 6)
        self.assertEqual(page["remaining"], 7)
        self.assertEqual([entry["type"] for entry in page["entries"]], ["file", "directory"])
        self.assertEqual(self.assert_guest_call(listing)["filePath"], "/etc")
        self.assertEqual(listing.call_args.kwargs["index"], 4)
        self.assertEqual(listing.call_args.kwargs["maxResults"], 2)
        with self.assertRaisesRegex(ValueError, "absolute path"):
            ops.guest_file_list(VM_ID, REF, "./relative")
        listing.side_effect = vim.fault.NoPermission(msg=SECRET)
        with self.assertRaisesRegex(ValueError, "lacks a required privilege"):
            ops.guest_file_list(VM_ID, REF, "/etc")

    def test_process_lifecycle_and_quoting(self):
        process = self.managers.processManager
        process.StartProgramInGuest.return_value = 448
        args = ["", "literal spaces", '"quote"', "literal $ value"]
        result = ops.guest_process_start(VM_ID, REF, "/usr/bin/example tool", args, "/tmp")
        self.assertEqual(result, {"vm_id": VM_ID, "pid": 448})
        spec = self.assert_guest_call(process.StartProgramInGuest)["spec"]
        self.assertEqual(spec.programPath, "/usr/bin/example tool")
        self.assertEqual(spec.workingDirectory, "/tmp")
        self.assertEqual(shlex.split(spec.arguments), args)
        with self.assertRaisesRegex(ValueError, "may expand"):
            ops.guest_process_start(VM_ID, REF, "/usr/bin/$example", [])
        now = datetime.now(timezone.utc)
        row = vim.vm.guest.ProcessManager.ProcessInfo(name="example", pid=448, owner=USER, cmdLine=SECRET, startTime=now)
        process.ListProcessesInGuest.return_value = [row]
        self.assertIsNone(ops.guest_process_list(VM_ID, REF)["processes"][0]["exit_code"])
        self.assertIsNone(process.ListProcessesInGuest.call_args.kwargs["pids"])
        row.endTime, row.exitCode = now, 0
        completed, = ops.guest_process_list(VM_ID, REF, pid=448)["processes"]
        self.assertEqual(completed["exit_code"], 0)
        self.assertNotIn(SECRET, str(completed))
        self.assertNotIn(USER, str(completed))
        self.assertEqual(self.assert_guest_call(process.ListProcessesInGuest)["pids"], [448])
        ops.guest_process_stop(VM_ID, REF, 448)
        self.assertEqual(self.assert_guest_call(process.TerminateProcessInGuest)["pid"], 448)
        self.vm.guest.guestFamily = "windowsGuest"
        ops.guest_process_start(VM_ID, REF, r"C:\Program Files\example.exe", ["", "has space", "plain"])
        spec = process.StartProgramInGuest.call_args.kwargs["spec"]
        self.assertEqual(spec.arguments, '"" "has space" plain')

    def test_file_transfers_preserve_destinations_and_verify_tls(self):
        requests = []
        payload = {"data": DATA, "status": 200}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                requests.append(("GET", self.path))
                self.send_response(payload["status"])
                self.send_header("Location", "/do-not-follow")
                self.send_header("Content-Length", str(len(payload["data"])))
                self.end_headers()
                self.wfile.write(payload["data"])

            def do_PUT(self):
                requests.append(("PUT", self.path, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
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
        host_certificate = SimpleNamespace(certificate=(directory / "cert.pem").read_bytes())
        self.vm.runtime.host = SimpleNamespace(config=host_certificate)
        target = "/guestFile?ticket=synthetic-ticket"
        ticket = f"https://127.0.0.1:{server.server_port}{target}"
        files = self.managers.fileManager
        files.InitiateFileTransferToGuest.return_value = ticket
        info = vim.vm.guest.FileManager.FileTransferInformation(
            url=ticket, size=len(DATA), attributes=vim.vm.guest.FileManager.FileAttributes(),
        )
        files.InitiateFileTransferFromGuest.return_value = info
        source, destination = directory / "source", directory / "destination"
        source.write_bytes(DATA)
        self.assertEqual(ops.guest_file_upload(VM_ID, REF, str(source), "/tmp/config")["size_bytes"], len(DATA))
        upload = self.assert_guest_call(files.InitiateFileTransferToGuest)
        self.assertEqual(upload["guestFilePath"], "/tmp/config")
        self.assertFalse(upload["overwrite"])
        ops.guest_file_download(VM_ID, REF, "/tmp/config", str(destination))
        self.assertEqual(self.assert_guest_call(files.InitiateFileTransferFromGuest)["guestFilePath"], "/tmp/config")
        self.assertEqual(destination.read_bytes(), DATA)
        self.assertEqual(requests, [("PUT", target, DATA), ("GET", target)])
        with self.assertRaisesRegex(ValueError, "destination already exists"):
            ops.guest_file_download(VM_ID, REF, "/tmp/config", str(destination))
        self.assertEqual(len(requests), 2)
        payload["data"] = b"short"
        with self.assertRaisesRegex(ValueError, "did not match the size"):
            ops.guest_file_download(VM_ID, REF, "/tmp/config", str(destination), overwrite=True)
        self.assertEqual(destination.read_bytes(), DATA)
        self.assertEqual(list(directory.glob(".vsphere-guest-*")), [])
        payload["status"] = 302
        with self.assertRaisesRegex(ValueError, "HTTP 302") as error:
            ops.guest_file_download(VM_ID, REF, "/tmp/config", str(destination), overwrite=True)
        self.assertNotIn("synthetic-ticket", str(error.exception))
        self.assertEqual(len(requests), 4)
        host_certificate.certificate = None
        with self.assertRaisesRegex(ValueError, "did not provide"):
            ops.guest_file_download(VM_ID, REF, "/tmp/config", str(destination), overwrite=True)
        self.assertEqual(len(requests), 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
