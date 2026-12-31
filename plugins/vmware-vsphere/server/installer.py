"""Shared preconditions for installer actions and single-event USB input."""
import re
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool
from pyVmomi import vim

from backend import MUTATE, READ_ONLY, session, worker_tool
from isolation import identity, require, vm_identity
from sessions import SessionError, UnknownWrite, sdk


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vcenter_uuid: str
    build: str
    vm_id: str
    instance_uuid: str
    bios_uuid: str
    host_id: str
    change_version: str
    power: Literal["poweredOn", "poweredOff"]
    boot_time: str | None


def inspect(si, vm_id):
    require(re.fullmatch(r"vm-[0-9]+", vm_id))
    vm = vim.VirtualMachine(vm_id, si._stub)
    config, runtime = vm.config, vm.runtime
    require(not config.template and (runtime.powerState != "poweredOn" or runtime.bootTime))
    target = Target(**identity(si.content), **vm_identity(vm, config, runtime),
                    boot_time=runtime.bootTime.isoformat() if runtime.bootTime else None)
    return vm, config, target


def checked(si, expected, power):
    vm, config, current = inspect(si, expected.vm_id)
    if current != expected or current.power != power:
        raise SessionError("VM identity, configuration or power state changed. Inspect again.")
    return vm, config


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def vm_installer_state(vm_id: str) -> dict:
    """Read the exact target precondition for installer media and keyboard operations."""
    with session() as si:
        return inspect(si, vm_id)[2].model_dump()


keyboard = Lock()
Key = Literal["Up", "Down", "Left", "Right", "Enter", "Escape", "Tab"]
USAGES = {"Up": 82, "Down": 81, "Left": 80, "Right": 79, "Enter": 40, "Escape": 41, "Tab": 43}


@worker_tool(annotations=MUTATE)
@sdk()
def vm_installer_key(expected: Target, key: Key, authorized: StrictBool) -> dict:
    """With explicit approval send ONE installer navigation key. Inspect the console before and after. Never retry."""
    if authorized is not True or key not in USAGES:
        raise SessionError("An approved installer key is required.")
    spec = vim.vm.UsbScanCodeSpec
    event = spec.KeyEvent(usbHidCode=(USAGES[key] << 16) | 7)
    if not keyboard.acquire(blocking=False):
        raise SessionError("Installer input busy. Stop and inspect.")
    try:
        return navigate(expected, event, spec)
    finally:
        keyboard.release()


def navigate(expected, event, spec):
    with session() as si:
        vm, _ = checked(si, expected, "poweredOn")
        try:
            count = vm.PutUsbScanCodes(spec=spec(keyEvents=[event]))
            require(count == 1)
            checked(si, expected, "poweredOn")
        except Exception:
            raise UnknownWrite() from None
        return {"vm_id": expected.vm_id, "events_accepted": 1, "console_effect": "unverified"}
