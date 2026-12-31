# Installer nomination and maintainer decisions for #50

**Stage 4C entry status — BLOCKED.** This blank form records decisions. It cannot issue a grant, approve a build or enable a transport. No installer is nominated here.

Copy this form into a restricted review system for **one exact build, profile and workflow**. Keep completed copies out of Git, issues, PRs and chat. Use opaque, non-authorizing references to controlled records. Never include credentials, SDK aliases or SDK source identifiers, reversible input, secret-derived fingerprints, raw proofs, tickets, live receipts, keys, screenshots, logs or transcripts. Use only public artifact hashes. Record times in UTC.

Follow the [assessment](README.md), [trust architecture](TRUST.md), [evidence checklist](EVIDENCE.md) and [verification matrix](VERIFICATION.md). A blank, placeholder, conflict, missing proof, expired approval or unresolved finding in an applicable prerequisite blocks entry. Real runtime verdicts, 4C results and the 4C exit review are not entry prerequisites. Never infer approval from CI, document review or a prior candidate.

## 1. Candidate and owners

| Required field | Entry |
|---|---|
| Record ID, revision, author and date | — |
| Candidate ID, installer product, release, exact build and architecture | — |
| Profile revision and digest, protocol and matrix commit IDs | — |
| Source repository, immutable commit and integration branch or worktree scope | — |
| Installer maintainer, release owner and modification, build, signing and redistribution authority reference | — |
| Reproducible build recipe, toolchain, dependency lock and provenance references | — |
| ISO filename, exact byte size, SHA-256 and signed manifest reference | — |
| Signing trust, rotation and withdrawal policy reference | — |
| Firmware, boot policy, loader, kernel, service, configuration, modules and late-loaded input measurement map | — |
| Account workflow owner, state diagram and implementation source references | — |
| Platform owner, intended vCenter and ESXi versions, virtual hardware and rollback boundaries | — |
| UART and backing design, existing consumers, exclusions and route diagram | — |
| Independent authenticated source of the guest boot pin before grant issuance | — |
| Independent source of exclusive route reservation and epoch before grant issuance, without opening serial | — |
| Security owner, phase approvers, independent reviewers and conflicts check | — |

### Account workflow

Use non-secret role labels and a controlled mapping reference for the exact account. Identify the actual functions for input, validation, use and cleanup. For a proposed integration, identify the source location and mark missing capabilities explicitly. Do not treat a proposed change as observed behavior.

| Index | Role and mapping reference | Approved operation and source location | Preconditions, byte limits and encoding | Exact effect, durable completion and ACK condition | Failure and cleanup |
|---|---|---|---|---|---|
| 0 | — | — | — | — | — |
| 1 | — | — | — | — | — |

Record explicit creation and confirmation semantics. Reject omitted confirmation, implicit submission, normalization, truncation, hidden transitions or a workflow exceeding two steps. Never split the workflow across grants to bypass a limit.

| Lifecycle and ownership question | Source or design reference and owner |
|---|---|
| How does the measured service start only during the approved pre-Tools phase and exclude other readers, writers and capture paths? | — |
| How does the private field remain empty, focused, non-echoing, unlogged and exclusively owned until consumption? | — |
| How are generation changes, cancellation, restart, teardown, installed boots and recovery boots handled? | — |

## 2. Maintainer decisions

For every row record the selected mechanism, rationale, limitations and rejected alternatives. Name the decision owner, independent reviewer and revocation owner. Link the signed decision with review time and expiry. Allowed verdicts are **missing**, **rejected**, **expired** and **accepted**. No self-approval.

| Decision and required demonstration | Choice and rationale | Owner / reviewer / revoker | Decision reference | Verdict |
|---|---|---|---|---|
| D1 · Map signed media to the running service and current guest boot. Explain independent enrollment, appraisal and rejection of clone, rollback, resume and reboot. | — | — | — | missing |
| D2 · Identify the exclusive UART, every termination point, immediate verified encryption on every leg and end-to-end mutual TLS 1.3 exporter support. Exclude alternate routes, downgrade, resumption and reconnect. | — | — | — | missing |
| D3 · Explain pre-grant pins and fresh challenges. Jointly bind the authenticated expiring single-use grant, controller, target, boot, measurements, outer TLS peer and connection, UART, route lease and epoch, inner exporter, session, transcript, step and slot through ACK. | — | — | — | missing |
| D4 · Specify durable external grant spending, ticket invalidation, revocation order, local consumption and safe behavior across lost contact, crash, partition or restore. | — | — | — | missing |
| D5 · Identify the inert test recipient and synthetic SDK model, isolation from production, future containment design and worst-case timing evidence. No real lookup. | — | — | — | missing |
| D6 · Identify scope authority, implementation owner, independent review, stop conditions, isolation, recovery and revocation responsibilities for each phase. | — | — | — | missing |

For D4 attach one row per mutable condition using the format below. Cover inventory, host and power, configuration, Tools, boot, media bytes and attachment ownership, route, authority, credential continuity and slot state. Reject any condition protected only by a poll or a cached lease.

