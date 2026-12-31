"""Opt-in, per-operation 1Password Environment consumer. No password cache."""
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from local_profile import normalized_url, profile_path


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError
        result[name] = value
    return result


def query(cli, *args):
    # Never inherit injected vCenter credentials or CLI debug switches.
    allowed = {"HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "SYSTEMROOT", "TEMP", "TMP",
               "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "DBUS_SESSION_BUS_ADDRESS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    result = subprocess.run([cli, "environment", *args, "--format=json"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if len(result.stdout) > 65536:
        raise ValueError
    return json.loads(result.stdout, object_pairs_hook=unique_fields)


def resolve(si, vm, url, reference):
    try:
        cli = Path(os.environ["VSPHERE_GUEST_OP_CLI"])
        if not cli.is_absolute() or cli.name.lower() not in ("op", "op.exe"):
            raise ValueError
        path = profile_path().with_name("guest-environments.json")
        raw = path.read_bytes()
        bindings = json.loads(raw, object_pairs_hook=unique_fields)
        binding = bindings[reference]
        environment, variable = binding["environment_id"], binding["variable"]
        username = binding["username"]
        expiry = datetime.fromisoformat(binding["expires_at"])
        if (not re.fullmatch(r"[a-z2-7]{26}", environment)
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", variable)
                or not username.strip() or expiry <= datetime.now(timezone.utc)
                or normalized_url(url) != normalized_url(binding["url"])
                or sum((b["environment_id"], b["variable"]) == (environment, variable)
                       for b in bindings.values()) != 1):
            raise ValueError

        def validate():
            config = vm.config
            actual = (si.content.about.instanceUuid, vm._moId, config.instanceUuid, config.uuid)
            if not all(actual) or actual != tuple(binding[k] for k in
                    ("vcenter_uuid", "vm_id", "instance_uuid", "bios_uuid")):
                raise ValueError

        validate()
        if query(cli, "get", environment)["id"] != environment:
            raise ValueError
        secret = query(cli, "secret", "get", variable, "--environment", environment, "--reveal")
        value = secret["value"]
        if (secret["name"] != variable or secret["concealed"] is not True
                or not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value
                or path.read_bytes() != raw or expiry <= datetime.now(timezone.utc)):
            raise ValueError
        validate()
        return username, value
    except Exception:
        raise ValueError("Guest Environment reference unavailable, expired or mismatched.") from None
