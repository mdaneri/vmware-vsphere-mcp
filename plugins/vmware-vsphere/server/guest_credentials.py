"""Register a guest credential reference in the current user's native credential store."""
import argparse
import getpass
import hashlib
import json
import re
import warnings
from urllib.parse import urlsplit

from local_profile import native_store, normalized_url

VM_ID_PATTERN = r"vm-[0-9]+"
REFERENCE_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"


def scope(url, vm_id, reference):
    if not re.fullmatch(VM_ID_PATTERN, vm_id) or not re.fullmatch(REFERENCE_PATTERN, reference):
        raise ValueError("Supply a VirtualMachine ID and a guest credential reference of up to 64 letters, digits, dots, underscores or hyphens.")
    endpoint = urlsplit(normalized_url(url))
    identity = json.dumps([endpoint.hostname, endpoint.port or 443, vm_id])
    service = "vmware-vsphere/guest/" + hashlib.sha256(identity.encode()).hexdigest()
    return service, reference


def resolve(url, vm_id, reference):
    target = scope(url, vm_id, reference)
    try:
        entry = native_store().get_password(*target)
    except Exception:
        raise ValueError("The native guest credential store is unavailable or locked.") from None
    if entry is None:
        raise ValueError("Guest credential reference is missing for this vCenter and VM. Register it with guest_credentials.py.")
    try:
        values = json.loads(entry)
        if not isinstance(values, list) or len(values) != 2:
            raise ValueError
        username, password = values
        if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Guest credential reference is invalid. Register it again with guest_credentials.py.") from None
    return username, password


def register(url, vm_id, reference, username, password):
    target = scope(url, vm_id, reference)
    if not username.strip() or not password:
        raise ValueError("Both the guest username and password are required.")
    entry = json.dumps([username, password])
    try:
        store = native_store()
        store.set_password(*target, entry)
        if store.get_password(*target) != entry:
            raise ValueError
    except Exception:
        raise ValueError("Could not save and verify the guest credential in the native store.") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vcenter_url", help="Configured vCenter HTTPS URL")
    parser.add_argument("vm_id", help="VirtualMachine ID from inventory, such as vm-123")
    parser.add_argument("reference", help="Operator-chosen alias for this guest account")
    args = parser.parse_args()
    try:
        scope(args.vcenter_url, args.vm_id, args.reference)
        # Require a controlling terminal so getpass cannot fall back to echoed input.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            username = getpass.getpass("Guest username: ")
            password = getpass.getpass("Guest password: ")
        register(args.vcenter_url, args.vm_id, args.reference, username, password)
    except getpass.GetPassWarning:
        raise SystemExit("Run credential registration in an interactive terminal.") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("Guest credential reference saved and verified in the native store.")


if __name__ == "__main__":
    main()
