"""Package a private export directory, descriptor first, without rewriting disk payloads."""
import sys
import tarfile
from pathlib import Path


class CheckedReader:
    def __init__(self, stream, check):
        self.stream = stream
        self.check = check

    def read(self, size):
        self.check()
        return self.stream.read(size)


def pack(root, check=lambda: None):
    descriptors = list(root.rglob("*.ovf"))
    if len(descriptors) != 1:
        raise ValueError("An export must contain exactly one OVF descriptor.")
    descriptor = descriptors[0]
    files = [p for p in sorted(descriptor.parent.rglob("*")) if p.is_file() and p != descriptor]
    files.sort(key=lambda p: p.suffix.lower() != ".mf")
    # GNU numeric fields also accommodate disk payloads beyond USTAR's 8 GiB limit.
    with tarfile.open(root / "transfer.ova", "x", format=tarfile.GNU_FORMAT,
                      copybufsize=1024 * 1024) as archive:
        for path in [descriptor, *files]:
            info = archive.gettarinfo(str(path), arcname=path.relative_to(descriptor.parent).as_posix())
            with path.open("rb") as stream:
                archive.addfile(info, CheckedReader(stream, check))


if __name__ == "__main__":
    pack(Path(sys.argv[1]))
