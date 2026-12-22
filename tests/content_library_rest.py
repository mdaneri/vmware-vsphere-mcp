"""Modern Automation REST binding fixtures. No profile or live endpoint required."""
import asyncio
import io
import json
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import backend
import content_library as library
import sessions
import transfers

LIB = "/api/content/library"
ITEM = LIB + "/item"
UPDATE = ITEM + "/update-session"
OVF = "/api/vcenter/ovf/library-item"


class Library(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = sessions.Config(urlsplit("https://vc.invalid/sdk"), "user", "pass", "", None, None)
        self.config = self.enterContext(patch.object(sessions.Config, "load", return_value=config))
        self.enterContext(patch.object(sessions.Config, "context"))
        pool = sessions.Sessions()
        self.enterContext(patch.object(backend, "sessions", pool))
        self.enterContext(patch.object(sessions.RestClient, "_send", side_effect=self.send))
        self.addCleanup(pool.close)
        self.enterContext(patch.object(library, "_uncertain", set()))
        self.calls = []
        self.items = {}
        self.fault = None
        self.logins = 0
        self.state = "ACTIVE"
        self.started = threading.Event()
        self.resume = threading.Event()
        self.ova = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.ova"
        with tarfile.open(self.ova, "w") as archive:
            for filename, size in [("example.ovf", 100), ("example.mf", 90), ("disk.vmdk", 2**20 + 12)]:
                member = tarfile.TarInfo(filename)
                member.size = size
                archive.addfile(member, io.BytesIO(b"x" * size))

    def send(self, method, path, headers, body=None):
        if path == "/api/session":
            if method == "POST":
                self.logins += 1
                return "session"
            return
        if method == "PUT":
            self.assertEqual(path, "/ticket?private=secret")
            blocks = iter(body)
            count = len(next(blocks))
            if count == 2**20:
                if self.fault == "partial":
                    raise TimeoutError("private=secret")
                if self.fault == "cancel":
                    self.started.set()
                    self.resume.wait(3)
            count += sum(len(b) for b in blocks)
            self.assertEqual(count, int(headers["Content-Length"]))
            return
        data = json.loads(body) if body else None
        self.calls.append((method, path, data))
        if path == LIB:
            return ["L"]
        if path == LIB + "/L":
            return {"name": "Test Library"}
        if path == ITEM + "?library_id=L":
            return list(self.items)
        if path == ITEM + "/I/file":
            return [{"name": "example.ovf"}]
        if path == ITEM + "/I":
            if method == "DELETE":
                del self.items["I"]
                return
            return {"name": self.items["I"], "library_id": "L"}
        if path in (ITEM, UPDATE, OVF, OVF + "/I?action=deploy"):
            self.assertTrue(headers["Client-Token"])
        if path == ITEM:
            self.assertEqual(data, dict(name="Image", type="ovf", library_id="L"))
            self.items["I"] = data["name"]
            if self.fault == "item":
                raise TimeoutError()
            return "I"
        if path == UPDATE:
            self.assertEqual(data, {"library_item_id": "I"})
            if self.fault == "session":
                raise TimeoutError()
            return "S"
        if path == UPDATE + "?library_item_id=I":
            return ["S"]
        if path == UPDATE + "/S/file":
            self.assertEqual(data["source_type"], "PUSH")
            return {"upload_endpoint": {"uri": "https://vc.invalid/ticket?private=secret"}}
        if path == UPDATE + "/S?action=complete":
            self.state = "DONE"
            if self.fault == "complete":
                raise sessions.Expired()
            return
        if path == UPDATE + "/S?action=cancel":
            self.state = "CANCELED"
            return
        if path == UPDATE + "/S":
            return {"state": self.state, "library_item_id": "I"}
        if path == OVF:
            self.items["I"] = data["create_spec"]["name"]
            if self.fault == "capture":
                raise sessions.Expired()
            return {"succeeded": True, "ovf_library_item_id": "I"}
        if path == OVF + "/I?action=deploy":
            if self.fault == "deploy":
                raise TimeoutError()
            return {"succeeded": True, "resource_id": {"id": "vm-42"}}
        self.fail((method, path))

    async def finish(self, handle):
        key = handle["job_id"]
        await transfers.jobs[key]["task"]
        return await transfers.job_status(key)

    async def upload(self):
        return await transfers.library_upload("Test Library", str(self.ova), "Image")

    async def test_paths_and_upload(self):
        self.assertEqual(await transfers.library_list(), "/Test Library")
        result = await self.finish(await self.upload())
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(self.state, "DONE")
        self.assertEqual([d["name"] for _, p, d in self.calls if p == UPDATE + "/S/file"],
                         ["example.mf", "example.ovf", "disk.vmdk"])
        self.assertEqual(await transfers.library_list("Test Library/"), "/Test Library/Image")
        self.assertEqual(await transfers.library_list("/Test Library/Image"), "/Test Library/Image/example.ovf")
        self.assertEqual(self.logins, 1)

    async def test_partial(self):
        self.fault = "partial"
        result = await self.finish(await self.upload())
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("secret", str(result))
        self.assertEqual(self.state, "CANCELED")
        self.assertFalse(self.items)

        self.fault = None
        self.assertEqual((await self.finish(await self.upload()))["state"], "completed")

    async def test_cancel(self):
        self.fault = "cancel"
        handle = await self.upload()
        self.assertTrue(await asyncio.to_thread(self.started.wait, 3))
        asyncio.get_running_loop().call_later(.05, self.resume.set)
        result = await transfers.job_cancel(handle["job_id"])
        self.assertEqual(result["state"], "cancelled", result)
        self.assertEqual(self.state, "CANCELED")
        self.assertFalse(self.items)

    async def test_lost_session(self):
        self.fault = "session"
        result = await self.finish(await self.upload())
        self.assertEqual(result["state"], "failed")
        self.assertEqual(self.state, "CANCELED")

    async def test_expired_after_completion(self):
        self.fault = "complete"
        result = await self.finish(await self.upload())
        self.assertEqual(result["result"], "I")
        self.assertEqual(self.logins, 2)
        self.assertEqual(sum(p.endswith("action=complete") for _, p, _ in self.calls), 1)

    async def test_lost_item(self):
        self.fault = "item"
        result = await self.finish(await self.upload())
        self.assertIn("Destination found (I)", result["error"])
        self.assertEqual((await self.finish(await self.upload()))["state"], "failed")
        self.assertEqual(sum(p == ITEM for _, p, _ in self.calls), 1)

    async def test_capture(self):
        with patch.object(library, "inventory", return_value="vm-1"):
            result = await self.finish(await transfers.library_capture("Test Library", "vm-1", "Image"))
        self.assertEqual(result["result"], "I")
        self.assertEqual(self.calls[-1], ("POST", OVF, {"create_spec": {"name": "Image"},
                         "source": {"type": "VirtualMachine", "id": "vm-1"}, "target": {"library_id": "L"}}))

    async def test_lost_capture(self):
        self.fault = "capture"
        with patch.object(library, "inventory", return_value="vm-1"):
            result = await self.finish(await transfers.library_capture("Test Library", "vm-1", "Image"))
        self.assertIn("Destination found (I)", result["error"])
        self.assertEqual(sum(p == OVF for _, p, _ in self.calls), 1)

    async def deploy(self, observations):
        self.items["I"] = "Image"
        target = {"folder_id": "group-1", "resource_pool_id": "resgroup-2"}
        with (patch.object(library, "placement", return_value=(target, "ds-3", {"LAN": "network-4"})),
              patch.object(library, "deployed", side_effect=observations)):
            result = await self.finish(await transfers.library_deploy(
                "/Test Library/Image", "New VM", "store", "pool", "folder", {"LAN": "target"}, {"key": "value"}))
        return result

    async def test_placement(self):
        self.assertEqual((await self.deploy([[]]))["result"], "vm-42")
        data = self.calls[-1][2]
        self.assertEqual(data["target"], {"folder_id": "group-1", "resource_pool_id": "resgroup-2"})
        spec = data["deployment_spec"]
        self.assertTrue(spec["accept_all_EULA"])
        self.assertEqual(spec["network_mappings"], {"LAN": "network-4"})
        self.assertEqual(spec["default_datastore_id"], "ds-3")
        self.assertEqual(spec["additional_parameters"][0]["properties"], [{"id": "key", "value": "value"}])

    async def test_lost_deployment(self):
        self.fault = "deploy"
        self.assertIn("Destination found (vm-42)", (await self.deploy([[], ["vm-42"]]))["error"])
        self.assertIn("already exists", (await self.deploy([["vm-42"]]))["error"])
        self.assertEqual(sum(p.startswith(OVF) for _, p, _ in self.calls), 1)

    async def test_invisible_deployment_does_not_resubmit(self):
        self.fault = "deploy"
        self.assertIn("outcome unknown", (await self.deploy([[], []]))["error"])
        self.assertIn("outcome unknown", (await self.deploy([[]]))["error"])
        self.assertEqual(sum(p.startswith(OVF) for _, p, _ in self.calls), 1)

    def test_configuration_change_stops_transfer(self):
        with backend.sessions.transfer():
            self.config.return_value = sessions.Config(urlsplit("https://other.invalid"), "user", "pass",
                                                       "", None, None)
            with self.assertRaisesRegex(sessions.SessionError, "configuration changed"):
                library.request("POST", library.ITEM, body={})
        self.assertEqual(self.calls, [])

    def test_shutdown_allows_cleanup_only_inside_transfer(self):
        with backend.sessions.transfer():
            backend.sessions.stopping.set()
            self.assertEqual(library.list_path(None), "/Test Library")
        with self.assertRaisesRegex(sessions.SessionError, "shutting down"):
            library.list_path(None)

    def test_upload_origin(self):
        with backend.sessions.lease("rest") as client:
            for uri in ("http://vc.invalid/", "https://other.invalid/", "https://vc.invalid:444/"):
                with self.assertRaises(sessions.SessionError):
                    client.upload(uri, [], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
