"""VMware Tools file and process operations for one selected VM."""
import os
import shlex
import subprocess
from contextlib import contextmanager
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated

from pydantic import Field
from pyVmomi import vim, vmodl

import guest_credentials
import guest_environment
import guest_default
from backend import CREATE, SET_STATE, MUTATE, READ_ONLY, endpoint, session, worker_tool
from sessions import sdk, SessionError
from guest_transfer import GuestError, chunks, local_path, receive, transfer, upload_source

VmId = Annotated[str, Field(pattern=f"^{guest_credentials.VM_ID_PATTERN}$")]
Reference = Annotated[str, Field(pattern=f"^(?:(?:op:)?{guest_credentials.REFERENCE_PATTERN}|{guest_default.REFERENCE})$")]
NativeRef = Annotated[str, Field(pattern=f"^{guest_default.REFERENCE}$")]
Uuid = Annotated[str, Field(pattern=f"^{guest_default.UUID_PATTERN}$")]
Pid = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
Offset = Annotated[int, Field(ge=0, le=2**31 - 1)]
PageSize = Annotated[int, Field(ge=1, le=1000)]


@contextmanager
def sdk_errors():
    try:
        yield
    except (SessionError, vim.fault.NotAuthenticated):
        raise
    except vim.fault.InvalidGuestLogin:
        raise GuestError("The guest rejected the credentials for this reference.") from None
    except vim.fault.GuestPermissionDenied:
        raise GuestError("The guest denied authentication or the account lacks permission for the operation.") from None
    except (vim.fault.InvalidPowerState, vim.fault.GuestOperationsUnavailable, vim.fault.GuestComponentsOutOfDate):
        raise GuestError("Guest Operations require a powered-on VM with compatible, running VMware Tools.") from None
    except (vim.fault.OperationDisabledByGuest, vim.fault.OperationNotSupportedByGuest):
        raise GuestError("Guest Operations are disabled or unsupported for this VM.") from None
    except vim.fault.NoPermission:
        raise GuestError("The vCenter account lacks a required privilege for this guest operation.") from None
    except vmodl.fault.ManagedObjectNotFound:
        raise GuestError("The selected VM or its host is no longer available in vCenter.") from None
    except vim.fault.FileNotFound:
        raise GuestError("The selected guest file or program was not found.") from None
    except vim.fault.FileAlreadyExists:
        raise GuestError("The guest destination already exists. Select a new path or explicitly allow overwrite.") from None
    except vim.fault.GuestProcessNotFound:
        raise GuestError("The selected process ID was not found in the guest.") from None
    except vim.fault.TaskInProgress:
        raise GuestError("The VM is busy. Check its state before retrying the guest operation.") from None
    except vmodl.MethodFault as exc:
        # Fault messages may contain guest data. Use only the SDK fault type.
        raise GuestError(f"vSphere rejected the guest operation ({type(exc).__name__}).") from None


def properties(si, obj, *paths):
    collector = vmodl.query.PropertyCollector
    spec = collector.FilterSpec(
        objectSet=[collector.ObjectSpec(obj=obj)],
        propSet=[collector.PropertySpec(type=type(obj), pathSet=list(paths))],
    )
    result = si.content.propertyCollector.RetrievePropertiesEx(specSet=[spec], options=collector.RetrieveOptions())
    if not result or not result.objects:
        raise GuestError("The selected VM or its host is unavailable to the vCenter account.")
    selected = result.objects[0]
    for missing in selected.missingSet:
        if missing.fault and missing.fault.fault:
            raise missing.fault.fault
    return {prop.name: prop.val for prop in selected.propSet}


def vm_readiness(values):
    power = values.get("runtime.powerState")
    tools = values.get("guest.toolsRunningStatus")
    error = None
    if power != "poweredOn":
        error = "The selected VM must be powered on for Guest Operations."
    elif not values.get("guest.guestOperationsReady"):
        error = "VMware Tools is unavailable or the guest is not ready for Guest Operations."
    return {"ready": error is None, "power_state": power, "tools_running_status": tools, "error": error}


@contextmanager
def default_errors():
    try:
        yield
    except Exception:
        raise GuestError(guest_default.ERROR) from None


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def guest_default_status(vm_id: VmId):
    """Report live identity and native guest default availability without authenticating to the guest."""
    with session() as si, default_errors():
        return guest_default.status(si, vim.VirtualMachine(vm_id, si._stub), endpoint().geturl(), vm_id)