| Condition | Enforcing owner | How change is prevented through consumption | Detection of authority loss | Release point and failure outcome | Evidence reference |
|---|---|---|---|---|---|
| — | — | — | — | — | — |

## 3. Candidate evidence register

Use the full [E01–E13 requirements](EVIDENCE.md#required-evidence). Each referenced record must match section 1 and contain the artifact reference and non-secret digest, owner, independent reviewer, method, observation time, valid-through time, limitations and disposition. Record design and runtime separately. Leave real runtime evidence missing during this review. Record synthetic outcomes only in the test record.

| ID | Required evidence | Controlled record | Design verdict | Real runtime verdict |
|---|---|---|---|---|
| E01 | Source, change authority and workflow | — | missing | missing |
| E02 | Signed build, ISO and measurements | — | missing | missing |
| E03 | Trusted vCenter, unique VM, host, power, configuration, boot and absent Tools | — | missing | missing |
| E04 | Fresh media bytes, drive and receipt ownership | — | missing | missing |
| E05 | Independent boot and verifier evidence | — | missing | missing |
| E06 | Exclusive route and channel identity | — | missing | missing |
| E07 | Scoped, expiring approval and revocation | — | missing | missing |
| E08 | Slot ownership, generation, ticket and teardown | — | missing | missing |
| E09 | VM-bound concealed SDK-only policy, opt-in, source, revision, expiry, encoding and continuity | — | missing | missing |
| E10 | Durable ledger and indivisible decision | — | missing | missing |
| E11 | V14 design analysis of skew, timeout and cancellation within 60 seconds total, five seconds per record and READY through ACK, at most ten records and 41,000 framed bytes combined | — | missing | missing |
| E12 | Payload containment, bounded framing, redaction and authenticated close | — | missing | missing |
| E13 | Recovery, reconciliation and independent graphical review | — | missing | missing |

## 4. Phase entry and exit

Record **E14 before each phase**. Reference the signed mandate, approver, exact scope and permitted operations, isolation, data classification, stop criteria, responsible operator, revocation and cleanup authority, start time and expiry. Record **E15 at exit** with an independent signed disposition for the same candidate and matrix revision, evidence and case results, limitations, rejected configurations, remaining findings, date and validity. Verify V19 at each boundary.

| Phase | E14 reference and entry verdict | Required work and result references | E15 reference and exit verdict |
|---|---|---|---|
| 4A read-only intake | — / missing | V01, E01–E02, named platform and workflow owners and pre-grant E05–E06 sources — | — / missing |
| 4B design review | — / missing | V02 and V03, D1–D6, E03–E13 designs and feasible pre-grant pins — | — / missing |
| 4C offline implementation | — / missing | V04, V05, V06 and V17 synthetic negatives only. Plan reference —. Results pending until execution. | — / missing until exit |

### Proposed 4C mandate

| Required scope detail | Entry |
|---|---|
| Exact repository, revision, files, permitted changes and isolated build environment | — |
| Separate inert test profile ID, revision and digest, isolated test identities, recipient, allowed public operation and effect counter | — |
| How production keys, recipients, account changes and real SDK calls are excluded by construction | — |
| V04 slot and invalidation cases, V05 replay and restart cases, V06 framing cases, V17 synthetic SDK negatives | — |
| Independent verifier of test effects, permitted redacted outputs and retention policy | — |
| Stop, revocation, containment and cleanup procedure and named owners | — |

Stay offline with synthetic fixtures and loopback TLS only. No live credentials, infrastructure operations, production recipient, general terminal, graphical automation, fallback, retry, replay, reconnect, release, merge or activation. No switch may turn the test profile into a real one. Preserve all safety checks and the strictest applicable limits in V14, including 1–4096 bytes per record body and expiry at time equality.

On failure before any possible COMMIT write, report stopped. From immediately before the first possible COMMIT byte, keep the step unknown until a timely authenticated matching ACK passes every check. Preserve prior acknowledged progress and the pending index on failure. Reject invalid shutdown. Never infer success from the counter.

### Stage 4C entry check

- [ ] The exact candidate, workflow, inert profile and test plan are identified. Required decisions and evidence match their revisions and remain valid.
- [ ] Each prior E14 mandate covered the work when performed. The 4A and 4B independent E15 dispositions remain accepted and current. V01–V03 passed and all D1–D6 decisions and E01–E13 design requirements are accepted.
- [ ] The separate 4C E14 mandate is authorized, current and limited to the inert plan above. V19 entry review is complete. No open blocker remains.

| Entry record | Value |
|---|---|
| Decision, either BLOCKED or ELIGIBLE FOR 4C ONLY | BLOCKED |
| Blocking IDs, missing inputs, owner and next review date | — |
| Independent entry reviewer, signed decision reference, UTC time and expiry | — |

An entry decision can record eligibility only within an existing 4C mandate. A checkbox or signature on this form cannot replace that mandate. The 4C E15 disposition is produced after the tests. It cannot authorize 4D. Reopen the earliest affected gate on any change and repeat dependent reviews. No verdict transfers to a different build, profile, environment or real credential path.
