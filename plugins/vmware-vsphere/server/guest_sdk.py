"""Windows-only 1Password SDK guest lookup. Only the worker opens the DPAPI file."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig


def lookup(environment, variable):
    if sys.platform != "win32" or os.environ.get("VSPHERE_GUEST_SDK_ENVIRONMENT_ID") != environment:
        raise ValueError
    path = os.environ["VSPHERE_GUEST_SDK_TOKEN_FILE"]
    return run_worker(Path(__file__).resolve(), [path, environment, variable])


def run_worker(script, request, timeout=15):
    import win32api
    import win32con
    import win32job

    # Windows writes stdin synchronously before starting the communicate timeout.
    payload = json.dumps(request).encode()
    if len(payload) > 4096:
        raise ValueError
    job = win32job.CreateJobObject(None, "")
    try:
        info = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, info)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, info, limits)
        # Bypass the Windows venv redirector, which could spawn Python outside the job.
        child = subprocess.Popen(
            [sys._base_executable, "-I", "-S", str(script), sysconfig.get_path("purelib")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={"SystemRoot": os.environ["SystemRoot"]},
            creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            # The worker waits for stdin before opening the file or importing the SDK.
            process = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                           False, child.pid)
            try:
                win32job.AssignProcessToJobObject(job, process)
            finally:
                process.Close()
            data, _ = child.communicate(payload, timeout=timeout)
            if child.returncode or len(data) > 32768:
                raise ValueError
            return json.loads(data)
        finally:
            job.Close()  # Includes descendants, even if the worker exited first.
            if child.poll() is None:
                child.kill()
                child.wait(timeout=2)
            child.stdin.close()
            child.stdout.close()
    finally:
        if job:
            job.Close()


def read_token(filename):
    import win32api
    import win32con as con
    import win32crypt
    import win32file
    import win32security as security

    path = Path(filename)
    if (not path.is_absolute() or len(path.drive) != 2 or ":" in str(path)[2:]
            or win32file.GetDriveType(path.anchor) != con.DRIVE_FIXED
            or path.resolve(strict=True) != path):
        raise ValueError
    handle = win32file.CreateFile(str(path), con.GENERIC_READ, con.FILE_SHARE_READ, None,
                                  con.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        attributes, _, _, _, _, high, size, links, _, _ = win32file.GetFileInformationByHandle(handle)
        if (attributes & (con.FILE_ATTRIBUTE_REPARSE_POINT | con.FILE_ATTRIBUTE_DIRECTORY)
                or links != 1 or high or not 44 <= size <= 65536):
            raise ValueError
        token = security.OpenProcessToken(win32api.GetCurrentProcess(), con.TOKEN_QUERY)
        user = security.GetTokenInformation(token, security.TokenUser)[0]
        descriptor = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT,
            security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
        acl = descriptor.GetSecurityDescriptorDacl()
        if descriptor.GetSecurityDescriptorOwner() != user or not acl or not acl.GetAceCount():
            raise ValueError
        trusted = (user, security.CreateWellKnownSid(security.WinLocalSystemSid),
                   security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid))
        for index in range(acl.GetAceCount()):
            (kind, _), _, sid = acl.GetAce(index)
            if kind != security.ACCESS_ALLOWED_ACE_TYPE or sid not in trusted:
                raise ValueError
        _, blob = win32file.ReadFile(handle, size)
    finally:
        handle.Close()
    # Classic DPAPI v1: version, provider GUID, key version, key GUID, flags.
    # Unprotect alone would also accept machine-wide ciphertext.
    if (blob[:24] != bytes.fromhex("01000000 d08c9ddf0115d1118c7a00c04fc297eb 01000000")
            or blob[40:44] != bytes(4)):
        raise ValueError
    _, plain = win32crypt.CryptUnprotectData(blob, None, None, None, 1)
    value = plain.decode("utf-8")
    if not value.startswith("ops_") or not value[4:] or not value.isprintable() or " " in value:
        raise ValueError
    return value


async def fetch(filename, environment, variable):
    from onepassword import Client

    client = await Client.authenticate(read_token(filename), "VMware vSphere MCP", "0.5.0")
    api = client.environments
    if (await api.get(environment)).id != environment:
        raise ValueError
    secret = await api.get_secret(environment, variable, reveal=True)
    if (secret.name != variable or secret.concealed is not True or not isinstance(secret.value, str)
            or not 0 < len(secret.value) <= 4096 or "\x00" in secret.value):
        raise ValueError
    return dict(name=variable, concealed=True, value=secret.value)


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        # Reserve the private reply pipe. Discard SDK diagnostics on both standard streams.
        with os.fdopen(os.dup(1), "wb") as reply:
            os.dup2(2, 1)
            import site
            site.addsitedir(sys.argv[1])
            result = asyncio.run(fetch(*request))
            reply.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
    except BaseException:
        sys.exit(1)
