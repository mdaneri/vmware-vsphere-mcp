# Guarded Guest Operations and installer media

Use a trusted vCenter profile and an account with full visibility of the selected host, its networks and VMs. For media release this includes all datastore consumers, mounted hosts, templates and snapshots. vCenter can hide objects without returning an error. If visibility is uncertain, stop. Keep exclusive administrative control during changes. vSphere does not provide an atomic inventory check plus Guest Operation, keyboard event or conditional file deletion.

## Review isolation before every Guest Operation

Use inventory IDs such as `host-12` and `network-34`. Call `standard_network_evidence(host_id, network_id)`. It takes two observations and rejects disagreement, inaccessible properties, unsupported backings, inconsistent host/switch/group bindings, multi-host groups and mismatched VM membership. Only VMs on this switch are returned. Powered-off and disconnected devices count. Additional devices expose keys, types, backing types and connection flags without filenames, guest addresses, annotations or program arguments.

Check the vCenter UUID and build against the approved endpoint. Check the host, switch and group keys, VLAN, all sibling groups, bridge, uplinks, VMkernel and service console attachments. For an isolated segment require no bridge or uplinks and no unexpected sibling, host adapter or VM. Compare every VM ID, instance and BIOS UUID, change version, power, NIC backing, MAC and connection flags to the plan. Review other devices for extra paths such as serial or USB. Require Tools readiness for the intended guest. A successful observation alone does not certify isolation.

### Python client

Use the packaged [guarded_guest.py](plugins/vmware-vsphere/server/guarded_guest.py) from the server directory with `uv run --locked python your_script.py`. The client starts the normal stdio plugin launcher with the local profile. Use one client for the sequence. Keep an independently reviewed observation as the baseline. Never auto-approve whatever inventory is present.

```python
from guarded_guest import connect, evidence, guarded_guest

async def check(approved, member_id):
    async with connect() as client:
        current = await evidence(client, approved["host_id"], approved["network_id"])
        # Review current with the policy above before accepting a new baseline.
        before, result, after = await guarded_guest(
            client, approved, "guest_status", vm_id=member_id)
        return current, before, result, after
```

`guarded_guest` accepts the seven guest status, process and file tools. Pass their normal arguments by keyword. It requires membership and exact agreement with the approved observation except for observation time, checks again even on a tool error and returns the raw MCP result between the two observations. Inspect the result for readiness and authentication. A failed post-check or lost transport can mean an operation completed. Stop, inspect state and obtain fresh approval before proceeding. Calls made directly to guest tools have no implicit network guard.

## Optional 1Password Environment references

Default native-store references are unchanged. Use a trusted local profile for vCenter and a separate guest Environment. Never inject the guest Environment into the server or use it as the launcher's vCenter Environment. For the [Windows SDK provider](#windows-sdk-provider), skip the CLI setup. For the default CLI provider, enable desktop integration with a trusted 1Password CLI supporting `op environment secret get`. Set `VSPHERE_GUEST_OP_CLI` to its absolute executable path in the launch environment and restart the server. Keep the profile directory writable only by the operator. By default, create a separate concealed variable in 1Password for each VM. Use the Environment ID, never its name.

Read `vm_installer_state(vm_id)` and validate the returned identities. In the same directory as profile.json (default `~/.config/vmware-vsphere`, override `VSPHERE_CONFIG_DIR`) create `guest-environments.json` with metadata only. Replace all placeholders and set a short timezone-aware expiry.

```json
{
  "op:installer": {
    "url": "https://vc.example.invalid/sdk",
    "vcenter_uuid": "<vCenter UUID>",
    "vm_id": "vm-123",
    "instance_uuid": "<VM instance UUID>",
    "bios_uuid": "<VM BIOS UUID>",
    "environment_id": "<26-character Environment ID>",
    "variable": "INSTALLER_PASSWORD",
    "username": "installer",
    "expires_at": "2030-01-01T00:00:00Z"
  }
}
```

Use `guest_status` with `credential_ref="op:installer"` to validate authentication after Tools is ready. The alias selects only this provider. Each use rechecks identity and expiry and consumes one concealed value through a private pipe with a 15-second timeout per CLI invocation. No guest password is saved in the binding or cached. To revoke, remove the entry and revoke or rotate the variable in 1Password. Stop in-flight work first. Remove the opt-in setting and restart to disable the provider.

