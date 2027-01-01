# VMware vSphere plugin

![VMware vSphere server stack](plugins/vmware-vsphere/assets/icon.svg)

[![M8ven Score](https://m8ven.ai/badge/mcp/mdaneri/vmware-vsphere-mcp)](https://m8ven.ai/mcp/mdaneri/vmware-vsphere-mcp?s=readme)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![OpenAI Codex](https://img.shields.io/badge/OpenAI-Codex-412991)](#use-in-codex)
[![Claude Code](https://img.shields.io/badge/Claude-Code-D97757)](#use-in-claude-code)
[![Claude Desktop](https://img.shields.io/badge/Claude-Desktop-D97757)](#use-in-claude-desktop)

An independent local MCP plugin for Codex, Claude Code and Claude Desktop. Manage vCenter VM lifecycle and hardware, standard and distributed networking, OVA files and Content Library appliances. The first release targets vCenter 9.1. It uses shared vSphere APIs for intended 9.0 compatibility. Live results are specific to the tested build; 8.x compatibility is unverified.

See the [architecture](ARCHITECTURE.md) for how the plugin connects to vCenter using pyVmomi and REST. The [version history](VERSIONS.md) lists changes by release.

See the [installer and isolation guide](INSTALLER.md) for the supported Python Guest Operations guard, VM-bound 1Password Environment references (including the [Windows SDK option](INSTALLER.md#windows-sdk-provider)), verified ISO staging, one-key navigation and [locally reviewed masked installer fields](INSTALLER.md#masked-installer-fields).

See [prepared template customization](CUSTOMIZATION.md) for the isolated Ubuntu clone workflow and its approval requirements.

[Unattended serial installation](INSTALLER.md#unattended-serial-installation) is disabled. No installer profile has the required independent evidence.

## Install

Install Node.js and uv. uv provisions the Python runtime and locked dependencies on first launch. The plugin runs without `govc`. The supported `GOVC_*` connection variables below are compatibility aliases for the native clients.

## Use in Codex

Register the public marketplace and install the plugin. For a local development checkout, use `.` as the marketplace source.

```powershell
codex plugin marketplace add mdaneri/vmware-vsphere-mcp
codex plugin add vmware-vsphere@vsphere-local
```

Select VMware vSphere in a new Codex task and ask for the connection status and datacenter inventory. The plugin exposes individual typed tools. Use the tool list for current schemas.

## Use in Claude Code

From this checkout, run `claude --plugin-dir ./plugins/vmware-vsphere` to try the plugin for one session. To install from GitHub, run the following commands.

```shell
claude plugin marketplace add mdaneri/vmware-vsphere-mcp
claude plugin install vmware-vsphere@vsphere-local
```

Start a new session and check `/mcp` for the vSphere server. The plugin includes the `manage-vsphere` skill.

## Use in Claude Desktop

Build the extension from a Git checkout with Python 3.11 or later.

```shell
python packaging/build_desktop.py
```

Open the generated `.mcpb` file in `dist/` with Claude Desktop. Review the local extension permissions before installing. The bundle is unsigned. It includes the server and dependency lockfile. Make sure Claude Desktop can find `uv` on its PATH and restart the app after changing PATH.

Both Claude clients use the same [local profile](#connect) as Codex. Configure it from the checkout, then ask Claude to check connection status and list datacenters. Only grant the vCenter privileges you want the client to use.

## Connect

For a local profile, run this command from the repository. It prompts for the URL, username and password. The URL and username go into the current user's profile. The password goes into Windows Credential Manager, macOS Keychain, or the Linux desktop's Secret Service. Linux requires an unlocked collection and a session D-Bus. Re-run the command to update credentials.

```shell
uv run --locked --project plugins/vmware-vsphere/server python plugins/vmware-vsphere/server/local_profile.py
```

Supply GOVC_URL (an HTTPS URL without embedded credentials), GOVC_USERNAME and GOVC_PASSWORD through the process environment or a secret manager. VCENTER_URL, VCENTER_USER and VCENTER_PASSWORD are accepted aliases. GOVC_DATACENTER can select the default datacenter. Credentials never belong in chat or tool arguments.

To use 1Password directly instead, install its CLI and save the Environment ID under onePasswordEnvironment in the user profile at ~/.config/vmware-vsphere/profile.json. The launcher runs the server under `op run --environment`. Set VSPHERE_CONFIG_DIR to choose a different profile directory. An example 1Password profile is:

```json
{
  "onePasswordEnvironment": "your-environment-id",
  "datacenter": "your-datacenter"
}
```

For a trusted private CA, set GOVC_TLS_CA_CERTS or the profile's caFile to an absolute PEM file path. For an unknown CA, use certificate_inspect to see the endpoint, issuer, expiry and SHA-256 fingerprint. Use certificate_review to approve that exact certificate through a human prompt. A decline preserves existing settings. The plugin stores approved public certificates per hostname and port under the user's profile; rotation requires a new review. If the client cannot display the approval form, run server/review_certificate.py interactively under the configured environment. Standard hostname and expiry checks apply.

## Operations

| Area | Tools and behavior |
| --- | --- |
| Inventory | Read connection status and find datacenters, folders, hosts, pools, datastores, VMs, networks and distributed switches. |
| Placement | Use `datastore_info` for capacity, free space and per-host mounts. Use `host_placement` for an ESXi host's connection and maintenance state and available VM networks, including distributed port groups. |
| Datastore files | Use `datastore_list` to browse file and directory metadata in selected datastores. |
| VMs | Create, inspect, rename, clone and delete. Power on or off, request guest shutdown or restart, manage snapshots, configure boot order, change CPU and memory, and add, grow or detach disks. |
| Console | Use `vm_console_screenshot` with an exact VM inventory path to inspect the console of a powered-on VM. |
| Networking | Add, move, connect, disconnect and remove VM adapters. Create, change and remove standard switches, distributed switches and port groups. Configure VLANs, host membership and uplinks. An explicit uplink list replaces the host's complete backing. |
| OVA | Inspect a descriptor, import with placement and network mappings, or export a powered-off VM to a new OVA. Supply an absolute local or share path accessible to the MCP process. Export staging needs space for the OVF package and its OVA. |
| Content Library | List libraries and items, upload an OVA, capture a VM as an OVF item, and deploy a library item with datastore, pool, folder and network mappings. |
| Transfers | Poll job_status using the returned ID. For OVA jobs, job_cancel waits for the worker to finish or abort its lease. A job may complete if cancellation arrives too late. Check vCenter tasks and target objects before retrying interrupted work. Job handles last for the current server session. |

Use a vCenter account with permission for the requested operation and placement. Guest operations require responsive VMware Tools. For physical uplink changes, identify the intended NIC and review existing backing first.

Pass an exact inventory path or managed object ID from `inventory` to `datastore_info` or `host_placement`. Match a datastore mount's `host_id` to the host's `id` and network IDs to inventory. Capacity and free space are in bytes and are null for inaccessible datastores. Check each mount's `mounted`, `accessible` and `access_mode` fields before selecting the host for storage. Mount accessibility can be null when vSphere omits it. Network results reflect the host's vSphere inventory.

Before creating a VM, use `vm_guest_ids` to look up the guest OS choices for the default VM configuration of the intended host or cluster. Supply exactly one `host` or `cluster` using an absolute inventory path or an ID from `inventory` with the corresponding `kind`. The optional `filter` matches part of the ID or display name case-insensitively, for example `{"cluster": "/DC0/host/DC0_C0", "filter": "rocky"}`. The result identifies the queried placement by kind, name, and ID. Copy the returned `guest_id` verbatim into `vm_create`. [vSphere Environment Browser API](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.EnvironmentBrowser.html)

Get the VM's absolute path with `inventory(kind="vm")` and pass it to `vm_console_screenshot`, for example `{"vm": "/DC0/vm/Installer"}`. The tool returns one PNG image in the MCP response using the configured vCenter account. It reads the VM's power and connection state, then uses the authenticated [GET /screen route used by govc](https://github.com/vmware/govmomi/blob/v0.56.2/cli/vm/console.go) directly. The 30-second capture keeps the PNG in memory and creates no datastore file.

On vCenter 9.1.1 build 25712839, the minimum tested role for `GET /screen` was the Read-only baseline plus `VirtualMachine.Interact.ConsoleInteract` on the selected VM. This privilege permits interactive console access. Scope it to the intended VM. The tool does not use the separate [CreateScreenshot task](https://developer.broadcom.com/xapis/virtual-infrastructure-json-api/latest/sdk/vim25/release/VirtualMachine/moId/CreateScreenshot_Task/post/).

| Added privileges on the VM | Live result |
| --- | --- |
| None | HTTP 401 |
| `VirtualMachine.Interact.CreateScreenshot` | HTTP 401 |
| `VirtualMachine.Interact.ConsoleInteract` | HTTP 200, one decodable PNG |
| Both privileges | HTTP 200, one decodable PNG |

Each case used a fresh login with a disposable SSO user. Effective privileges on the powered-on, diskless VM included only the listed additions and the built-in `System.Anonymous`, `System.Read` and `System.View` privileges. The VM had no network adapter. Removing console access restored the denial. The test retained no images and verified removal of the VM, permission assignment, roles and user. A separate powered-off check returned the expected power-state error.

### Nested virtualization

Pass `nested_virtualization` to `vm_create` or `vm_reconfigure` as a JSON boolean. Use `true` to expose hardware virtualization to the guest or `false` to disable it. Omit the setting to use vSphere defaults on creation or preserve the current setting during reconfiguration.

For an existing powered-off VM, call `vm_reconfigure` with `{"vm":"VirtualMachine:vm-123","nested_virtualization":false}`. The tool never changes power automatically. vCenter checks compatibility and requires `VirtualMachine.Config.Settings` for this [configuration change](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.ConfigSpec.html). Check `vm_info` for `config.nestedHVEnabled`. A missing value is unknown. If verification fails, inspect the returned VM ID before retrying.

### Boot order

Call `vm_boot_order` with an exact VM inventory path or VirtualMachine ID from `inventory` to read its boot order and available device selectors. An empty `boot_order` with `uses_default: true` means the VM uses its firmware defaults. On a powered-off VM, call `vm_boot_order_change` with `action="set"` and an ordered list such as `["cdrom", "disk:2000"]`, using the disk selector returned for that VM. `cdrom` requires a virtual CD/DVD drive. For an installer ISO, attach the media and configure the drive to connect at power on. Use `action="reset"` and omit `order` to restore the default. Both changes return the configured order. Use `vm_power` for the separate power operation. Changes require `VirtualMachine.Config.Settings`. [vSphere VM configuration API](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.ConfigSpec.html)

### Datastores and installer media

Call `inventory` with `kind="datastore"` to get exact inventory paths or IDs for `datastore_list`. This example searches two datastores under `Install Media` for ISO files. Omit `folder` to start at the root and `extension` to include both files and directories. Recursion is off by default.

```json
{
  "datastores": ["/DC0/datastore/LocalDS_0", "/DC0/datastore/LocalDS_1"],
  "folder": "Install Media",
  "recursive": true,
  "extension": ".iso"
}
```

Each match includes the datastore name, datastore-relative path and entry type. An `ok` datastore result with `entries: []` means zero matches. A datastore that could not be searched has `status: "error"` and an error message. Browsing uses the configured vCenter account and requires its `Datastore.Browse` privilege on the selected datastore. [vSphere Datastore Browser API](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.DatastoreBrowser.html)

For [receipt-owned EFI installation](INSTALLER.md#create-an-efi-vm-for-staging), set `host` and `firmware="efi"` and omit both ISO arguments. Verify the actual firmware with `vm_boot_order` before staging.

To create a VM with a directly attached installer, pass `iso_datastore` and `iso_path` to `vm_create` along with the usual placement arguments. For example, use `/DC0/datastore/LocalDS_1` and `Install Media/Linux.iso` while keeping `datastore` set to the disk datastore. For host-local media, set `host` to the inventory path of a host in the selected resource pool with access to both datastores and the selected network. ISO-backed creation requires `Datastore.Browse` on the ISO datastore. The VM stays powered off with its virtual CD/DVD set to connect at power-on. The result includes the VM ID and the configured `[datastore] path` backing.

## VMware Tools Guest Operations

Select the VM's exact managed object ID, such as `vm-123`, from `inventory` with `kind="vm"`. The VM must be powered on with compatible VMware Tools or open-vm-tools running and Guest Operations enabled. `guest_status` reports VMware Tools readiness and can also validate a registered guest credential reference. Guest authentication uses a guest OS account with permission to access the selected files or processes.

For disposable VMs, an operator can [register a separate native guest default](INSTALLER.md#native-guest-default) once and issue short-lived per-VM references. The plugin never selects the vCenter login for guest authentication.

In an interactive terminal, register an alias under the same OS user that runs the plugin. Supply the configured vCenter URL and the exact VM ID. The command prompts privately for the guest username and password and saves both in Windows Credential Manager, macOS Keychain, or Linux Secret Service. Linux requires an unlocked collection and a session D-Bus. Re-run the command to update the credential for that alias.

```shell
uv run --locked --project plugins/vmware-vsphere/server python plugins/vmware-vsphere/server/guest_credentials.py https://vc.example.com/sdk vm-123 maintenance
```

Pass only the alias as `credential_ref`. The reference is scoped to the configured vCenter hostname, port, and VM ID. The plugin uses its existing vCenter connection and the following privileges on the selected VM. The vCenter account also needs inventory visibility for the VM and, for direct ESXi transfers, access to read the runtime host's certificate.

| Tool | vCenter privilege | Use |
| --- | --- | --- |
| `guest_status` | `VirtualMachine.GuestOperations.Query` when checking credentials | Check readiness and optionally validate the reference. |
| `guest_file_list` | `VirtualMachine.GuestOperations.Query` | List an absolute guest path and use `next_offset` to continue a directory listing. |
| `guest_file_download` | `VirtualMachine.GuestOperations.Query` | Copy one guest file to an absolute path on the MCP host. |
| `guest_file_upload` | `VirtualMachine.GuestOperations.Modify` | Copy one local file to an absolute guest path. |
| `guest_process_list` | `VirtualMachine.GuestOperations.Query` | List processes or query an explicit PID for its exit status. |
| `guest_process_start`, `guest_process_stop` | `VirtualMachine.GuestOperations.Execute` | Start an absolute program path with an argument array and receive a PID, or terminate the selected PID. |

Use guest OS path syntax for guest paths and MCP host syntax for local paths. File transfers support individual files, and vSphere restricts guest transfer paths that point to directories or symbolic links. Overwrite defaults to off in both directions. Downloads stage in the destination directory and require hard-link support there when overwrite is off. The MCP host needs HTTPS access to the transfer endpoint returned by vSphere, typically the VM's current ESXi host. A power change or migration can interrupt a transfer. [vSphere Guest File Manager](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.guest.FileManager.html)

Program arguments are encoded for POSIX shells or Windows executables using standard C runtime argument parsing. On POSIX guests some characters in executable paths are rejected because VMware Tools expands them in its shell. Program support depends on the guest OS and VMware Tools. Use `guest_process_list` with the returned PID to read the exit code. VMware Tools retains that result for up to five minutes after completion, and a VMware Tools restart clears it. [vSphere Guest Process Manager](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.guest.ProcessManager.html)

## Verification

GitHub Actions runs the simulator and a native credential-store round trip on Windows, macOS and Linux. CI uses disposable credentials and an isolated simulator, and requires no lab secrets. Live verification on vCenter 9.1.1.0 build 25712839 covered inventory, VM creation and power, hardware changes, snapshots, full clones, standard and distributed switching, OVA file export and reimport, and both upload and VM capture followed by Content Library deployment.

The Content Library fixtures cover the current REST binding, interrupted uploads and uncertain write outcomes. The simulator exercises the legacy REST binding. Live REST verification on vCenter 9.1.1 build 25712839 covered listing, upload, capture and deployment of both items.

The OVA test uses pyVmomi fixtures and loopback HTTPS for disk export and reimport. The simulator lacks `ExportVm`, so its import test uses a local descriptor.

On macOS and Linux use `.ci-tools/vcsim` without the executable suffix. The simulator test starts its own TLS-enabled vcsim, exercises approval and rejection over MCP, and checks VM, network, OVA import and library workflows. It verifies Guest Operations readiness for VMs without VMware Tools. SDK and loopback HTTPS fixtures cover guest authentication, file transfers and process operations because the simulator fixture has no guest OS.

Console screenshot tests verify powered-off and missing VM errors against vcsim. MCP fixtures cover successful image transport and permission failures because vcsim does not serve console images.

The networking checks compare standard networking before and after cleanup and read back distributed uplinks and VLANs. vcsim 0.56.2 lacks `UpdatePortGroup` and accepts distributed MTU edits without applying them. On vCenter 9.1.1 build 25712839, live MCP checks verified isolated standard and distributed switch creation, MTU changes, port group VLAN changes, distributed host membership and cleanup with no physical uplinks. Physical NIC changes remain unverified and require spare NICs isolated from management traffic.

```powershell
uv run --locked --project plugins/vmware-vsphere/server python tests/content_library_rest.py
uv run --locked --project plugins/vmware-vsphere/server python tests/ova_transfers.py
python tests/install_simulator.py .ci-tools
uv run --locked --project plugins/vmware-vsphere/server python tests/simulator.py --vcsim .ci-tools/vcsim.exe
uv run --locked --project plugins/vmware-vsphere/server python tests/guest_operations.py
uv run --locked --project plugins/vmware-vsphere/server python tests/network_checks.py
```

The opt-in live test creates uniquely named VMs, a folder, isolated switches, port groups and a library. It deletes test resources in reverse dependency order. Select the test host with `--host` and `--host-id` and use `tests/lab.py --help` for placement arguments. Provide `--guest-ova` with an Ubuntu cloud appliance to verify VMware Tools power controls, snapshot recovery and guest traffic on both switch types. Provide `--transfer-directory` to exercise a network share. Run this test against an authorized disposable placement.
