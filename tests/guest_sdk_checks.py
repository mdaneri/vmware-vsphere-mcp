"""Windows-only tests. Real local DPAPI, synthetic data, no SDK network calls."""
import asyncio
import ntsecuritycon
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import win32api
import win32con
import win32crypt
import win32security as sec
from onepassword import Client, EnvironmentSecret

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import guest_sdk as sdk


class Worker(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.file = self.root / "token"
        self.file.write_bytes(win32crypt.CryptProtectData(b"ops_synthetic", None, None, None, None, 1))
        token = sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        self.user = sec.GetTokenInformation(token, sec.TokenUser)[0]
        self.restrict()

    def restrict(self, broad=False):
        acl = sec.ACL()
        acl.AddAccessAllowedAce(sec.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, self.user)
        if broad:
            acl.AddAccessAllowedAce(sec.ACL_REVISION, ntsecuritycon.FILE_GENERIC_READ,
                                    sec.CreateWellKnownSid(sec.WinWorldSid))
        sec.SetNamedSecurityInfo(str(self.file), sec.SE_FILE_OBJECT,
            sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION |
            sec.OWNER_SECURITY_INFORMATION, self.user, None, acl, None)

    def test_file_checks(self):
        self.assertEqual(sdk.read_token(self.file), "ops_synthetic")
        with self.assertRaises(ValueError):
            sdk.read_token("relative")
        self.restrict(broad=True)
        with self.assertRaises(ValueError):
            sdk.read_token(self.file)
        self.restrict()
        for bad in [b"ops_synthetic", win32crypt.CryptProtectData(b"ops_synthetic", None, None, None, None, 5),
                    win32crypt.CryptProtectData(b"invalid", None, None, None, None, 1)]:
            self.file.write_bytes(bad)
            with self.assertRaises(ValueError):
                sdk.read_token(self.file)

    def test_sdk_contract(self):
        auth = self.enterContext(patch.object(Client, "authenticate", new_callable=AsyncMock))
        api = auth.return_value.environments
        api.get.return_value.id = "a"*26
        def fetch():
            return asyncio.run(sdk.fetch(self.file, "a"*26, "ACCOUNT"))
        valid = dict(name="ACCOUNT", concealed=True, value="synthetic")
        api.get_secret.return_value = EnvironmentSecret(**valid)
        self.assertEqual(fetch(), valid)
        api.get_secret.assert_awaited_once_with("a"*26, "ACCOUNT", reveal=True)
        for changes in [dict(name="account"), dict(concealed=False), dict(value=""), dict(value="x"*4097)]:
            api.get_secret.return_value = EnvironmentSecret(**(valid | changes))
            with self.assertRaises(ValueError):
                fetch()
        api.get.return_value.id = "b"*26
        api.get_secret.reset_mock()
        with self.assertRaises(ValueError):
            fetch()
        api.get_secret.assert_not_called()

    def test_worker_pipe(self):
        script = self.root / "worker.py"
        script.write_text("""
import os, sys, site, runpy
site.addsitedir(sys.argv[1])
from onepassword import Client, EnvironmentSecret
from unittest.mock import AsyncMock
assert 'OP_SERVICE_ACCOUNT_TOKEN' not in os.environ
assert 'synthetic' not in str(sys.argv)
Client.authenticate = AsyncMock()
api = Client.authenticate.return_value.environments
api.get.return_value.id = 'a'*26
api.get_secret.return_value = EnvironmentSecret(name='ACCOUNT', concealed=True, value='synthetic')
runpy.run_path(%r, run_name='__main__')
""" % sdk.__file__)
        with patch.dict(os.environ, OP_SERVICE_ACCOUNT_TOKEN="synthetic"):
            result = sdk.run_worker(script, [str(self.file), "a"*26, "ACCOUNT"])
        self.assertEqual(result["value"], "synthetic")
        self.restrict(broad=True)
        with self.assertRaises(ValueError):
            sdk.run_worker(script, [str(self.file), "a"*26, "ACCOUNT"])

    def test_timeout_kills_descendant(self):
        script = self.root / "hang.py"
        marker = self.root / "pid"
        script.write_text("""
import json, subprocess, sys, time
from pathlib import Path
marker = Path(json.load(sys.stdin))
child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'])
marker.write_text(str(child.pid))
time.sleep(30)
""")
        with self.assertRaises(subprocess.TimeoutExpired):
            sdk.run_worker(script, str(marker), timeout=2)
        try:
            process = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(marker.read_text()))
        except win32api.error as error:
            self.assertEqual(error.winerror, 87)
        else:
            import win32event
            self.assertEqual(win32event.WaitForSingleObject(process, 2000), win32event.WAIT_OBJECT_0)


if __name__ == "__main__":
    unittest.main()
