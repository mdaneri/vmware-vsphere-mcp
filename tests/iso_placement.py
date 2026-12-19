"""Exercise host-local mount state with fixtures that do not make vCenter calls."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))

with patch.dict(os.environ, GOVC_URL="https://127.0.0.1/sdk"):
    from vm_creation import placement_host


def host(name, network):
    machine = Mock()
    machine.name = name
    machine.network = [network]
    machine.runtime = SimpleNamespace(connectionState="connected", inMaintenanceMode=False)
    return machine


def mount(host, *, mounted=True, accessible=True, mode="readWrite"):
    return SimpleNamespace(key=host, mountInfo=SimpleNamespace(mounted=mounted, accessible=accessible, accessMode=mode))


def expect_error(message, *args):
    try:
        placement_host(*args)
    except ValueError as error:
        assert message in str(error), error
    else:
        raise AssertionError("Placement succeeded with incompatible storage")


def main():
    network = SimpleNamespace(name="VM Network")
    first, second, third = [host(name, network) for name in ("first", "second", "third")]
    hosts = [first, second, third]
    disk = SimpleNamespace(name="VM data", host=[mount(machine) for machine in hosts])
    iso = SimpleNamespace(name="Installer media", host=[mount(first, mode="readOnly"), mount(second, accessible=False)])
    assert placement_host(hosts, disk, iso, network, None) is first
    assert placement_host(hosts, disk, iso, network, first) is first
    expect_error("read access to ISO datastore 'Installer media'", hosts, disk, iso, network, second)
    expect_error("Host 'third' cannot place this VM", hosts, disk, iso, network, third)
    iso.host.append(mount(third))
    expect_error("Specify a compatible host", hosts, disk, iso, network, None)
    iso.host[-1] = mount(third, mounted=False)
    disk.host[0] = mount(first, mode="readOnly")
    expect_error("No host in the resource pool", hosts, disk, iso, network, None)
    print("ISO host placement fixtures OK", flush=True)


if __name__ == "__main__":
    main()
