# Repository instructions

## Version history

Add release notes to [VERSIONS.md](VERSIONS.md), with the newest version first. Link to the version history from the root README and keep individual release notes in `VERSIONS.md`.

## Plugin versioning

Every update that changes the shipped VMware vSphere plugin must increase its semantic version above the version on `main`.

Set the same version in `plugins/vmware-vsphere/plugin.json` and `plugins/vmware-vsphere/server/pyproject.toml`. Run `uv lock --project plugins/vmware-vsphere/server` to record that version in the server's `uv.lock`.
