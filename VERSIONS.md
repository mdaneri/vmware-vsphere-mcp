# Version history

## 0.11.0

- Enable or disable [nested virtualization](README.md#nested-virtualization) during VM creation or powered-off reconfiguration. Verify the requested setting after each write.

## 0.10.0

- Create a [powered-off EFI VM on an exact host](INSTALLER.md#create-an-efi-vm-for-staging) with a free installer slot and no attached media (#55). Read actual firmware with `vm_boot_order` before staging an ISO.

## 0.9.0

- Add [masked installer fields](INSTALLER.md#masked-installer-fields) for a staged ISO before Tools starts (#48). Each password or confirmation requires a VM-bound Windows SDK alias and local review of the focused empty field. Keep navigation separate and block replay after uncertain delivery.

## 0.8.0

- Add [prepared Ubuntu template customization](CUSTOMIZATION.md) with redacted shared revision checks, inline LinuxPrep plans, powered-off clones and independent guest status verification (#51).

## 0.6.0

- Add a [native guest default](INSTALLER.md#native-guest-default) independent of vCenter login, with availability checks, expiring per-VM references and scoped release (#45).

## 0.5.0

- Add an [opt-in Windows SDK provider](INSTALLER.md#windows-sdk-provider) for guest aliases with an independent 1Password Environment pin and a current-user DPAPI token file (#44). SDK lookups run in a time-limited Windows job and never fall back to the CLI or native guest store.

## 0.4.0

- Allow individually expiring guest aliases to share one concealed 1Password Environment variable on the same vCenter with [explicit approval on every binding](INSTALLER.md#share-one-approved-variable-between-guests) (#42). Reuse stays disabled by default.

## 0.3.0

- Add host-local standard network evidence and a Python MCP client for fresh checks around Guest Operations (#37).
- Verify and stage installer ISOs, manage a dedicated powered-off drive and release unchanged receipt-owned media (#38).
- Support opt-in, expiring VM-bound 1Password Environment guest references alongside native credentials (#39).
- Check VM identity and boot state before sending one authorized installer navigation key (#40).
- See the [operator guide](INSTALLER.md) for activation, limits and reconciliation. Validation used offline fixtures and the disposable simulator.

## 0.2.1

- All 52 MCP tools now report explicit read-only, destructive, idempotent and open-world hints to clients.
- Added the MIT license to the repository and Claude Desktop bundle, and linked the M8ven score from the README.

## 0.2.0

- Added a Claude Code marketplace and a buildable Claude Desktop extension. Both use the same local profile, launcher and tools as Codex.
- Added a vSphere server stack logo in SVG and PNG formats.

## 0.1.11

- Console screenshots now report the VM console privilege to check when vCenter returns HTTP 401 while the SOAP session is still active. Expired sessions still refresh once.

## 0.1.10

- Removed the govc executable dependency from installation, runtime, lab fixtures and CI. Existing connection variables continue to work.
- Provision only vcsim for simulator tests and check all 52 packaged tool schemas against 0.1.2.

## 0.1.9

Host network inspection and standard and distributed switch and port group management now use shared pyVmomi sessions. Networking commands select objects within the configured datacenter and report conflicting distributed configuration changes without replaying writes. The simulator setup still uses `govc`.

## 0.1.8

Content Library listing, OVA upload, VM capture and deployment now use shared vCenter sessions and the Automation REST API. Interrupted jobs check remote state before reporting their outcome. Check the target before retrying any job with an unknown outcome. Other tool families still require `govc`.

## 0.1.7

VM creation, reconfiguration, power actions, full clones, deletion, snapshots, disks and adapters now use the shared pyVmomi session. Disk detachment keeps the backing file. Guest shutdown and restart only request the action through VMware Tools. If task status is lost, check the reported task ID before retrying. Other tool families still require `govc`.

## 0.1.6

`vm_console_screenshot` now retrieves and validates a single PNG in memory using the shared vCenter session. Console capture no longer launches `govc`. Other operations still require it.

## 0.1.5

OVA inspection, import and export now run in Python without calling `govc`. Inspect network and property mappings locally, import over certificate-pinned HTTPS, and export powered-off VMs to descriptor-first archives with SHA-256 manifests. Cancellation waits for the transfer worker to settle and reports uncertain lease outcomes. Other tool families still require `govc`.

## 0.1.4

Connection status, inventory, VM details and device lists now reuse the shared pyVmomi session. Host inventory reads VM power states and placement in batches. Use exact inventory paths or IDs to distinguish duplicate names. Other operations still require `govc`.

## 0.1.3

The MCP server now reuses vCenter sessions across pyVmomi tools, including Guest Operations. Concurrent calls share refreshes, and safe reads retry once after confirmed expiry. If a write loses its response, check the task or target state before retrying. If verification fails after VM creation or a boot order change succeeds, the error identifies the VM and confirms that the task completed. The server also provides a separate lazy REST session for upcoming migrations. Existing CLI operations still require `govc`.

## 0.1.2

Browse datastore files and directories with optional recursion and extension filtering. Inspect datastore capacity, free space, and per-host mounts, and check which networks are available to an ESXi host.

Look up supported guest OS IDs for a host or cluster. Create a VM with an installer ISO, including media stored on a separate datastore. Capture the VM console and inspect, set, or reset its boot order. See [Operations](README.md#operations).

Use [VMware Tools Guest Operations](README.md#vmware-tools-guest-operations) to check guest readiness, transfer files, and manage guest processes using registered credential references.

Version 0.1.1 adds vCenter inventory, VM lifecycle and hardware management, standard and distributed networking, OVA import and export, and Content Library operations in the initial plugin package.