### Windows SDK provider

Use plugin 0.5.0 or later with x64 Windows and x64 CPython 3.11–3.13 (for example, set `UV_PYTHON=3.13` before launching). The locked project includes the official 1Password Python SDK on those runtimes. Keep vCenter authentication local and separate.

1. Have the operator provision a service account with read access limited to the guest Environment. Under the Windows identity running the server, protect the UTF-8 token bytes (no BOM, newline or optional entropy) with current-user DPAPI. Store only the raw binary ciphertext on a local fixed drive in a private directory. The file must be owned by that user. Grant access only to that user and optionally SYSTEM and local Administrators. Remove inherited grants to other accounts. Use a regular file without links. Machine scope, plaintext, base64 and PowerShell SecureString exports are unsupported.
2. Independently verify the opaque 26-character Environment ID. Set `VSPHERE_GUEST_SDK_ENVIRONMENT_ID` to that ID and `VSPHERE_GUEST_SDK_TOKEN_FILE` to the absolute file path in the server launch environment. Never pass token or password values in settings, environment variables, commands, chat or tool inputs.
3. Add `"provider": "sdk"` inside the alias in the metadata example above. Keep the verified ID and exact case-sensitive concealed variable name. All aliases sharing that source must use the same provider. Omitted providers retain CLI behavior. Leave `VSPHERE_GUEST_OP_CLI` unset on SDK-only controllers.
4. Restart the MCP server. When authorized, check each alias with `guest_status`. Only the alias goes in `credential_ref`. Each lookup checks the SDK's returned Environment ID and secret metadata inside a disposable worker with a 15-second timeout. Failure stops the operation without CLI or guest keyring fallback.

To disable, stop in-flight operations, remove the SDK settings and aliases, restart the server and revoke the service account as appropriate.

### Share one approved variable between guests

Starting with 0.4.0, use this only when the operator approves the same concealed variable for both guests. Update the installed plugin and restart the MCP server first. Version 0.3.0 rejects repeated sources.

1. Verify each guest independently with `vm_installer_state`. Both must have the same normalized vCenter URL and vCenter UUID. Their VM IDs, instance UUIDs and BIOS UUIDs must each be distinct.
2. In the JSON object above, add `"allow_shared_source": true` inside `op:installer`. Copy the complete entry under a second key such as `op:installer-b`. Keep the same `environment_id` and `variable`. Replace all three VM identity fields with the second guest's verified values and set its own username and expiry. Save both entries together.
3. Call `guest_status` separately for each VM with its own alias. An alias never selects another guest. Every entry for the pair must explicitly opt in with the JSON boolean `true`, including expired entries. A valid expired entry blocks only its own use. A conflicting identity or missing approval blocks sharing.

Stop in-flight operations before editing the file. To withdraw one alias, remove its entry. Remove the flag from the remaining entry to restore the single-source default. Rotating or revoking the shared variable affects both guests.

## Create an EFI VM for staging

Use 0.10.0 or later. Keep one MCP server session and exclusive administrative control throughout. Review `standard_network_evidence` for the approved isolated standard network before creation and again after adding the VM. Host access alone cannot establish isolation.

