---
name: manage-vsphere
description: Manage vCenter virtual machines, adapters, standard and distributed switches, OVA files and Content Library appliances through the vmware-vsphere tools.
---

Start with connection_status and inventory. Select exact objects in the operator's datacenter. For a VM, inspect vm_info and vm_devices before changing hardware. Guest shutdown and restart require a responsive VMware Tools guest. Use snapshot_change for explicit snapshots and vm_clone for independent copies.

For prepared Ubuntu template customization, use customization_plan and optionally customization_catalog. Confirm image preparation, exclusive change control, exact IDs, isolated disconnected networking and explicit operator approval before customization_deploy. Poll customization_status and verify the new identifiers before separate power approval. Never retry uncertain writes, supply credentials, change shared specs or fall back to another path. Use customization_release only for authorized unused plans.

Before creating a VM for a particular OS, use vm_guest_ids with the intended host or cluster from inventory. Filter by the OS name or ID and use the returned guest_id exactly as shown in vm_create.

Use vm_console_screenshot with the exact absolute VM path from inventory to inspect the visible console of a powered-on VM. The returned PNG can show the installer, boot menu or firmware state.

Set nested_virtualization to true or false on vm_create or a powered-off vm_reconfigure only when requested. Omit it to keep defaults or existing settings. Verify config.nestedHVEnabled with vm_info.

For boot order, call vm_boot_order with the exact VM inventory path or ID and use its device selectors. On a powered-off VM, call vm_boot_order_change with an explicit order to set it or use reset to restore the firmware default. For ISO boot, confirm the CD/DVD drive has the intended ISO attached and will connect at power on. Use vm_power for separate power operations.

Use datastore_list with exact inventory paths or Datastore IDs from inventory to browse selected datastores. Omit folder to browse the root. For ISO searches, set recursive to true and extension to .iso. Check each datastore's status before reporting zero matches.

For receipt-owned EFI installation, review standard_network_evidence for isolation, then use vm_create with the exact host, firmware="efi" and no ISO arguments. Check the returned identifiers, powered-off placement, NIC, disk and empty slot against vm_info, vm_installer_state and vm_boot_order. Recheck isolation. Stage and attach with the same server session and retain the receipt through detachment.

To attach an installer during vm_create, pass iso_datastore and the datastore-relative iso_path together. Keep datastore set to the disk datastore. For host-local media, select a host in the requested pool with access to both datastores and the network. Verify the returned VM ID and CD/DVD backing. The VM remains powered off and the drive connects at power-on.

For VMware Tools Guest Operations, use the exact VM ID from inventory and call guest_status to check readiness. Use an operator-approved credential_ref provisioned for that VM. For an explicitly approved native guest default, check guest_default_status and compare all identity fields with the intended VM before guest_default_bind. Use only the returned native: reference for that VM and release it with guest_default_release when done. Stop on missing approval, unavailability or drift. Never substitute the management login. Select the exact guest path and MCP host path for each transfer. Select the absolute guest program and argument array for guest_process_start. Query its PID using guest_process_list, and use guest_process_stop only with the operator-selected PID. Keep credential values and other secrets out of tool arguments.

For guarded work, call standard_network_evidence with exact host and standard network IDs before and after each Guest Operation. Compare the vCenter, switch, all sibling groups, VLANs, uplinks, host adapters, VM identities, device paths and disconnected NICs with the approved plan. Stop on missing visibility, change or mismatch. The packaged guarded_guest.py client compares a reviewed baseline around one guest tool. For an operator-provisioned expiring 1Password binding use only its op: alias as credential_ref. Never read, display or inject the guest Environment.

For staged media, call installer_iso_stage with the vCenter UUID, exact writable datastore ID, local absolute source and trusted SHA-256. Use installer_iso_verify for existing files. Keep the receipt in the same server session. Use a fresh vm_installer_state result as expected for installer_iso_change on a powered-off VM. Attach with true and remove the recorded drive with false. Verify backing and boot order. Use installer_iso_release only after detachment and with complete attachment visibility. Inspect any uncertain task or partial file before further action.

For pre-Tools installer navigation, inspect vm_console_screenshot and vm_installer_state for the exact powered-on VM. Obtain explicit permission for one key. Call vm_installer_key with that complete fresh expected state, authorized=true and only Up, Down, Left, Right, Enter, Escape or Tab. Never enter text or credentials. Inspect the console again. On unknown outcome stop without replay.

Use vm_installer_field only for an explicitly approved new local password or its confirmation before Tools, with an opted-in Windows SDK alias, same-session staged ISO receipt, independently approved sha256, full fresh expected state and authorized=true. Require exclusive control and a human to review the focused empty masked field in the local window for every call. Never automate review, accept plaintext, take follow-up screenshots or use navigation keys at credential prompts. The operator moves focus manually. Confirmation requires a different frame within five minutes. Stop on any ambiguity or uncertain outcome, never replay and reconcile privately.

Standard switches and their port groups belong to a host. A distributed switch belongs to the datacenter and must have a participating host before a VM on that host can use its port group. For host membership or uplink changes, identify the exact host, switch, existing backing and intended physical NICs. An uplink list replaces the entire backing. Keep the management path reachable. Use managed object IDs where a tool requests an ID.

For VM placement, use datastore_info for capacity and host mount access, and host_placement for the host's connection state, maintenance state and available networks. Match the datastore mount's host_id to the host ID. Check that the mount is mounted, accessible and readWrite for operations that write to storage.

Inspect an OVA, map every descriptor network, and supply folder, datastore and resource pool. OVA paths are absolute paths on the MCP host, including accessible shares. Use a powered-off VM for export. Use library_upload for an appliance file, library_capture for an existing VM, and library_deploy to deploy a library item. Poll job_status until terminal and verify the resulting VM, library item or file. After cancellation or a failed transfer, inspect the target for incomplete operations before retrying.

Use profile or process environment credentials. Keep credentials out of tool arguments. On an unknown certificate, present its identity and fingerprint and call certificate_review for an operator decision. A changed certificate requires fresh approval. Report which operations were verified on a real vCenter and its build.
