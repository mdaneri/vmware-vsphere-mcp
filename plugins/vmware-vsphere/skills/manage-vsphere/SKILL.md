---
name: manage-vsphere
description: Manage vCenter virtual machines, adapters, standard and distributed switches, OVA files and Content Library appliances through the vmware-vsphere tools.
---

Start with connection_status and inventory. Select exact objects in the operator's datacenter. For a VM, inspect vm_info and vm_devices before changing hardware. Guest shutdown and restart require a responsive VMware Tools guest. Use snapshot_change for explicit snapshots and vm_clone for independent copies.

Before creating a VM for a particular OS, use vm_guest_ids with the intended host or cluster from inventory. Filter by the OS name or ID and use the returned guest_id exactly as shown in vm_create.

Use vm_console_screenshot with the exact absolute VM path from inventory to inspect the visible console of a powered-on VM. The returned PNG can show the installer, boot menu or firmware state.

For boot order, call vm_boot_order with the exact VM inventory path or ID and use its device selectors. On a powered-off VM, call vm_boot_order_change with an explicit order to set it or use reset to restore the firmware default. For ISO boot, confirm the CD/DVD drive has the intended ISO attached and will connect at power on. Use vm_power for separate power operations.

Use datastore_list with exact inventory paths or Datastore IDs from inventory to browse selected datastores. Omit folder to browse the root. For ISO searches, set recursive to true and extension to .iso. Check each datastore's status before reporting zero matches.

To attach an installer during vm_create, pass iso_datastore and the datastore-relative iso_path together. Keep datastore set to the disk datastore. For host-local media, select a host in the requested pool with access to both datastores and the network. Verify the returned VM ID and CD/DVD backing. The VM remains powered off and the drive connects at power-on.

For VMware Tools Guest Operations, use the exact VM ID from inventory and call guest_status to check readiness. Use an operator-approved credential_ref provisioned for that VM. Select the exact guest path and MCP host path for each transfer. Select the absolute guest program and argument array for guest_process_start. Query its PID using guest_process_list, and use guest_process_stop only with the operator-selected PID. Keep credential values and other secrets out of tool arguments.

Standard switches and their port groups belong to a host. A distributed switch belongs to the datacenter and must have a participating host before a VM on that host can use its port group. For host membership or uplink changes, identify the exact host, switch, existing backing and intended physical NICs. An uplink list replaces the entire backing. Keep the management path reachable. Use managed object IDs where a tool requests an ID.

For VM placement, use datastore_info for capacity and host mount access, and host_placement for the host's connection state, maintenance state and available networks. Match the datastore mount's host_id to the host ID. Check that the mount is mounted, accessible and readWrite for operations that write to storage.

Inspect an OVA, map every descriptor network, and supply folder, datastore and resource pool. OVA paths are absolute paths on the MCP host, including accessible shares. Use a powered-off VM for export. Use library_upload for an appliance file, library_capture for an existing VM, and library_deploy to deploy a library item. Poll job_status until terminal and verify the resulting VM, library item or file. After cancellation or a failed transfer, inspect the target for incomplete operations before retrying.

Use profile or process environment credentials. Keep credentials out of tool arguments. On an unknown certificate, present its identity and fingerprint and call certificate_review for an operator decision. A changed certificate requires fresh approval. Report which operations were verified on a real vCenter and its build.
