"""Package govc's private export directory, descriptor first, without rewriting disk payloads."""
import sys
import tarfile
from pathlib import Path


def pack(root):
    descriptors = list(root.rglob("*.ovf"))
    if len(descriptors) != 1:
        raise ValueError("An export must contain exactly one OVF descriptor.")
    descriptor = descriptors[0]
    files = [p for p in sorted(descriptor.parent.rglob("*")) if p.is_file() and p != descriptor]
    files.sort(key=lambda p: p.suffix.lower() != ".mf")
    with tarfile.open(root / "transfer.ova", "x", format=tarfile.USTAR_FORMAT) as archive:
        for path in [descriptor, *files]:
            archive.add(path, arcname=path.relative_to(descriptor.parent).as_posix(), recursive=False)


if __name__ == "__main__":
    pack(Path(sys.argv[1]))
