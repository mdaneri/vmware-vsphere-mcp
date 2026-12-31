# Stage 4 · Verification matrix

**Plan only. No real case was run.** Apply the [evidence checklist](EVIDENCE.md) to the exact build from the [compatibility assessment](README.md). The [trust architecture](TRUST.md) defines the decision owners. Real verification is blocked under [#50](https://github.com/mdaneri/vmware-vsphere-mcp/issues/50). A missing control is a failure to qualify, never a waiver.

## Phase boundaries

| Phase | Permitted work for this assessment | Exit criterion |
|---|---|---|
| 4A | Read-only capability comparison | Named candidate and reviewed source-to-operation mapping. Currently blocked. |
| 4B | Trust design and evidence planning | Independent acceptance of every enforcement mechanism. Currently blocked. |
| 4C | Future, separately scoped synthetic installer work | Offline source-level evidence for the exact consumer and fault model. |
| 4D | Future, separately authorized isolated platform verification | No credentials. Use a distinct test-only operation with no account effect. Independently attest the test build and separate its identity from production. |
| 4E | Future, separately authorized inert negative and recovery qualification | Every fault stops as specified and independent observations establish the actual effect. |
| 4F | Future, separately authorized credential qualification | Requires prior acceptance, an independently reviewed private payload and dedicated disposable scope. No live credentials are authorized here. |

Before any real environment work, require a new mandate explicitly superseding the synthetic-only scope of #50 for the specified phase and target. Pre-authorize safe containment, revocation and recovery. In 4C–4E use a separately identified inert profile, isolated test identities and synthetic SDK decisions only. No real SDK lookup, production recipient, credential or account change is allowed. A counter cannot establish real account semantics. Requalify the exact final digest and measurements independently. Never transfer a pass from a test image to a production image.

**Before any 4F credential attempt**, require a separate E14 mandate, accepted prior E15 dispositions and fresh, independently reviewed E01–E13 preconditions for the exact final candidate. Repeat applicable qualification checks on that candidate without credentials first. If any prerequisite needs credential delivery to establish it, remain blocked. Enforce every gate through ACK acceptance and authenticated shutdown. Never treat test-profile evidence or the planned 4F result as proof of a precondition.

## Expected outcomes

These rules take precedence over every case below. Rejecting a candidate or failing a session never changes previously accepted progress.

| Failure boundary | Required controller state |
|---|---|
| Before any possible COMMIT write for this step | **Stopped** with no pending index. Require zero effects for this step. |
| From immediately before the first possible byte until a matching, authenticated ACK passes every check | **Unknown** with this step pending, even if an independent observer knows the effect count. Never infer acceptance or rejection from disconnect, logs, counters or prompts. |
| After a valid ACK, before the next possible write | **Stopped** on failure. Retain the accepted index and clear pending. A failed close prevents session success. |
| After the final valid ACK and clean authenticated bilateral close | Only the approved sequence is complete. No claim of installation success. |

For every step-dependent case, test both indices independently. Inject failures before send, during delivery, immediately before the consume decision and before ACK acceptance wherever meaningful. Each trial requires a fresh grant. Assert no replay, reconnect, implicit submission, provider change, fallback or subsequent step after failure. Use independent non-secret observations to verify effects. The controller must never use those observations to replace an ACK.

## Cases and required evidence

| Case | Earliest phase | Evidence | Condition | Required result |
|---|---|---|---|---|
| V01 | 4A | E01 E02 | Compare exact workflow, installer source, boot chain and signed artifact. Include unsupported variants and extra steps. | Reject unknown builds, missing confirmation, generic terminal input and workflows outside two approved steps. |
| V02 | 4B | E03 E04 E07 E08 E09 E10 E13 | Map every mutable predicate to an enforcing authority through consumption. Examine reorder, partition, recovery and rollback boundaries. | Reject any poll-only gap or unprotected dependency, even if the happy path is fast. |
| V03 | 4B | E05 E06 E11 E12 | Review independent boot and route pins before OPEN, verifier enrollment, route topology, TLS exporter, payload containment and deadlines. | Reject if identity, continuity, revocation, containment or timing cannot be established independently. |
| V04 | 4C | E01 E08 E12 | Model the empty private slot for the intended account and competing reader, writer, wrong owner, echo, logging, tracing or prefilled field. | Stop before input. If state changes after send, unknown with no consumption when invalidation wins. |
| V05 | 4C | E07 E10 E13 | Missing, revoked, expired or already spent grant, simultaneous reservations, restart after initial denial. | Stop. At most one owner. A denied or spent grant remains unusable across processes and restores. |
| V06 | 4C | E11 E12 | Valid fragmentation versus duplicate keys, invalid UTF-8, unknown fields, nesting, oversized lengths, bad ordering, extra and incomplete records. | Accept only exact bounded records. No resynchronization. Stop or unknown according to write phase. |
| V07 | 4D | E03 E04 E05 E06 E07 E08 E09 E10 E11 E12 | Verify the approved two-step inert sequence on an isolated target, including synthetic SDK gates. | One exclusive route, two distinct tickets, one test effect per operation, two timely ACKs and bilateral authenticated close. No account change. |
| V08 | 4E | E03 E04 | Wrong vCenter trust or UUID, ambiguous VM, host migration, power or configuration drift, Tools start, wrong drive, lost receipt or replaced ISO bytes. | Terminate at the applicable failure boundary. No use after invalidation. |
| V09 | 4E | E02 E05 E10 | Reboot within the same power epoch, clone, suspend, reset, restored snapshot or substituted component. | Prior proof, route and grant cannot authorize use. Require a fresh independently verified boot and approval. |
| V10 | 4E | E05 E06 E07 | Untrusted peer in either direction, revoked or stale root, gateway-only authentication, downgrade, resumption, early data, prior challenge, proof or ticket, swapped grant, outer route epoch, inner exporter or session. | Reject before use. An invalid COMMIT cannot consume the slot. |
| V11 | 4E | E06 E08 E10 | Competing controller, second UART consumer, focus lost then restored, changed generation or stale ticket. | Only the reserved owner may proceed. Invalidate on interference. Never consume twice. |
| V12 | 4E | E07 E10 E13 | Race revocation against consumption in both orders. Lose verifier or authority contact. | Revocation first advances the epoch, invalidates tickets and gives zero effects. Consumption first requires exactly one independently verified effect. Uncertain ordering or lost contact terminates use. No further step. |
| V13 | 4E | E10 E13 | Crash before spend, after spend, before use, after use or during ACK. Restore conflicting ledger state. | No resurrection or inferred success. Refuse uncertain ledger state. Preserve prior ACK and reconcile independently. |
| V14 | 4E | E11 E12 | Start 60 seconds at grant reservation, five seconds per record before first read and five seconds at READY issuance through ACK validation. Check every fragment including the final byte, skew and cancellation. Test 1–4096 body bytes, ten records and 41,000 framed bytes across both directions combined. | Apply any stricter profile limits and earliest grant, binding, proof or route expiry. Equality expires time. Exact size limits require otherwise valid input. No extension on progress. |
| V15 | 4E | E08 E10 E11 E13 | Correct account but wrong READY step, short write, reset, lost or delayed ACK, wrong session, index, ticket, status or post-burn generation, duplicate final COMMIT or ACK, truncated shutdown. | Reject wrong READY before writing. Invalid ACK cannot clear pending. Preserve accepted progress. No session success on invalid closure. |
| V16 | 4E | E08 E12 E13 | Inspect synthetic failure paths, installed and recovery boot behavior, termination and revocation evidence. | No surviving service access or retained input. Reconciliation requires fresh approval and separate human-only graphical review if chosen. |
| V17 | 4C synthetic negatives only, 4F real checks | E07 E09 E11 E12 | Independently verify SDK-only binding, concealment, source, revision, expiry, rotation, value continuity, encoding and redaction. Use synthetic substitutes for the 4C negative cases. | Terminate on any mismatch using the failure boundary above. No alternative provider, normalization or reusable secret representation. |
| V18 | 4F | E01 E02 E03 E04 E05 E06 E07 E08 E09 E10 E11 E12 E13 | Separately authorized exact-build account and confirmation semantics with the reviewed private recipient. | Each approved operation occurs once with verified containment, timely ACK and cleanup. No extra submission. |
| V19 | Each gate | E14 E15 | Before entry verify E14 and prior phase acceptance. At exit assess evidence, independent results, drift and findings to produce the current E15 disposition. | Reject missing approval, unreviewed change or incomplete coverage. No automatic release or activation. |

## Result record and stop procedure

For each case retain only the restricted evidence references, candidate revision, test ID, phase, injection boundary, expected and observed outcome, accepted and pending indices, elapsed bounds, independent effect count where permitted, cleanup disposition and reviewer decision. Omit raw transcripts, secret-bearing artifacts and reusable identifiers.

On any discrepancy stop the sequence. Invalidate outstanding reservations, revoke grant and route, withdraw the binding and rotate potentially exposed material under separately authorized recovery. Independently reconcile VM identity, boot, media, account state and ledger. Never rerun a pending operation. Follow the [installer recovery guidance](https://github.com/mdaneri/vmware-vsphere-mcp/blob/30b579302f5d9fa05666afde49281947b3f737f6/INSTALLER.md#unattended-serial-installation).