1. Resolve exact inventory IDs or paths in one datacenter. Use `vm_guest_ids` on the selected host. Call `vm_create` with the approved VM name, folder, pool, disk datastore, network, guest ID, CPU, memory and disk size. Supply `host` and `firmware="efi"`. Omit `iso_datastore` and `iso_path`. The host must belong to the pool's compute resource and confirm guest firmware support, writable storage and network access.
2. Match the returned VM ID and UUIDs to fresh `vm_installer_state` and `vm_info` reads. Check the host, pool, powered-off state, `config.firmware`, one new disk, one NIC on the intended network, a free IDE or SATA slot and no CD/DVD drive. Confirm `vm_boot_order` shows `efi` and no CD selector. If verification fails, inspect the created VM by ID before considering another create.
3. Follow [Task-owned ISO](#task-owned-iso) below. After attachment inspect the drive and use `vm_boot_order_change` while powered off if needed. Verify the order before separate power-on. Refresh installer state after every change. Keep the original receipt for masked fields and powered-off detachment. A directly attached ISO cannot establish receipt ownership.

With a host and no ISO, omitted firmware selects BIOS. Without a host or ISO the original BIOS creation path still returns `Completed`. Direct ISO creation leaves firmware selection to vSphere. Explicit firmware requires a host and excludes direct ISO arguments.

## Task-owned ISO

1. Get the exact vCenter UUID, datastore ID and host mounts. Use `installer_iso_verify(vcenter_uuid, datastore_id, path)` for read-only size and SHA-256 of an existing canonical relative ISO. Verification grants no ownership.
2. For new media call `installer_iso_stage(vcenter_uuid, datastore_id, source, sha256)` with the absolute local file and independently trusted lowercase digest. All mounts must be accessible and writable. The plugin reserves a random directory and hashes local, streamed and read-back bytes. Transfers use the leased vCenter HTTPS origin, 16 GiB maximum, 30-second socket timeout and a 15-minute transfer budget per direction. Keep the receipt private in the same running server.
3. Create a powered-off VM without media, then pass the complete fresh `vm_installer_state` result as `expected` to `installer_iso_change(receipt, expected, attach=true)` for a powered-off VM with a free IDE or SATA slot. This adds a dedicated drive. Confirm the backing and boot order. Power operations are separate.
4. After shutdown, refresh state and use `attach=false` to remove only the drive recorded by this receipt for this VM. Check the returned target and backing. Inspect boot order again.
5. After all references are gone, `installer_iso_release(receipt)` checks bytes and attachment inventory and deletes only the receipt file. The empty directory is retained. Never move or rename the staged file. A server restart invalidates receipts. For interrupted work, inspect the reported directory with `datastore_list`, verify any remaining file, and inspect VM devices and tasks. Leave unproven files in place for manual reconciliation. Never blindly repeat writes.

## Installer navigation before Tools

Inspect the exact VM console with `vm_console_screenshot`. Obtain explicit operator approval for one non-secret menu event. Pass the complete fresh `vm_installer_state` result as `expected`, one of `Up`, `Down`, `Left`, `Right`, `Enter`, `Escape`, `Tab` as `key`, and `authorized=true` to `vm_installer_key`. The powered-on identity includes boot time and configuration version. The plugin submits once and checks the event count and identity. Check the console again for the actual effect, especially on an unknown outcome. Never automatically resend. Do not use at any credential prompt.

Unattended serial credential delivery is disabled. The [installer qualification assessment](docs/serial-qualification/README.md) describes the evidence required to evaluate a candidate. It grants no permission to send input or change transports.

## Masked installer fields

Use version 0.9.0 or later on an interactive Windows desktop with Tk available in the [Windows SDK provider](#windows-sdk-provider) Python runtime. Update the plugin, restart the MCP server and open a fresh client session. Verify discovery of `vm_installer_field` **before** staging. A restart loses all staging, attachment and confirmation receipts. No existing VM or attached ISO can be adopted through this operation.

1. Follow the SDK setup above. Add `"installer_fields": true` only to the approved `"provider": "sdk"` entry in the private guest-environments.json file. Verify the alias, username, URL, three VM identifiers, vCenter UUID, expiry and concealed source independently. Use a dedicated alias per local account. Remove the opt-in after installation. Keep tracing, screen recording, crash dumps and console logging off. Trust the controller, vCenter, host, guest installer and all console administrators with the input.
2. Stage and attach the independently approved ISO as above. Configure CD first, with exactly one CD drive, then boot. Require verified TLS, full visibility for both UUID searches, exclusive control of VM and media, Tools not running, and a known US keyboard with Caps Lock off. Confirm actual ISO boot independently. Boot order and an attached ISO alone cannot establish which code is running.
3. At an empty, visibly focused, masked **new local password** prompt, obtain explicit operator permission. Call `vm_installer_field` with the full fresh `vm_installer_state` as `expected`, the staging `receipt`, independently approved lowercase ISO `sha256`, `credential_ref="op:installer"`, `field="password"` and `authorized=true`. Never supply a value. Only 1–64 printable US ASCII characters excluding space are supported. Verify the installer accepts the length and characters without truncation, echo, automatic advance or submission.
4. The human operator must check the local review window against the intended VM, account, field, ISO digest and visible focus. Reject any doubt, clipping, transient prompts or invisible focus. The window shows only a pre-input frame in memory. It times out after 55 seconds. The plugin hashes the staged bytes again, rechecks the SDK binding and concealed value, VM, boot, drive and Tools state, then requires identical full-frame pixels within a three-second final capture. The review and rechecks must fit within 120 seconds from first capture. Slow reads can finish later without authorizing input. A blinking cursor can cause rejection.
5. One accepted USB batch sends only field characters. Acceptance does not prove guest effect. The operator must privately verify masking and move focus manually. For confirmation repeat with fresh state, separate authorization and `field="confirmation"` within five minutes. It needs a distinct reviewed frame and unchanged boot, configuration, receipt, alias file and credential. A process-private keyed digest links the two calls. No password or scan codes are retained for confirmation. The tool never sends Tab or Enter, captures a post-write frame or returns images, event counts or values.

**Stop on uncertainty.** vSphere cannot atomically bind input to a widget. Local human review plus pixel equality cannot detect invisible focus changes or a switch after capture. Never automate approval, use the tool on a login, shell or unmasked field, or take screenshots of potentially exposed input. If the review fails before input, resolve the cause and start a new review. For a timeout, partial count, lost response or unexpected echo, assume delivery and possible disclosure. Do not replay or restart to clear guards. Stop automation, reconcile privately, rotate the credential if exposure is possible and recover the installer manually. A failed write blocks further field attempts for that VM boot in the server. Each alias gets at most one password and one confirmation per boot.

## Native guest default

Install the updated plugin (0.6.0) with Node.js and uv, restart the MCP server and start a fresh client session. Use the same OS user, unlocked credential store and configuration directory for setup and runtime. The [local vCenter profile](README.md#connect) supplies the management login as before. This independent guest option needs no 1Password provider.

1. Call `guest_default_status(vm_id="vm-123")` for an inventory VM. Verify the returned normalized HTTPS URL, vCenter UUID, VM ID, BIOS UUID and instance UUID against trusted inventory. The `available` flag indicates a readable guest default for that endpoint and vCenter. It does not test guest login or require running Tools. Missing, invalid or locked defaults report false.
2. To opt in, the operator runs the following command privately from the matching checkout, substituting the verified endpoint and vCenter UUID. Enter the guest username and password only at the hidden prompts. This authorizes use of that guest account across explicitly selected VMs on this vCenter. Use a dedicated least-privilege account. Keep access to the plugin and configuration directory restricted.

```shell
uv run --locked --project plugins/vmware-vsphere/server python plugins/vmware-vsphere/server/guest_default.py https://vc.example.com/sdk 33333333-3333-3333-3333-333333333333
```

3. Recheck availability and verify each target separately. Call `guest_default_bind` with these fields, replacing every example pin with its approved value. The lifetime is an integer from 1 to 86400 seconds.

```json
{
  "url": "https://vc.example.com/sdk",
  "vcenter_uuid": "33333333-3333-3333-3333-333333333333",
  "vm_id": "vm-123",
  "bios_uuid": "11111111-1111-1111-1111-111111111111",
  "instance_uuid": "22222222-2222-2222-2222-222222222222",
  "ttl_seconds": 900
}
```

4. Retain the returned `vm_id`, `credential_ref` and UTC `expires_at`. Pass that exact `native:` plus 32 lowercase hex digits as `credential_ref` to `guest_status` and all guest file and process tools. Require `authenticated=true` before proceeding. Omission checks readiness only. Bare aliases and `op:` aliases still select their original providers. No failure switches provider.
5. Stop in-flight work and call `guest_default_release(vm_id=..., credential_ref=...)` for each binding. This works locally even after VM deletion. Only a matching pair returns `released=true`. Release leaves other bindings and the default intact.

The native store holds one guest entry per normalized URL and vCenter UUID. Re-registering rotates its revision and invalidates previous references. The profile directory's `guest-bindings.sqlite3` contains only binding metadata. Each use checks identity, expiry, revision and release. Active bindings cannot share a VM ID, BIOS UUID or instance UUID on that endpoint and vCenter. Release before rebinding. Lost references expire automatically. To disable the default entirely, remove its dedicated `vmware-vsphere/guest-default/` entry in the OS credential store.

## Unattended serial installation

**Disabled for every installer.** There is no serial MCP tool, approved profile, configuration switch or credential path. Do not substitute keyboard input, scrape prompts or switch transports automatically. One-key navigation still needs separate approval and must stop at credential fields. Any graphical recovery requires its own authorization and local human review. Never automate that approval.

### What is missing

The locked pyVmomi schema for `VirtualSerialPort.URIBackingInfo` describes a service URI, direction and optional proxy URI. [Installer state](plugins/vmware-vsphere/server/installer.py) separately identifies a VM, its configuration and boot time. Neither observation authenticates which boot is behind a TLS peer. A trusted gateway could present the same certificate and relay identical bytes from a different VM, a prior session or a different process. A staged ISO receipt proves neither what booted nor what currently owns the terminal.

Even an exact prompt can be displayed while a field is populated, another account has focus, echo is enabled or another writer controls the stream. Polling again leaves a race between observation and input. The repository contains no independent verifier for either the route or the terminal state.

### Protocol draft and outstanding decisions

Review the [installer credential protocol](SERIAL_PROTOCOL.md) and run `python tests/serial_protocol.py` for the offline stage 2.1 vectors. They describe an installer-owned credential slot and one-use transactions. They do not enable serial delivery.

The [Stage 3 loopback integration](SERIAL_PROTOCOL.md#stage-3-loopback-integration) exercises the same transactions over mutual TLS using public markers, synthetic verifier claims and an in-memory lock. There is no live installer or activation path.

Maintainers must nominate a specific installer build and independently trusted evidence source, or keep serial delivery disabled. The draft and its synthetic fixtures need independent review. Actual support requires evidence of both guarantees below, including how trust is provisioned and revoked.

1. Bind a fresh challenge and authenticated encrypted connection to one exclusive route, the unique vCenter VM and current boot, and the running installer measured against an approved ISO SHA-256 and version-specific profile. Prove the binding cannot survive reconnect, rerouting or reboot. Reject shared, ambiguous, plaintext and downgrade paths.
2. For each allowed step, authenticate the account, empty focused field, disabled echo and current input owner on that same channel. Require single-use evidence and an interlock that rejects input if any state changes before consumption. Include bounded framing, deadlines, transition limits and definitive acknowledgements. A prompt regex, certificate pin or unverified guest assertion cannot supply these guarantees.

A future implementation needs independent review and a new release. Require explicit, expiring, revocable, single-install approval covering all those pins, endpoint, accounts, references and ordered steps. Consume it once across processes and restarts. Before each sensitive input recheck trusted vCenter identity, unique VM identifiers, host, power, configuration, boot, absent Tools, media bytes and receipt-owned attachment. Require explicit VM-bound concealed 1Password SDK opt-in, current binding and expiry, supported encoding and unchanged value across steps. Keep values and reversible input out of arguments, outputs, transcripts, screenshots, logs, errors and files. Never expose a terminal or free-form sender.

On timeout, drift, partial write or uncertain outcome, stop and treat input as potentially accepted. Do not reconnect, replay, submit or fall back. Revoke the approval and route, stop in-flight work, withdraw the SDK binding and rotate any potentially exposed credential. Independently reconcile VM identity, boot, installer and account state without recording sensitive input before seeking new authorization.

### Offline evidence experiment

Run `uv run --locked --project plugins/vmware-vsphere/server python tests/serial_evidence.py`. The test checks the current MCP surface and SDK backing schema. A loopback peer uses a temporary test certificate. A private in-process queue stands in for the missing trusted observer. The fictional two-step sequence exchanges only public markers and models rotation with fixed test bytes. A short frame stops the trial. The queue, channel comparison and in-memory approval are test assumptions, not a deployable attestation scheme. No installation, SDK lookup, persistent authorization or real credential delivery is tested or enabled.
