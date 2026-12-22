"""Reject executable discovery, wrappers and downloads even in optional lab paths."""
from pathlib import Path
import re
import shutil

root = Path(__file__).resolve().parents[1]
plugin = root / "plugins/vmware-vsphere"
paths = [
    *plugin.glob("*.json"),
    *(plugin / "server").glob("*.py"),
    *(plugin / "server").glob("*.cjs"),
    *(root / "tests").glob("*.py"),
    *(root / ".github/workflows").glob("*.yml"),
]
# Connection setting names are part of the public interface.
for path in paths:
    if path.resolve() == Path(__file__).resolve():
        continue
    source = re.sub(r"\bGOVC_[A-Z_]*", "", path.read_text(encoding="utf-8"))
    if "govc" in source.lower():
        raise AssertionError(f"Unexpected CLI dependency in {path.name}")
if shutil.which("govc"):
    raise AssertionError("Run the native-only suite without govc on PATH")
