"""One locally reviewed, receipt-bound masked password field before Tools."""
from datetime import datetime, timezone
import hashlib
import hmac
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import time
from typing import Literal

from PIL import Image
from pydantic import StrictBool
from pyVmomi import vim

from backend import MUTATE, session, worker_tool
from guest_credentials import REFERENCE_PATTERN
import guest_environment
from installer import Target, checked, keyboard
import installer_media as iso
from isolation import require
from local_profile import profile_path
from sessions import SessionError, UnknownWrite, endpoint
from vm_console import CaptureDeadline, download

# US keyboard usage IDs 4..56, skipping Enter through Space and non-US #.
PLAIN = "abcdefghijklmnopqrstuvwxyz1234567890-=[]\\;'`,./"
SHIFT = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()_+{}|:"~<>?'
CODES = [*range(4, 40), *range(45, 50), *range(51, 57)]
KEYS = {char: (code, shifted) for shifted, chars in enumerate((PLAIN, SHIFT))
        for char, code in zip(chars, CODES, strict=True)}
KEY = secrets.token_bytes(32)
attempts = {}
uncertain_boots = set()


def encode(value):
    require(1 <= len(value) <= 64 and all(c in KEYS for c in value))
    spec = vim.vm.UsbScanCodeSpec
    return spec(keyEvents=[
        spec.KeyEvent(usbHidCode=(code << 16) | 7, modifiers=spec.ModifierType(leftShift=bool(shift)))
        for code, shift in map(KEYS.__getitem__, value)
    ])


def target(si, expected, receipt, media, ds):
    vm, config = checked(si, expected, "poweredOn")
    require(expected.host_id in media.store.hosts and vm.guest.toolsRunningStatus == "guestToolsNotRunning")
    for instance, uuid in ((True, expected.instance_uuid), (False, expected.bios_uuid)):
        require(si.content.searchIndex.FindAllByUuid(uuid=uuid, vmSearch=True, instanceUuid=instance) == [vm])
    order = config.bootOptions.bootOrder
    require(order and isinstance(order[0], vim.vm.BootOptions.BootableCdromDevice))
    drives = iso.drives(config, media, ds)
    require(len(drives) == 1 and drives == [d for d in config.hardware.device if isinstance(d, iso.D.VirtualCdrom)])
    drive = drives[0]
    binding = (receipt, expected.vm_id, expected.instance_uuid, expected.bios_uuid)
    require(binding in iso.attachments and drive.key == iso.attachments[binding]
            and drive.connectable.connected is True and drive.connectable.startConnected is True
            and drive.connectable.allowGuestControl is False)
    return vm


def frame(si, vm_id):
    data = download(si._stub, vm_id, CaptureDeadline())
    with Image.open(BytesIO(data)) as image:
        require(image.convert("RGBA").getchannel("A").getextrema() == (255, 255))
        result = BytesIO()
        rgb = image.convert("RGB")
        rgb.info.clear()
        rgb.save(result, format="PNG")
        return result.getvalue()


def approve(message, png):
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(Path(__file__).with_name("review_field.py"))],
        input=json_bytes(message) + b"\n" + png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"SystemRoot": os.environ["SystemRoot"]}, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    require(result.returncode == 0 and result.stdout == b"approved")


def json_bytes(value):
    return json.dumps(value, sort_keys=True).encode()


def prepare(si, expected, receipt, sha256, credential_ref, field):
    require(expected.boot_time and expected.power == "poweredOn")
    context = si._stub.schemeArgs["context"]
    require(context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED)
    url = endpoint().geturl()
    media = iso.receipts[receipt]
    require(media.sha256 == sha256 and media.store.vcenter_uuid == expected.vcenter_uuid
            and receipt not in iso.pending_deletes)
    ds = vim.Datastore(media.store.datastore_id, si._stub)
    vm = target(si, expected, receipt, media, ds)
    scope = (expected.vcenter_uuid, expected.instance_uuid, expected.boot_time, credential_ref)
    previous = attempts.get(scope)
    require(scope[:3] not in uncertain_boots)
    if field == "password":
        require(scope not in attempts)
    else:
        require(previous and previous[0] > time.monotonic())

    path = profile_path().with_name("guest-environments.json")
    raw = path.read_bytes()

    def credential():
        user, value = guest_environment.resolve(si, vm, url, credential_ref, installer_binding=raw)
        tag = hmac.digest(KEY, raw + json_bytes([url, expected.model_dump(), receipt, credential_ref, user, value]), "sha256")
        return user, value, tag

    user, value, tag = credential()
    spec = encode(value)
    if previous:
        require(hmac.compare_digest(previous[1], tag))
    started = time.monotonic()
    reviewed = frame(si, expected.vm_id)
    digest = hashlib.sha256(reviewed).digest()
    if previous:
        require(previous[2] != digest)
    approve(f"Authorize {field} for {ascii(user)} via {credential_ref} on {ascii(url)}\n"
            f"{expected.vm_id} / {ascii(expected.instance_uuid)} / ISO SHA-256 {sha256}\n"
            "Reject any ambiguity, echo, hidden focus or automatic advance.", reviewed)
    require(iso.owned(si, receipt, deadline=started + 120)[0] == media and time.monotonic() - started < 120)
    refreshed = time.monotonic()
    require(hmac.compare_digest(credential()[2], tag))
    vm = target(si, expected, receipt, media, ds)
    expiry = datetime.fromisoformat(json.loads(raw)[credential_ref]["expires_at"])
    captured = time.monotonic()
    require(frame(si, expected.vm_id) == reviewed)
    require(path.read_bytes() == raw and expiry > datetime.now(timezone.utc))
    now = time.monotonic()
    require(now - captured < 3 and now - refreshed < 25 and now - started < 120
            and (not previous or now < previous[0]))
    return vm, spec, scope, (now + 300, tag, digest)


@worker_tool(annotations=MUTATE)
def vm_installer_field(expected: Target, receipt: str, sha256: str, credential_ref: str,
                       field: Literal["password", "confirmation"], authorized: StrictBool) -> dict:
    """Send one concealed installer field after local human review. Never submit, navigate or retry."""
    if (authorized is not True or field not in ("password", "confirmation")
            or not re.fullmatch("op:" + REFERENCE_PATTERN, credential_ref)
            or not re.fullmatch("[a-f0-9]{48}", receipt) or not re.fullmatch("[a-f0-9]{64}", sha256)
            or not keyboard.acquire(blocking=False)):
        raise SessionError("Invalid or busy installer request. Stop and inspect.")
    if not iso.lock.acquire(blocking=False):
        keyboard.release()
        raise SessionError("Installer media busy. Stop and inspect.")
    attempted = False
    try:
        with session() as si:
            vm, spec, scope, confirmation = prepare(si, expected, receipt, sha256, credential_ref, field)
            uncertain_boots.add(scope[:3])
            attempts[scope] = None
            attempted = True
            count = vm.PutUsbScanCodes(spec=spec)
            require(type(count) is int and count == len(spec.keyEvents))
            checked(si, expected, "poweredOn")
        if field == "password":
            attempts[scope] = confirmation
        uncertain_boots.remove(scope[:3])
        return {"delivery": "accepted", "console_effect": "unverified"}
    except Exception:
        if attempted:
            raise UnknownWrite() from None
        raise SessionError("Installer field rejected before input. Check prerequisites and local review.") from None
    finally:
        iso.lock.release()
        keyboard.release()
