# VMware vSphere plugin architecture

The plugin uses native Python vSphere clients. The optional guest Environment provider invokes the operator-selected 1Password CLI. Only simulator tests require `vcsim`. Existing connection aliases work without `govc`. See [Install](README.md#install).

## Current session management

Console screenshots use the shared SOAP session for an authenticated HTTPS GET to vCenter.

The [session manager](plugins/vmware-vsphere/server/sessions.py) serves all existing pyVmomi tools. SOAP and REST authenticate independently on first use. After 15 minutes of inactivity the next request replaces the idle client. The manager checks approved certificates before reuse and retires clients when connection settings change. Each task wait polls its own task. Shutdown stops polling and drains workers before logout.

[Inventory and VM inspection](plugins/vmware-vsphere/server/inventory.py) use the shared SOAP session. Within a lease, use `resolve(si.content, selector, vim.VirtualMachine)` with the appropriate managed type. For powered-on VMs, resolve the host once and use `host_vms(si.content, host, powered_on=True)`. The public inventory tool continues to list all matching IDs and paths.

The launcher supplies the datacenter, CA settings and 1Password environment at startup. Restart the server to pick up changes to launcher inputs. Reconfiguring a local profile replaces the profile file and refreshes the keyring lookup on the next call.

OVA inspection reads the local descriptor without extracting archive paths. Import and export use the shared SOAP session for OVF specifications and HTTP NFC leases. A worker streams payloads over HTTPS using the certificate or thumbprint supplied by the lease. A separate heartbeat keeps the lease active during blocking I/O. Cancellation waits for lease cleanup, and an uncertain outcome requires checking vCenter before retrying.

## How 0.1.2 worked

Codex starts the [Node.js launcher](plugins/vmware-vsphere/server/launch.cjs), which applies the local profile and starts the [Python MCP server](plugins/vmware-vsphere/server/main.py) through `uv`. The server exposes 67 tools over stdio. [Prepared template customization](CUSTOMIZATION.md) keeps single-use plans and task receipts in process memory. See [installer controls](INSTALLER.md) for the public Python guard and receipt lifetime.

The [backend](plugins/vmware-vsphere/server/backend.py) starts a new process for each `govc` command with session persistence disabled. Tools that use pyVmomi directly open a vCenter session and disconnect when the operation ends. For example, `vm_create` uses the CLI for a blank VM and pyVmomi when attaching an installer ISO. Guest file transfers already use [direct HTTPS](plugins/vmware-vsphere/server/guest_transfer.py) after Guest Operations issues a transfer URL.

## Current architecture

The MCP tools keep their public names, inputs, and result semantics. The Python server owns authentication, object selection, task tracking, and error reporting. Each operation uses the API that exposes the required functionality.

```mermaid
flowchart TD
    Client["Codex"] -->|stdio| Server["Python MCP server"]
    Server --> Tools["Tool handlers and transfer jobs"]
    Tools --> Sessions["Shared session manager"]
    Profile["Profile, credentials and TLS trust"] --> Sessions
    Sessions --> SOAP["pyVmomi"]
    Sessions --> REST["Python REST client"]
    SOAP -->|SOAP| VC["vCenter Server"]
    REST -->|REST| VC
    Tools --> Streams["HTTPS file and image transfers"]
    Streams -->|Validated endpoint| VC
    Streams -->|Authorized transfer URL| ESXi["ESXi host"]
```

### Session lifecycle

The MCP server creates one session manager at startup. The manager resolves the configured endpoint, identity, datacenter, and trust policy. It creates SOAP and REST clients on first use and manages their authentication state separately. See the [Web Services session manager](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.SessionManager.html) and [Automation API session](https://developer.broadcom.com/xapis/vsphere-automation-api/latest/api/session/post/).

- **Reuse.** Share clients only within the same endpoint, identity, and trust configuration. Coordinate login and refresh across concurrent requests. Run blocking SDK calls outside the MCP event loop and isolate concurrent task waits.
- **Expiry.** Retry a safe read once after confirmed session expiry. If a write loses its response, check the task reference or resulting object before taking further action. For example, a timeout after clone submission must never trigger a second clone automatically. Report an unknown outcome when the first request cannot be reconciled.
- **Trust and credentials.** Preserve [existing profiles and certificate review](README.md#connect). Retire stale clients when credentials or trust settings change. Keep guest credential references scoped to the selected VM. Exclude passwords, session tokens, and transfer URLs from logs and tool errors.
- **Shutdown.** Stop accepting work, settle or cancel active workers, release transfer resources, and close the authenticated clients. Report any remote task whose outcome remains uncertain.

### Inventory and transfers

For a request such as “which VMs are powered on at this host?”, resolve the host once and query VM names, IDs, power states, and host references in batches. Follow pagination and release temporary views. This avoids a full `vm_info` call for each VM. Preserve exact path and managed object ID selection when names repeat. See the [PropertyCollector API](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.html).

Keep the existing `job_status` and `job_cancel` interface for long-running transfers. Stream file contents to the validated destination with credentials scoped to that transfer. For OVA operations, report progress and complete or abort the [HTTP NFC lease](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.HttpNfcLease.html). For Content Library uploads, finalize or cancel the [update session](https://developer.broadcom.com/xapis/vsphere-automation-api/latest/content/). After interruption, reconcile remote work before reporting the result or retrying.

## Migration history

The [migration tracker](https://github.com/mdaneri/vmware-vsphere-mcp/issues/16) covers the changes below.

| Work | Current path in 0.1.2 | Current implementation | Issue |
| --- | --- | --- | --- |
| Authentication | Per-call SDK sessions and CLI processes | Shared SOAP and REST session lifecycle, including existing SDK tools | [#17](https://github.com/mdaneri/vmware-vsphere-mcp/issues/17) |
| Inventory and inspection | `about`, `find`, `vm.info`, `device.ls` | pyVmomi object resolution and batched property reads | [#18](https://github.com/mdaneri/vmware-vsphere-mcp/issues/18) |
| VM lifecycle and hardware | CLI commands plus SDK creation with an ISO | pyVmomi tasks for creation, power, snapshots, clones, disks, and adapters | [#19](https://github.com/mdaneri/vmware-vsphere-mcp/issues/19) |
| Host and distributed networking | CLI and SDK calls | pyVmomi switch, uplink, and port group operations | [#20](https://github.com/mdaneri/vmware-vsphere-mcp/issues/20) |
| Console screenshots | `govc vm.console -capture` | Authenticated image retrieval with a validated PNG response | [#21](https://github.com/mdaneri/vmware-vsphere-mcp/issues/21) |
| Content Library | `govc library.*` | REST for item management, upload, [OVF capture and deployment](https://developer.broadcom.com/xapis/vsphere-automation-api/latest/vcenter-ovf/) | [#22](https://github.com/mdaneri/vmware-vsphere-mcp/issues/22) |
| OVA files | CLI inspection, import, and export plus local Python packaging | Local descriptor handling, pyVmomi tasks, and HTTPS streaming | [#23](https://github.com/mdaneri/vmware-vsphere-mcp/issues/23) |
| Installation and tests | CLI discovery, simulator setup, and lab helper commands | Python clients and fixtures, with `vcsim` retained for simulation | [#24](https://github.com/mdaneri/vmware-vsphere-mcp/issues/24) |

## Completion criteria

- Compare the packaged MCP tool catalog, schemas, and representative results with the 0.1.2 baseline. Cover consumers that parse CLI-generated JSON, paths, or device names.
- Exercise concurrent requests, expired sessions, permission failures, certificate changes, interrupted transfers, and uncertain task outcomes. Verify that disk detachment retains backing files and guest shutdown never escalates to forced power-off.
- Run the packaged server and tests on Windows, macOS, and Linux without installing, downloading, or invoking `govc`. Preserve supported `GOVC_*` connection settings as compatibility aliases.
- Update [installation and verification instructions](README.md#install) and [release notes](VERSIONS.md) as the migration ships. Identify simulator coverage and record the build for any live vCenter verification.
