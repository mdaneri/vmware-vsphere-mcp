"""Local connection settings and the current user's OS credential store."""
import argparse
import getpass
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def profile_path():
    return Path(os.environ.get("VSPHERE_CONFIG_DIR", Path.home() / ".config/vmware-vsphere")) / "profile.json"


def native_store():
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        return Keyring()
    if sys.platform.startswith("linux"):
        from keyring.backends.SecretService import Keyring
        return Keyring()
    raise ValueError("Local profiles require Windows Credential Manager, macOS Keychain or Linux Secret Service.")


def normalized_url(value):
    url = urlsplit(value.strip())
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Supply an HTTPS vCenter URL without embedded credentials.")
    return urlunsplit(("https", url.netloc.lower(), url.path.rstrip("/") or "/sdk", "", ""))


def service(url, user):
    identity = normalized_url(url) + "\n" + user
    return "vmware-vsphere/" + hashlib.sha256(identity.encode()).hexdigest()


def read_profile():
    path = profile_path()
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def local_credentials():
    profile = read_profile()
    if profile.get("authentication") != "local":
        return {}
    url, user = profile["url"], profile["username"]
    password = native_store().get_password(service(url, user), user)
    if not password:
        raise RuntimeError("Missing local profile password. Run local_profile.py to configure it.")
    return {"GOVC_URL":url, "GOVC_USERNAME":user, "GOVC_PASSWORD":password}


def configure(url, user, password):
    url = normalized_url(url)
    if not user.strip() or not password:
        raise ValueError("Both username and password are required.")
    profile = read_profile()
    path = profile_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    store = native_store()
    target = service(url, user)
    store.set_password(target, user, password)
    if store.get_password(target, user) != password:
        raise RuntimeError("Credential store readback failed.")
    profile.pop("onePasswordEnvironment", None)
    profile.update(authentication="local", url=url, username=user)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        json.dump(profile, tmp, indent=2)
        tmp.write("\n")
    os.replace(tmp.name, path)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-environment", action="store_true",
                        help="Import VCENTER_URL/USER/PASSWORD or GOVC_URL/USERNAME/PASSWORD without displaying them.")
    args = parser.parse_args()
    if args.from_environment:
        values = [os.environ.get(k) or os.environ.get(alias) for k,alias in
                  (("VCENTER_URL","GOVC_URL"),("VCENTER_USER","GOVC_USERNAME"),("VCENTER_PASSWORD","GOVC_PASSWORD"))]
        if not all(values):
            raise SystemExit("The environment must supply URL, username and password.")
    else:
        values = [input("vCenter HTTPS URL: "), input("vCenter username: "), getpass.getpass("vCenter password: ")]
    saved = configure(*values)
    print("Local profile saved. Native credential store readback passed.")