@worker_tool(annotations=CREATE)
@sdk()
def guest_default_bind(vm_id: VmId, url: str, vcenter_uuid: Uuid, bios_uuid: Uuid, instance_uuid: Uuid,
                       ttl_seconds: Annotated[int, Field(strict=True, ge=1, le=86400)]):
    """Bind an operator-approved native guest default to an exact VM. Supply verified pins and a lifetime."""
    with session() as si, default_errors():
        return guest_default.bind(si, vim.VirtualMachine(vm_id, si._stub), endpoint().geturl(), vm_id,
                                  url, vcenter_uuid, bios_uuid, instance_uuid, ttl_seconds)


@worker_tool(annotations=SET_STATE)
def guest_default_release(vm_id: VmId, credential_ref: NativeRef):
    """Remove only the local binding for this VM ID and native reference, even after VM deletion."""
    with default_errors():
        return guest_default.release(vm_id, credential_ref)


def credential(si, vm, server, vm_id, credential_ref):
    try:
        if credential_ref.startswith("native:"):
            username, password = guest_default.resolve(si, vm, server.geturl(), vm_id, credential_ref)
        elif credential_ref.startswith("op:"):
            username, password = guest_environment.resolve(si, vm, server.geturl(), credential_ref)
        else:
            username, password = guest_credentials.resolve(server.geturl(), vm_id, credential_ref)
    except ValueError as exc:
        raise GuestError(str(exc)) from None
    return vim.vm.guest.NamePasswordAuthentication(username=username, password=password, interactiveSession=False)


@contextmanager
def operation(vm_id, credential_ref, manager_name):
    with sdk_errors(), session() as si:
        vm = vim.VirtualMachine(vm_id, si._stub)
        values = properties(si, vm, "runtime.powerState", "guest.toolsRunningStatus",
                            "guest.guestOperationsReady", "guest.guestFamily")
        state = vm_readiness(values)
        if not state["ready"]:
            raise GuestError(state["error"])
        manager = getattr(si.content.guestOperationsManager, manager_name, None)
        if manager is None:
            raise GuestError("The connected vSphere server does not expose this Guest Operations manager.")
        yield si, vm, manager, credential(si, vm, endpoint(), vm_id, credential_ref), values.get("guest.guestFamily")


def guest_path(value, family):
    windows = family == "windowsGuest"
    path = PureWindowsPath(value) if windows else PurePosixPath(value)
    if not path.is_absolute() or any(char in value for char in "\x00\r\n"):
        raise GuestError("Supply an absolute path using the selected guest operating system's path syntax.")
    return value


def host_certificate(si, vm):
    host = properties(si, vm, "runtime.host").get("runtime.host")
    return properties(si, host, "config.certificate").get("config.certificate") if host else None


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def guest_status(vm_id: VmId, credential_ref: Reference | None = None):
    """Check VMware Tools Guest Operations readiness. Supply an approved reference to also check guest authentication."""
    with sdk_errors(), session() as si:
        vm = vim.VirtualMachine(vm_id, si._stub)
        values = properties(si, vm, "runtime.powerState", "guest.toolsRunningStatus", "guest.guestOperationsReady")
        state = {"vm_id": vm_id, **vm_readiness(values), "authenticated": None}
        if state["ready"] and credential_ref is not None:
            try:
                with sdk_errors():
                    manager = getattr(si.content.guestOperationsManager, "authManager", None)
                    if manager is None:
                        raise GuestError("The connected vSphere server does not expose a guest authentication manager.")
                    manager.ValidateCredentialsInGuest(vm=vm, auth=credential(si, vm, endpoint(), vm_id, credential_ref))
            except GuestError as exc:
                state.update(ready=False, authenticated=False, error=str(exc))
            else:
                state["authenticated"] = True
        return state


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def guest_file_list(vm_id: VmId, credential_ref: Reference, path: str,
                    offset: Offset = 0, limit: PageSize = 100):
    """List one absolute guest path. Pass next_offset to continue a directory listing."""
    with operation(vm_id, credential_ref, "fileManager") as (_, vm, manager, auth, family):
        page = manager.ListFilesInGuest(vm=vm, auth=auth, filePath=guest_path(path, family),
                                        index=offset, maxResults=limit)
        entries = [{"path": row.path, "type": row.type, "size_bytes": row.size} for row in page.files]
        return {"entries": entries, "remaining": page.remaining,
                "next_offset": offset + len(entries) if page.remaining and entries else None}


