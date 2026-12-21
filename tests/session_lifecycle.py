"""No vCenter or installed profile required."""
import asyncio
import os
import ssl
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from pyVmomi import vim, vmodl
from simulator import certificate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
ENV = dict(GOVC_URL="https://vc.invalid/sdk", GOVC_USERNAME="fixture", GOVC_PASSWORD="secret",
           GOVC_DATACENTER="test")
with patch.dict(os.environ, ENV):
    import backend
    import boot_order
    import vm_creation
    import networks
    import sessions
    import trust


class Lifecycle(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, dict(ENV, VSPHERE_CONFIG_DIR=directory)))
        for key in ("VCENTER_USER", "VCENTER_URL", "VCENTER_PASSWORD", "GOVC_TLS_CA_CERTS"):
            os.environ.pop(key, None)
        self.connect = self.enterContext(patch.object(sessions, "SmartConnect", side_effect=lambda **kw: Mock()))
        self.logout = self.enterContext(patch.object(sessions, "Disconnect"))
        self.context_patch = patch.object(sessions.Config, "context")
        self.context = self.context_patch.start()
        self.addCleanup(self.context_patch.stop)
        self.pool = sessions.Sessions()
        self.enterContext(patch.object(backend, "sessions", self.pool))
        self.addCleanup(self.pool.close)

    def borrow(self):
        with backend.session() as si:
            return si

    def test_reuse_and_concurrent_refresh(self):
        gate = threading.Barrier(8, timeout=5)
        first = self.borrow()
        self.assertIs(first, self.borrow())

        @sessions.sdk(read=True)
        def read():
            with backend.session() as si:
                if si is first:
                    gate.wait()
                    raise vim.fault.NotAuthenticated(msg="secret")
                return si

        with ThreadPoolExecutor(8) as executor:
            results = list(executor.map(lambda _: read(), range(8)))
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual(self.context.call_count, 1)
        self.assertTrue(all(item is self.borrow() for item in results))
        self.logout.assert_called_once_with(first)

    def test_read_retry_limit_and_sanitized_faults(self):
        @sessions.sdk(read=True)
        def read(error):
            with backend.session():
                raise error

        with self.assertRaisesRegex(ValueError, "expired again"):
            read(vim.fault.NotAuthenticated(msg="secret"))
        self.assertEqual(self.connect.call_count, 2)
        msg = "secret https://example.invalid/?ticket=private"
        for fault in (vim.fault.NoPermission(msg=msg), ValueError(msg), TimeoutError(msg)):
            with self.assertRaises(ValueError) as caught:
                read(fault)
            self.assertNotRegex(str(caught.exception), "secret|ticket|private")

    def test_created_vm_verification_fault(self):
        folder, vm = Mock(), Mock()
        vm._moId = "vm-42"
        type(vm).config = PropertyMock(side_effect=vmodl.fault.SystemError(msg="secret"))
        folder.CreateVM_Task.return_value.info = Mock(state="success", result=vm)
        with (patch.object(vm_creation, "vm_folder", return_value=(folder, Mock())),
              patch.object(vm_creation, "inventory_objects"),
              patch.object(vm_creation, "select"),
              patch.object(vm_creation, "placement_host"),
              patch.object(vm_creation, "browse", return_value=[{"path": "boot.iso"}]),
              patch.object(vm_creation, "config_spec"),
              self.assertRaisesRegex(sessions.SessionError, "creation completed.*vm-42.*verification failed") as error):
            vm_creation.create_with_iso("test", "ds", "pool", "folder", "net", 1, 512, 8, "guest",
                                        "ds", "boot.iso", None)
        folder.CreateVM_Task.assert_called_once()
        self.assertNotRegex(str(error.exception), "secret|rejected")

    def test_boot_order_verification_fault(self):
        vm = Mock()
        vm._GetMoId.return_value = "vm-43"
        vm.ReconfigVM_Task.return_value.info = Mock(state="success")
        config = vim.vm.ConfigInfo(changeVersion="1", hardware=vim.vm.VirtualHardware())
        for fault in (vmodl.fault.SystemError, vim.fault.NotAuthenticated):
            with (patch.object(boot_order, "resolve_vm", return_value=vm),
                  patch.object(boot_order, "vm_state", side_effect=[(config, "poweredOff"), fault(msg="secret")]),
                  self.assertRaisesRegex(sessions.SessionError, "change completed.*vm-43.*verification failed") as error):
                boot_order.boot_order("vm-43", [])
            vm.ReconfigVM_Task.assert_called_once()
            vm.ReconfigVM_Task.reset_mock()
            self.assertNotRegex(str(error.exception), "secret|rejected")
        self.assertNotIn("soap", self.pool.clients)

    def test_no_resubmission_after_lost_task_response(self):
        with patch.object(networks.vim, "DistributedVirtualSwitch") as switch:
            submit = switch.return_value.Destroy_Task
            for error in (vim.fault.NotAuthenticated(), TimeoutError("secret")):
                task = Mock()
                type(task).info = PropertyMock(side_effect=error)
                submit.return_value = task
                with self.assertRaisesRegex(ValueError, "outcome unknown"):
                    networks.distributed_network_remove("switch", "dvs-1")
                submit.assert_called_once()
                submit.reset_mock()

    def test_login_failure_is_shared_and_rotation_clears_it(self):
        self.connect.side_effect = RuntimeError("secret")
        def attempt(_):
            with self.assertRaisesRegex(ValueError, "login failed") as caught:
                self.borrow()
            self.assertNotIn("secret", str(caught.exception))
        with ThreadPoolExecutor(8) as executor:
            list(executor.map(attempt, range(16)))
        self.connect.assert_called_once()
        self.connect.side_effect = None
        os.environ["GOVC_PASSWORD"] = "changed"
        self.borrow()
        self.assertEqual(self.connect.call_args.kwargs["pwd"], "changed")

    def test_local_profile_and_launcher_aliases(self):
        for key in ENV:
            del os.environ[key]
        profile = sessions.profile_path()
        profile.write_text("{}")
        with patch.object(sessions, "local_credentials", return_value=ENV) as lookup:
            first = self.borrow()
            self.assertIs(first, self.borrow())
            lookup.assert_called_once()
            lookup.return_value = dict(ENV, GOVC_PASSWORD="rotated")
            replacement = profile.with_suffix(".tmp")
            replacement.write_text("{}")
            replacement.replace(profile)
            self.assertIsNot(first, self.borrow())
            self.assertEqual(self.connect.call_args.kwargs["pwd"], "rotated")
        os.environ.update(VCENTER_URL=ENV["GOVC_URL"], VCENTER_USER="alias", VCENTER_PASSWORD="injected")
        self.borrow()
        self.assertEqual(self.connect.call_args.kwargs["user"], "alias")

    def test_shutdown_interrupts_task_wait(self):
        started = threading.Event()
        task = Mock()
        def state():
            started.set()
            return Mock(state="running")
        type(task).info = PropertyMock(side_effect=state)

        @sessions.sdk()
        def write():
            with backend.session():
                sessions.wait_task(task)

        with ThreadPoolExecutor(1) as executor:
            result = executor.submit(write)
            self.assertTrue(started.wait(2))
            self.pool.close()
            with self.assertRaisesRegex(ValueError, "outcome unknown"):
                result.result(timeout=2)

    def test_idle_and_configuration_boundaries(self):
        with patch.object(sessions.time, "monotonic", return_value=10):
            old = self.borrow()
        with patch.object(sessions.time, "monotonic", return_value=911):
            self.assertIsNot(old, self.borrow())
        self.logout.assert_called_once_with(old)
        for key in ENV:
            original = sessions.endpoint()
            with backend.session() as active:
                os.environ[key] += "2"
                self.assertIsNot(active, self.borrow())
                self.assertEqual(sessions.endpoint(), original)
                self.assertNotEqual(self.logout.call_args.args[0], active)
            self.logout.assert_called_with(active)

    def test_certificate_rotation_fails_closed(self):
        url = sessions.endpoint()
        pin = trust.pin_file(url)
        pin.parent.mkdir()
        pin.write_text("first")
        with patch.object(trust, "inspect", return_value=({"sha256": "fixture"}, "first")) as inspect:
            active = self.borrow()
            inspect.return_value = ({"sha256": "fixture"}, "next")
            with self.assertRaisesRegex(ValueError, "certificate_review"):
                self.borrow()
            self.logout.assert_called_once_with(active)
            pin.write_text("next")
            self.assertIsNot(self.borrow(), active)
        self.assertEqual(self.context.call_count, 2)

    def test_shutdown_drains_and_rejects_new_work(self):
        with ThreadPoolExecutor(1) as executor:
            with backend.session() as active:
                finished = executor.submit(self.pool.close)
                with self.pool.condition:
                    self.assertTrue(self.pool.condition.wait_for(lambda: self.pool.closed, timeout=2))
                with self.assertRaisesRegex(ValueError, "shutting down"):
                    self.borrow()
                self.logout.assert_not_called()
            finished.result(timeout=2)
        self.pool.close()
        self.logout.assert_called_once_with(active)

    def test_mcp_handler_runs_on_worker(self):
        loop_thread = threading.get_ident()
        worker_threads = []

        def placement(host):
            worker_threads.append(threading.get_ident())
            return {"name": "fixture"}

        with patch.object(networks, "describe_host_placement", placement):
            asyncio.run(backend.mcp.call_tool("host_placement", {"host": "host-1"}))
        self.assertEqual(len(worker_threads), 1)
        self.assertNotEqual(loop_thread, worker_threads[0])

    def test_rest_auth_refresh_and_shutdown(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                requests.append((self.command, self.path, self.headers))
                login = self.path == "/api/session" and self.command == "POST"
                expired = len(requests) in (3, 7)
                self.send_response(401 if expired else 200)
                self.end_headers()
                self.wfile.write(b'"token"' if login else b'{}')

            do_GET = do_DELETE = do_POST = respond

        directory = Path(os.environ["VSPHERE_CONFIG_DIR"])
        certificate(directory)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(directory / "cert.pem", directory / "key.pem")
        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        os.environ.update(GOVC_URL=f"https://127.0.0.1:{server.server_port}/sdk",
                          GOVC_TLS_CA_CERTS=str(directory / "cert.pem"))
        self.context_patch.stop()

        async def exercise():
            async with backend.lifespan(None):
                soap = self.borrow()
                for _ in range(2):
                    self.assertEqual(await self.pool.rest("GET", "/api/vcenter/vm"), {})
                with self.assertRaisesRegex(ValueError, "outcome unknown"):
                    await self.pool.rest("POST", "/api/vcenter/vm", {})
                self.assertIs(soap, self.borrow())
                await self.pool.rest("GET", "/api/vcenter/vm")

        asyncio.run(exercise())
        self.assertEqual([r[0] for r in requests],
                         ["POST", "GET", "GET", "DELETE", "POST", "GET", "POST", "DELETE", "POST", "GET", "DELETE"])
        for method, path, headers in requests:
            login = (method, path) == ("POST", "/api/session")
            self.assertEqual("Authorization" in headers, login)
            self.assertEqual("vmware-api-session-id" in headers, not login)
        self.logout.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
