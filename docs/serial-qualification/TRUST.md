# Stage 4B · Trust architecture

**Proposed, unapproved and disabled.** Read with the [compatibility assessment](README.md), [evidence checklist](EVIDENCE.md) and [verification matrix](VERIFICATION.md). This design inherits every restriction in the [draft protocol](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/SERIAL_PROTOCOL.md). No component may convert missing evidence into approval.

## Who can authorize what

| Component | Trusted responsibility | Authority it must never acquire |
|---|---|---|
| Operator and profile reviewer | Independently approve one immutable build, scope and short-lived installation grant | Auto-approval from inventory, screenshots, first connection or test fixtures |
| Controller | Revalidate vCenter, target, media, authority and opted-in SDK binding before every delivery | General serial I/O, profile expansion, arbitrary text, credentials in arguments or automatic fallback |
| vCenter and route owner | Provide authenticated inventory and enforce exclusive routing and continuity through the decision | Certify guest boot or field state from outside the installer |
| Independent verifier | Appraise fresh evidence against separately provisioned identities, measurements and policy | Issue its own installation grant or receive credential material |
| External authority | Serialize grant spending, live epochs, exclusive reservations, revocation and ticket use outside VM rollback control | Reveal the credential or declare local consumption from a network write |
| Measured installer service | Hold the private slot, enforce local state and make the final consumption decision jointly with the authority | Choose another account, replay input or attest itself without independent verification |

Treat the route and any gateway as unable to handle credential plaintext. Trust requires independent enrollment, certificate and policy rotation, expiry, revocation checks, controlled clocks and separation of duties. If privileged actors can silently clone identities, reroute the stream, inspect plaintext or restore the ledger, document how those actions are prevented or detected before use. Otherwise reject the environment.

## Decisions for maintainers

### D1 · Installer identity and boot evidence

The release owner must map the signed ISO and profile to an independently reviewed manifest of everything that can change the running consumer. Prove the relationship between this artifact, the actual verified boot chain, mutable configuration and loaded code. Independently check both the assigned media bytes and execution evidence. An attachment receipt establishes ownership only within its recorded scope.

