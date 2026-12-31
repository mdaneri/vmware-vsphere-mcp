# Stage 4A · Installer compatibility assessment

**Decision — no installer has been qualified.** First establish whether an installer maintainer can supply a reproducible build and identify an existing private credential operation or a specific integration point for one. If that is unavailable, stop here. If it is available, require an independent review of the [trust architecture](TRUST.md), [evidence checklist](EVIDENCE.md) and [verification matrix](VERIFICATION.md) before implementation.

This assessment covers [issue #50](https://github.com/mdaneri/vmware-vsphere-mcp/issues/50) against [draft PR #52](https://github.com/mdaneri/vmware-vsphere-mcp/pull/52) at [Stage 3 commit 30b5793](https://github.com/mdaneri/vmware-vsphere-mcp/tree/30b579302f5d9fa05666afde49281947b3f737f6). The pinned [protocol](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/SERIAL_PROTOCOL.md) and [installer guide](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/INSTALLER.md) define the proposed safety requirements. Both links refer to the reviewed draft. This assessment does not depend on merging that draft. The issue permits synthetic fixtures and loopback TLS only. These documents authorize no build, installation, infrastructure change, credential access, release or activation.

## Candidate assessment

[Issue #48](https://github.com/mdaneri/vmware-vsphere-mcp/issues/48) establishes an offline pre-Tools account setup with password and confirmation fields. Neither issue identifies a product release, source revision, signed ISO digest, installed account list, UART configuration or service owner. A masked prompt establishes none of these. No candidate artifact was examined. This is an assessment of the required capabilities, with a build-specific decision deferred.

| Candidate path | Evidence available | Disposition |
|---|---|---|
| Existing graphical installer | Human-visible masked fields | Outside serial scope. Keep [#49](https://github.com/mdaneri/vmware-vsphere-mcp/pull/49) separate with independent authorization and human review. |
| Stock serial console or concentrator | Network serial backing, possible TLS and routing information | Reject for credential delivery. No proof of the sole consumer, running image, empty field or continued suppression of echo. |
| Existing installer with a documented private service | No service contract or build supplied | Evaluate only if its maintainer supplies equivalent controls and evidence for every requirement below. |
| Maintainer-controlled installer build with a measured service | Proposed first candidate | Bounded design review only. Requires source access, signing owner, independent verifier and enforceable consumption authority. |
| Stage 3 fictional profile | [Loopback harness](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/tests/serial_loopback.py) and [synthetic vectors](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/tests/serial_protocol.json) | Regression baseline only. The public marker increments an in-memory counter. Never promote the fixture or its identities into a real profile. |

## First candidate intake

Copy the [installer nomination and maintainer decision template](NOMINATION.md) into the restricted review system. Keep completed records out of GitHub. The template records Stage 4C prerequisites and grants no authority.

Select one exact build and one narrowly scoped workflow. Record the following in a restricted, non-secret qualification record. Every entry is currently **missing**.

| Responsible party | Required decision or input |
|---|---|
| Installer maintainer | Product, release, architecture, source repository and immutable revision, supported build process, authority to modify and redistribute, independent reviewer. |
| Release owner | Signed build provenance, signing trust and withdrawal policy, exact ISO size and SHA-256, boot chain, loaded modules, installer service and policy measurements. Include any late-loaded or mutable inputs. |
| Account workflow owner | Exact ordered account and operation pairs, creation and confirmation semantics, intended effects and durable completion point. Define permitted byte lengths and encoding without normalization, truncation or hidden submission. |
| Platform owner | Target vCenter and ESXi versions, VM hardware, firmware, boot policy, serial backing and exclusivity controls, topology and rollback boundaries. Explain how the boot and exclusive route epoch can be identified before a grant without opening the serial connection. Provide a design inventory only. |
| Security owner | Review the enrolled identities, route and measurement verifier, external ledger and secret-handling model in [Stage 4B](TRUST.md). Name independent reviewers and the party empowered to revoke each trust decision. |

## Required installer changes or equivalent existing capabilities

1. Include the service and its immutable policy in the reviewed boot chain. Start only in the approved installation phase before Tools. Claim a dedicated UART exclusively. Exclude firmware output, login shells, terminal forwarding, mirrored consoles, debug readers and host capture paths from the credential channel.
2. Integrate with the installer account implementation. Provide a closed list of operations. Reserve one empty private field for the exact account with exclusive focus, echo, tracing and logging disabled. Block every competing input or output path. Invalidate on any state transition, including loss and restoration of focus.
3. Participate in the verifier challenge and authority decision. Accept one bound ticket per step, reject stale or uncertain authority, and expose input only to the approved operation inside the consumption boundary. Acknowledge definitive consumption separately from installation success.
4. Keep confirmation explicit. The current profile limit is two steps total. A build requiring more steps, additional accounts beyond that limit, implicit Enter or an unreviewed transition is unsupported. Never split the workflow to evade the limit.
5. Clear transient data on every exit. Disable the service and release the route on completion or abort. Demonstrate that installed systems, recovery boots, cloned images and restored snapshots cannot resume the grant.

## Disposition and next work

- **4A remains blocked** until a named maintainer supplies the intake package and an independent reviewer maps each capability to the actual source and build. Reassess every new digest, configuration or dependency.
- **4B remains a proposal** until all design decisions and non-secret evidence requirements have owners and independent acceptance. An unresolved requirement means unsupported.
- **4C** would be a separately scoped installer implementation using synthetic operations only. **4D** would require new written authorization for an isolated real environment and a distinct non-credential test operation. Never enable the production recipient to accept the Stage 3 marker.
- **4E** would qualify failures and recovery. **4F** would require separate credential-specific authorization and a reviewed private payload design. No later phase is implied by completion of an earlier one. Navigation, graphical review and release approval remain independent.
