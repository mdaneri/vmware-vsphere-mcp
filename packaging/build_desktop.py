"""Build a Claude Desktop extension from tracked runtime files only."""
import json
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/vmware-vsphere"
MANIFEST = ROOT / "packaging/claude-desktop/manifest.json"


def build():
    manifest = json.loads(MANIFEST.read_bytes())
    output = ROOT / "dist" / f"vmware-vsphere-{manifest['version']}.mcpb"
    output.parent.mkdir(exist_ok=True)
    sources = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "server/*.py"], cwd=PLUGIN
    ).decode().split("\0")
    if "server/main.py" not in sources:
        raise RuntimeError("Build from a Git checkout containing the vSphere server")
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.write(ROOT / "LICENSE", "LICENSE")
        bundle.write(MANIFEST, "manifest.json")
        for name in ("assets/icon.png", "server/launch.cjs", "server/uv.lock", "server/pyproject.toml"):
            bundle.write(PLUGIN / name, name)
        for name in sources:
            if Path(name).parent == Path("server"):
                bundle.write(PLUGIN / name, name)
    return output


if __name__ == "__main__":
    print(build())
