"""Download pinned upstream test tools and check their SHA-256 before extraction."""
import hashlib
import io
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

VERSION = "0.56.2"
HASHES = {
    ("Windows","x86_64"): ("c9a050960da949317da230b0def5aa480a4138db96968d6919afd0c9a19f6b40","be365c022e5d23c85e24a5827df09242ec4bb4ce8a23121fa09fa2964aa627a4"),
    ("Darwin","arm64"): ("d5b85abf6e2d8ef602aedb35110567d58016edf5bc4ce13f25fb1a4af31957c3","1a047503fda9523446c02d5dcc7034fc5c8ba1441983c9c8ee37d0cbc09b25a7"),
    ("Darwin","x86_64"): ("665233e84940a659596c84e3ce8bb79ec7e1e142f55cb696974b37db45b2a188","84d3f0c1a8326e29b6b399cdf58a4fbf302a3997da318209e62a244734a25423"),
    ("Linux","x86_64"): ("12889f30e42e868487041f6628e9789606c80e13a194fb37c099abffc92d5a59","4c79fd49d94ffdb7a9095350ff71f38e77e90036bd0bc26b50362219ac88fd13"),
}


def install(directory):
    os_name = platform.system()
    arch = platform.machine().lower()
    arch = {"amd64":"x86_64", "aarch64":"arm64"}.get(arch, arch)
    directory.mkdir(parents=True, exist_ok=True)
    for tool, expected in zip(("govc","vcsim"), HASHES[os_name, arch]):
        windows = os_name == "Windows"
        filename = f"{tool}_{os_name}_{arch}" + (".zip" if windows else ".tar.gz")
        url = f"https://github.com/vmware/govmomi/releases/download/v{VERSION}/{filename}"
        data = subprocess.check_output(["curl", "--fail", "--silent", "--show-error", "--location",
                                        "--retry", "3", "--retry-all-errors", "--max-time", "120", url])
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Invalid SHA-256 for " + filename)
        target = directory / (tool + (".exe" if windows else ""))
        if windows:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                with archive.open(target.name) as source, target.open("wb") as dest:
                    shutil.copyfileobj(source, dest)
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                member = next(m for m in archive if m.isfile() and Path(m.name).name == tool)
                with archive.extractfile(member) as source, target.open("wb") as dest:
                    shutil.copyfileobj(source, dest)
            target.chmod(0o755)


if __name__ == "__main__":
    install(Path(sys.argv[1]))
