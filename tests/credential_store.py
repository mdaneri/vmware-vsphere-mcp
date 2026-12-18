"""Exercise a real native keyring with a unique dummy account and temporary profile."""
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
from local_profile import configure, local_credentials, native_store, service

with tempfile.TemporaryDirectory() as tmp:
    os.environ["VSPHERE_CONFIG_DIR"] = tmp
    user = uuid.uuid4().hex
    secret = uuid.uuid4().hex
    url = "https://vc.invalid/sdk"
    try:
        path = configure(url, user, secret)
        profile = json.loads(path.read_text())
        assert profile["authentication"] == "local"
        assert secret not in path.read_text()
        assert local_credentials() == {"GOVC_URL":url, "GOVC_USERNAME":user, "GOVC_PASSWORD":secret}
        print("Native credential round trip passed:", type(native_store()).__module__)
    finally:
        store = native_store()
        if store.get_password(service(url, user), user):
            store.delete_password(service(url, user), user)
