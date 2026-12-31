"""Register a separate guest default interactively for one vCenter."""
import argparse
import getpass
import hashlib
import json
import re
import secrets
import sqlite3
import time
import warnings
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from uuid import UUID

from local_profile import native_store, normalized_url, profile_path

REFERENCE = r"native:[0-9a-f]{32}"
UUID_PATTERN = r"[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}"
ERROR = "Native guest default or binding unavailable, expired, conflicting or mismatched."


def check_uuid(value):
    if not re.fullmatch(UUID_PATTERN, value) or not UUID(value).int:
        raise ValueError(ERROR)
    return value


def target(url, vcenter_uuid):
    key = normalized_url(url) + "\n" + check_uuid(vcenter_uuid)
    return "vmware-vsphere/guest-default/" + hashlib.sha256(key.encode()).hexdigest(), "default"


def register(url, vcenter_uuid, username, password):
    if not username.strip() or not password or "\0" in username + password:
        raise ValueError(ERROR)
    key = target(url, vcenter_uuid)
    entry = json.dumps([secrets.token_hex(16), username, password])
    store = native_store()
    store.set_password(*key, entry)
    if store.get_password(*key) != entry:
        raise ValueError(ERROR)


def read_default(url, vcenter_uuid):
    raw = native_store().get_password(*target(url, vcenter_uuid))
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError(ERROR)
    revision, user, password = values
    if (not re.fullmatch("[0-9a-f]{32}", revision) or not isinstance(user, str)
            or not user.strip() or not isinstance(password, str) or not password or "\0" in user + password):
        raise ValueError(ERROR)
    return revision, user, password


def identity(si, vm, url, vm_id):
    config = vm.config
    if vm._moId != vm_id:
        raise ValueError(ERROR)
    return (normalized_url(url), check_uuid(si.content.about.instanceUuid), vm_id,
            check_uuid(config.uuid), check_uuid(config.instanceUuid))


def status(si, vm, url, vm_id):
    actual = identity(si, vm, url, vm_id)
    try:
        read_default(*actual[:2])
    except Exception:
        available = False
    else:
        available = True
    return dict(zip(("url", "vcenter_uuid", "vm_id", "bios_uuid", "instance_uuid"), actual),
                available=available)


@contextmanager
def bindings():
    # Serialize conflict checks across MCP processes. Store only non-secret pins.
    path = profile_path().with_name("guest-bindings.sqlite3")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS bindings (
            ref TEXT PRIMARY KEY, url TEXT, vc TEXT, vm TEXT, bios TEXT COLLATE NOCASE,
            instance TEXT COLLATE NOCASE, revision TEXT, expires REAL,
            UNIQUE(url, vc, vm), UNIQUE(url, vc, bios), UNIQUE(url, vc, instance))""")
        yield db


def bind(si, vm, url, vm_id, expected_url, vcenter_uuid, bios_uuid, instance_uuid, ttl_seconds):
    expected = (normalized_url(expected_url), vcenter_uuid, vm_id, bios_uuid, instance_uuid)
    if identity(si, vm, url, vm_id) != expected or not 1 <= ttl_seconds <= 86400:
        raise ValueError(ERROR)
    ref = "native:" + secrets.token_hex(16)
    with bindings() as db:
        revision = read_default(*expected[:2])[0]
        if identity(si, vm, url, vm_id) != expected:
            raise ValueError(ERROR)
        now = time.time()
        expires = now + ttl_seconds
        db.execute("DELETE FROM bindings WHERE expires <= ? OR (url=? AND vc=? AND revision<>?)",
                   (now, *expected[:2], revision))
        db.execute("INSERT INTO bindings VALUES (?,?,?,?,?,?,?,?)", (ref, *expected, revision, expires))
    return {"vm_id": vm_id, "credential_ref": ref,
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat()}


def resolve(si, vm, url, vm_id, ref):
    try:
        actual = identity(si, vm, url, vm_id)
        with bindings() as db:
            row = db.execute("SELECT url,vc,vm,bios,instance,revision,expires FROM bindings WHERE ref=?",
                             (ref,)).fetchone()
        if not row or row[:5] != actual or row[6] <= time.time():
            raise ValueError
        revision, user, password = read_default(*actual[:2])
        if revision != row[5] or identity(si, vm, url, vm_id) != actual:
            raise ValueError
        with bindings() as db:
            if not db.execute("SELECT 1 FROM bindings WHERE ref=? AND expires>?", (ref, time.time())).fetchone():
                raise ValueError
        return user, password
    except Exception:
        raise ValueError(ERROR) from None


def release(vm_id, ref):
    with bindings() as db:
        deleted = db.execute("DELETE FROM bindings WHERE vm=? AND ref=?", (vm_id, ref)).rowcount
    return {"vm_id": vm_id, "released": deleted == 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("vcenter_uuid")
    args = parser.parse_args()
    try:
        target(args.url, args.vcenter_uuid)
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            register(args.url, args.vcenter_uuid, getpass.getpass("Guest username: "),
                     getpass.getpass("Guest password: "))
    except Exception:
        raise SystemExit("Could not verify guest default. Check endpoint, UUID, terminal and native store.") from None
    print("Native guest default saved and verified.")


if __name__ == "__main__":
    main()