@worker_tool(annotations=MUTATE)
@sdk()
def guest_file_upload(vm_id: VmId, credential_ref: Reference, source: str, destination: str,
                      overwrite: bool = False):
    """Upload one file from an absolute path on the MCP host to an absolute guest path."""
    with upload_source(local_path(source)) as (file, size):
        with operation(vm_id, credential_ref, "fileManager") as (si, vm, manager, auth, family):
            ticket = manager.InitiateFileTransferToGuest(
                vm=vm, auth=auth, guestFilePath=guest_path(destination, family),
                fileAttributes=vim.vm.guest.FileManager.FileAttributes(), fileSize=size, overwrite=overwrite,
            )
            with transfer(ticket, endpoint(), lambda: host_certificate(si, vm), "PUT", body=chunks(file, size), size=size):
                return {"vm_id": vm_id, "size_bytes": size}


@worker_tool(annotations=MUTATE)
@sdk()
def guest_file_download(vm_id: VmId, credential_ref: Reference, source: str, destination: str,
                        overwrite: bool = False):
    """Download one guest file to an absolute path on the MCP host. Existing files are kept unless overwrite is selected."""
    target = local_path(destination)
    if not overwrite and os.path.lexists(target):
        raise GuestError("The download destination already exists. Select a new path or explicitly allow overwrite.")
    if not target.parent.is_dir() or target.is_dir():
        raise GuestError("Select a local file destination in an existing directory.")
    with operation(vm_id, credential_ref, "fileManager") as (si, vm, manager, auth, family):
        info = manager.InitiateFileTransferFromGuest(vm=vm, auth=auth, guestFilePath=guest_path(source, family))
        with transfer(info.url, endpoint(), lambda: host_certificate(si, vm), "GET") as response:
            receive(response, target, info.size, overwrite)
        return {"vm_id": vm_id, "size_bytes": info.size}


@worker_tool(annotations=READ_ONLY)
@sdk(read=True)
def guest_process_list(vm_id: VmId, credential_ref: Reference, pid: Pid | None = None):
    """List guest processes or check a single PID. Exit status is available briefly for programs started through Guest Operations."""
    with operation(vm_id, credential_ref, "processManager") as (_, vm, manager, auth, _):
        rows = manager.ListProcessesInGuest(vm=vm, auth=auth, pids=[pid] if pid is not None else None)
        return {"processes": [{
            "pid": row.pid, "name": row.name, "started_at": row.startTime, "ended_at": row.endTime,
            "exit_code": row.exitCode if row.endTime is not None else None,
        } for row in rows]}


@worker_tool(annotations=MUTATE)
@sdk()
def guest_process_start(vm_id: VmId, credential_ref: Reference, program: str, arguments: list[str],
                        working_directory: str | None = None):
    """Start one absolute guest program with an argument array. Use guest_process_list with the returned PID to check its exit status."""
    with operation(vm_id, credential_ref, "processManager") as (_, vm, manager, auth, family):
        program = guest_path(program, family)
        directory = guest_path(working_directory, family) if working_directory is not None else None
        if any("\x00" in arg for arg in arguments):
            raise GuestError("Program arguments cannot contain NUL characters.")
        if family == "windowsGuest":
            command_line = subprocess.list2cmdline(arguments)
        else:
            # VMware Tools encloses the program path in double quotes before
            # passing it to a POSIX shell. Arguments are independently quoted.
            if any(char in program for char in '"$`\\'):
                raise GuestError("The program path contains characters that VMware Tools may expand in the guest shell.")
            command_line = shlex.join(arguments)
        spec = vim.vm.guest.ProcessManager.ProgramSpec(programPath=program, arguments=command_line,
                                                      workingDirectory=directory)
        pid = manager.StartProgramInGuest(vm=vm, auth=auth, spec=spec)
        return {"vm_id": vm_id, "pid": pid}


@worker_tool(annotations=MUTATE)
@sdk()
def guest_process_stop(vm_id: VmId, credential_ref: Reference, pid: Pid):
    """Terminate one explicitly selected guest PID."""
    with operation(vm_id, credential_ref, "processManager") as (_, vm, manager, auth, _):
        manager.TerminateProcessInGuest(vm=vm, auth=auth, pid=pid)
        return {"vm_id": vm_id, "pid": pid}