Evaluate a vTPM-backed measured boot design with enrolled per-VM identity, a fresh verifier challenge, evidence of this guest boot and verified measurement history. Establish how enrollment binds the identity to the unique vCenter target. Prove that clone, rollback, suspend, reset, migration, reboot and image substitution invalidate prior evidence even when VM identifiers persist. This is a candidate architecture only. Broadcom documents [endorsement certificate fields](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualTPM.html) and defines [bootTime](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.RuntimeInfo.html) by power-on. Neither supplies a complete guest attestation. Use [RFC 9334](https://www.rfc-editor.org/rfc/rfc9334.html) to distinguish evidence, appraisal policy and verifier results.

### D2 · Route and channel identity

The platform owner must identify both endpoints, each TLS termination point, UART, exact backing, physical or logical forwarding path and exclusive route epoch. Verify immediate encrypted transport and peer identity on every leg, plus end-to-end mutual TLS 1.3 to the measured service. Reject uncertain routing, multiplexing, plaintext, opportunistic negotiation, early data, resumption and reconnect. Demonstrate byte-preserving framing and clean bilateral shutdown. A gateway must never become the sole authenticated recipient.

[Broadcom serial URI documentation](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualSerialPort.URIBackingInfo.html) describes immediate TLS for secure Telnet. It does not establish interoperability of an actual UART path with this protocol. Require explicit qualification of negotiation, control-byte handling, buffering, trust configuration and exclusive attachment on the proposed versions.

During the assessment the local CPython 3.13.14 runtime reported only `tls-unique` through `ssl.CHANNEL_BINDING_TYPES` and no `SSLSocket.export_keying_material`. The [loopback test](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/tests/serial_loopback.py) uses its binding bytes for test correlation only. [RFC 9266](https://www.rfc-editor.org/rfc/rfc9266.html) defines `tls-exporter` for TLS 1.3. Select a maintained implementation exposing the standard binding on both peers. Require interoperability and negative tests for swapped sessions and unrelated route leases. Never accept a synthetic identifier, peer name or connection ID as a substitute.

### D3 · Approval, freshness and evidence flow

1. Before issuing a grant, require an independently authorized, authenticated source for the current guest boot and a reserved exclusive route epoch. Document who can issue these pins without opening the serial path, their lifetime and how a conflicting reservation is prevented. Reject any missing capability. Never learn approved identities from OPEN.
2. Bind explicit approval to all [E01–E09 pins](EVIDENCE.md), with one controller, installation and expiring ordered sequence. Keep SDK references local. Validate grant identity and durably spend the grant before mutable checks or opening the route. Initial denial, restart and restore cannot make it eligible again.
3. Require one fresh verifier decision binding the authenticated grant, controller challenge, approved boot, measured service, outer TLS peer and connection, UART and route lease and epoch, and inner TLS exporter to the same session. Check both endpoints independently. Evidence from different connections cannot be combined. Bind every proof to its direction, ordered transcript, session, nonce, expiry and authority epoch. Reject stale, withdrawn or unavailable trust at any point.
4. Before each PREPARE and immediately before each COMMIT, repeat the controller checks in the protocol. Independently prove READY for the account, operation, empty focused slot, sole owner, no echo or logging, generation, new ticket and deadline on this boot and route. Observe and enforce continuity through consumption.
5. Record pending before the first possible COMMIT byte. Validate the ACK session, index, ticket and consumed status, the burned ticket, expected new generation and all active checks before clearing pending. Preserve accepted progress on shutdown failure. Never send a second step following ambiguity.

### D4 · Distributed decision and revocation

The authority owner must supply a failure model and a reviewable mechanism that orders revocation and consumption as a single decision. For each predicate, identify the enforcing component, what blocks change, how loss of authority is detected and when the protection ends. Include media bytes and ownership, host and VM state, guest boot, route, credential continuity, current authorization and the private slot. A final poll or short lease alone leaves a gap.

- The installer holds the local slot throughout the decision. The external authority must prevent a conflicting change from taking effect between validation and use. The ticket is burned and the operation consumes once inside that boundary.
- If revocation wins, invalidate outstanding tickets and forbid consumption. If consumption wins, prohibit remaining steps after revocation. If order is uncertain, never infer success. A lost or invalid ACK leaves the pending step unknown.
- Loss of verifier, ledger, trusted time or required control terminates the grant. Prevent re-entry following process restart, ledger rollback or VM restore. If a partition cannot be distinguished safely, refuse the profile.

**Feasibility blocker:** no demonstrated mechanism currently enforces this across the independent systems. The Stage 3 shared lock and counter cannot supply that evidence. Require an explicit no-go decision if any dependency cannot participate safely.

### D5 · Secret path and timing

Keep the proposed 4C–4E test profile isolated from credential handling. It must use a distinct, inert recipient and synthetic SDK decisions for every E09 check. Exclude real SDK calls, account mutations, production keys and any route to a production recipient. Reject test identities and markers on the credential path. No runtime switch may turn a test pass into authorization for real delivery.

Only explicitly opted-in, unexpired VM-bound concealed 1Password SDK references are eligible. Require source identity, revision and value continuity through use, exact supported encoding and bounds, and independent handling review. The [guest resolver](../../plugins/vmware-vsphere/server/guest_environment.py) has other providers. The [SDK worker](../../plugins/vmware-vsphere/server/guest_sdk.py) checks concealment but its result alone does not establish the required revision contract. No CLI, native default, cached substitute or injected environment value is eligible.

Require separate review of a private, bounded, padded, authenticated payload and erasure lifecycle. Keep plaintext, derived verifiers and reversible representations out of metadata, arguments, ordinary files, traces, diagnostics, screenshots, dumps and results. Never put the credential in the public JSON marker field. Reject a design that cannot demonstrate containment on failures.

The existing SDK worker allows 15 seconds. The [media transfer](../../plugins/vmware-vsphere/server/installer_media.py) allows a 30-second socket timeout and 900-second budget. These are limits, not measured durations. Demonstrate fresh revalidation within the unchanged limits of 60 seconds total, five seconds per record and five seconds from READY through ACK, including skew and worst-case cancellation. The earliest expiry wins. Reject runs at the boundary. No timeout extension, cached checks or omitted media reads.

### D6 · Authorization boundary

Name the lab approver, independent reviewer, recovery operator and revocation owner. Require a separate written decision for each transition in the [verification matrix](VERIFICATION.md). Before leaving the scope of #50, require an explicit new mandate covering the proposed work, including revocation, containment and cleanup authority. A design decision cannot authorize infrastructure, credentials, release, merge or activation.
