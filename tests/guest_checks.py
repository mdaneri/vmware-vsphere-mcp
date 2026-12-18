"""Optional Ubuntu cloud appliance checks on two test VMs with no physical uplinks."""
import asyncio
import base64
import json
import secrets
import shlex
import time
from contextlib import AsyncExitStack

from pyVmomi import vim, vmodl

import main as api
import transfers
from networks import session


def guest_exit(vm_id, password, command):
    """Run a fixed acceptance check and read its exit status through vCenter."""
    with session() as si:
        vm = vim.VirtualMachine(vm_id, si._stub)
        auth = vim.vm.guest.NamePasswordAuthentication(username="vspheretest", password=password)
        spec = vim.vm.guest.ProcessManager.ProgramSpec(programPath="/bin/sh", arguments="-c " + shlex.quote(command))
        manager = si.content.guestOperationsManager.processManager
        pid = manager.StartProgramInGuest(vm=vm, auth=auth, spec=spec)
        for _ in range(60):
            rows = manager.ListProcessesInGuest(vm=vm, auth=auth, pids=[pid])
            if rows and rows[0].endTime:
                return rows[0].exitCode
            time.sleep(1)
        raise TimeoutError("Guest process did not finish")


async def ready(vm_id, password):
    async with asyncio.timeout(420):
        while True:
            try:
                if await asyncio.to_thread(guest_exit, vm_id, password, "true") == 0:
                    return
            except vmodl.MethodFault:
                pass
            await asyncio.sleep(3)


async def state(vm, desired):
    async with asyncio.timeout(180):
        while True:
            info = json.loads(await api.vm_info(vm))["virtualMachines"][0]
            if info["runtime"]["powerState"] == desired:
                return
            await asyncio.sleep(2)


async def run_guest_checks(source, tag, place, standard_pg, distributed_pg, job):
    password = secrets.token_urlsafe(28)
    userdata = {"users":[{"name":"vspheretest","sudo":"ALL=(ALL) NOPASSWD:ALL","lock_passwd":False}],
                "chpasswd":{"expire":False,"users":[{"name":"vspheretest","password":password,"type":"text"}]}}
    encoded = base64.b64encode(("#cloud-config\n" + json.dumps(userdata)).encode()).decode()
    spec = json.loads(await transfers.ova_inspect(source))
    mappings = {row["Name"]:distributed_pg for row in spec["NetworkMapping"]}
    guests = []

    async def destroy_guest(vm):
        info = json.loads(await api.vm_info(vm))["virtualMachines"][0]
        if info["runtime"]["powerState"] == "poweredOn":
            await api.vm_power(vm, "off")
        await api.vm_delete(vm)

    async def check(vm_id, command):
        code = await asyncio.to_thread(guest_exit, vm_id, password, command)
        if code != 0:
            raise RuntimeError(f"Guest check returned exit code {code}: {command}")

    async with AsyncExitStack() as cleanup:
        for index in (1, 2):
            guest = f"{tag}-guest{index}"
            vm = place["folder"] + "/" + guest
            await job(await transfers.ova_import(source, guest, networks=mappings,
                properties={"instance-id":guest,"hostname":guest,"user-data":encoded}, **place))
            cleanup.push_async_callback(destroy_guest, vm)
            await api.vm_power(vm, "on")
            info = json.loads(await api.vm_info(vm))["virtualMachines"][0]
            guests.append((vm, info["self"]["value"]))
        await asyncio.gather(*(ready(oid, password) for _,oid in guests))
        print("Both imported guests booted with VMware Tools", flush=True)
        for group in (distributed_pg, standard_pg):
            for index, (vm, oid) in enumerate(guests, 1):
                devices = await api.vm_devices(vm)
                adapter = next(row.split()[0] for row in devices.splitlines() if row.startswith("ethernet-"))
                await api.adapter_change(vm, adapter, "move", group)
                await check(oid, 'iface=$(ls /sys/class/net | grep -v "^lo$" | head -1); '
                            f'sudo ip addr replace 198.18.0.{index}/24 dev "$iface" && sudo ip link set "$iface" up')
            await check(guests[0][1], "ping -c 3 -W 2 198.18.0.2")
            print("Guest traffic passed on", group, flush=True)
        vm, oid = guests[0]
        await check(oid, "echo before > /var/tmp/vsphere-marker && sync")
        await api.vm_power(vm, "shutdown_guest")
        await state(vm, "poweredOff")
        await api.snapshot_change(vm, "create", "marker")
        await api.vm_power(vm, "on")
        await ready(oid, password)
        await check(oid, "echo after > /var/tmp/vsphere-marker && sync")
        await api.vm_power(vm, "shutdown_guest")
        await state(vm, "poweredOff")
        await api.snapshot_change(vm, "revert", "marker")
        await api.vm_power(vm, "on")
        await ready(oid, password)
        await check(oid, "grep -qx before /var/tmp/vsphere-marker")
        await api.snapshot_change(vm, "remove", "marker")
        await check(oid, "cat /proc/sys/kernel/random/boot_id > /var/tmp/vsphere-boot-id")
        await api.vm_power(vm, "restart_guest")
        async with asyncio.timeout(240):
            while True:
                await ready(oid, password)
                if await asyncio.to_thread(guest_exit, oid, password,
                        "test \"$(cat /proc/sys/kernel/random/boot_id)\" != \"$(cat /var/tmp/vsphere-boot-id)\"") == 0:
                    break
                await asyncio.sleep(3)
        print("Verified guest shutdown, restart and snapshot marker recovery", flush=True)
