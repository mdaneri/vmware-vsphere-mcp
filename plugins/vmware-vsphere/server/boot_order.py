"""Read and change the configured boot order of one vCenter VM."""
import asyncio
from copy import copy
import re
from typing import Literal

from mcp.types import ToolAnnotations
from pyVim.task import WaitForTask
from pyVmomi import vim, vmodl

from backend import mcp, safe, session

BootOptions = vim.vm.BootOptions
DEVICE_TYPES = (
    (vim.vm.device.VirtualCdrom, BootOptions.BootableCdromDevice, "cdrom", False),
    (vim.vm.device.VirtualFloppy, BootOptions.BootableFloppyDevice, "floppy", False),
    (vim.vm.device.VirtualDisk, BootOptions.BootableDiskDevice, "disk", True),
    (vim.vm.device.VirtualEthernetCard, BootOptions.BootableEthernetDevice, "ethernet", True),
)


def resolve_vm(si, selector):
    if selector.startswith("/"):
        vm = si.content.searchIndex.FindByInventoryPath(selector)
        if isinstance(vm, vim.VirtualMachine):
            return vm
    vm_id = selector.removeprefix("VirtualMachine:")
    if re.fullmatch(r"vm-[0-9]+", vm_id):
        return vim.VirtualMachine(vm_id, si._stub)
    raise ValueError("Select an existing VM by its absolute inventory path or VirtualMachine ID from inventory.")


def vm_state(si, vm):
    collector = vmodl.query.PropertyCollector
    results = si.content.propertyCollector.RetrieveContents(specSet=[collector.FilterSpec(
        objectSet=[collector.ObjectSpec(obj=vm)],
        propSet=[collector.PropertySpec(type=vim.VirtualMachine, pathSet=["config", "runtime.powerState"])],
    )])
    if not results:
        raise ValueError("The selected VM is unavailable.")
    for missing in results[0].missingSet:
        raise missing.fault.fault
    properties = {property.name: property.val for property in results[0].propSet}
    config = properties.get("config")
    power_state = properties.get("runtime.powerState")
    if config is None or config.hardware is None or power_state is None:
        raise ValueError("The selected VM's hardware configuration or power state is unavailable.")
    return config, power_state


def boot_devices(config):
    devices = {}
    for device in config.hardware.device:
        for hardware_type, boot_type, kind, keyed in DEVICE_TYPES:
            if isinstance(device, hardware_type):
                if keyed:
                    selector = f"{kind}:{device.key}"
                    label = device.deviceInfo.label if device.deviceInfo else selector
                    devices[selector] = (boot_type(deviceKey=device.key), label)
                else:
                    # The firmware selects the drive for a CD/DVD or floppy entry.
                    label = "CD/DVD drive" if kind == "cdrom" else "Floppy drive"
                    devices[kind] = (boot_type(), label)
                break
    return devices


def configured_order(options):
    entries = options.bootOrder if options else []
    if len(entries) == 1 and type(entries[0]) is BootOptions.BootableDevice:
        return []
    order = []
    for entry in entries:
        for _, boot_type, kind, keyed in DEVICE_TYPES:
            if isinstance(entry, boot_type):
                order.append(f"{kind}:{entry.deviceKey}" if keyed else kind)
                break
        else:
            order.append(type(entry).__name__.rsplit(".", 1)[-1])
    return order


def boot_order(vm_selector, order=None):
    try:
        with session() as si:
            vm = resolve_vm(si, vm_selector)
            config, power_state = vm_state(si, vm)
            devices = boot_devices(config)
            if order is not None:
                if power_state != vim.VirtualMachine.PowerState.poweredOff:
                    raise ValueError(f"Boot order changes require a powered-off VM. Current state: {power_state}. "
                                     "Use vm_power separately on the selected VM.")
                if config.template:
                    raise ValueError("Select a VM that is not a template to change its boot order.")
                for selector in order:
                    if selector not in devices:
                        raise ValueError(f"Boot device {selector!r} is unavailable or unsupported on the selected VM. "
                                         "Read vm_boot_order for available device selectors.")

                options = copy(config.bootOptions) if config.bootOptions else BootOptions()
                # govmomi uses this concrete base entry to clear the override on vCenter.
                options.bootOrder = [devices[selector][0] for selector in order] or [BootOptions.BootableDevice()]
                spec = vim.vm.ConfigSpec(changeVersion=config.changeVersion, bootOptions=options)
                WaitForTask(vm.ReconfigVM_Task(spec=spec), si=si)
                config, power_state = vm_state(si, vm)
                devices = boot_devices(config)

            actual_order = configured_order(config.bootOptions)
            if order is not None and actual_order != order:
                raise ValueError(f"vCenter reported boot order {actual_order!r} after the change, expected {order!r}.")
            return {"vm_id": vm._GetMoId(), "power_state": power_state, "uses_default": not actual_order,
                    "boot_order": actual_order,
                    "available_devices": [{"selector": selector, "label": label}
                                          for selector, (_, label) in devices.items()]}
    except vmodl.MethodFault as exc:
        fault = type(exc).__name__.rsplit(".", 1)[-1]
        raise ValueError(f"vCenter {fault}: {exc.msg}" if exc.msg else f"vCenter {fault}") from exc


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def vm_boot_order(vm: str) -> dict:
    """Read the configured boot order, power state, and available boot devices for one VM.

    Use an absolute inventory path or VirtualMachine ID from inventory. An empty
    boot_order with uses_default=true means the firmware uses its default sequence.
    """
    return await asyncio.to_thread(boot_order, safe(vm))


@mcp.tool()
async def vm_boot_order_change(vm: str, action: Literal["set", "reset"], order: list[str] | None = None) -> dict:
    """Set or reset the boot order of a powered-off VM and return the resulting order.

    Use an absolute inventory path or VirtualMachine ID. For set, provide a nonempty
    ordered list of selectors from vm_boot_order, such as ["cdrom", "disk:2000"].
    For reset, omit order. Use vm_power separately for power operations.
    """
    if action == "reset" and order is not None:
        raise ValueError("Omit order to reset to the default.")
    if action == "set" and not order:
        raise ValueError("Provide a nonempty order to set the boot devices. Use reset to restore the default.")
    if order and len(set(order)) != len(order):
        raise ValueError("Each boot device may appear only once in order.")
    return await asyncio.to_thread(boot_order, safe(vm), order or [])
