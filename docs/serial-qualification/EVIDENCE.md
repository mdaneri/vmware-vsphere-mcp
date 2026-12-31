# Stage 4 · Evidence checklist

**Status — all real evidence outstanding.** Use with the [assessment](README.md), [trust decisions](TRUST.md) and [verification matrix](VERIFICATION.md). Synthetic passes cannot satisfy a real evidence item. For 4A and 4B, review designs, source references and non-secret artifacts only. A design acceptance records feasibility for a later proposal. It never marks the corresponding runtime evidence as passed.

## Review record

Use the [nomination template](NOMINATION.md) to collect references to these records and check phase entry. Keep the original evidence with its authorized custodian.

For each item record the candidate ID, build and profile revision, evidence ID, owner, independent reviewer, controlled artifact reference and digest, method, observation time, valid-through time, decision and limitations. Use separate design and runtime verdicts. Allow **missing**, **rejected**, **expired** or **accepted**. Unknown, disputed, inaccessible, stale or incomplete evidence blocks progression. Reopen dependent items on any change. The reviewer must independently reproduce the mapping from artifact to claim.

Keep raw evidence restricted to its authorized custodian. Use opaque non-authorizing identifiers in shared records. Never copy credentials, reversible input, secret-derived fingerprints, proof material usable for replay, tickets, live receipts, token files, sensitive screenshots, console recordings or raw SDK output into the report. No field below requests a secret.

## Required evidence

| ID | Owner and decision | Required artifact and acceptance criterion |
|---|---|---|
| E01 | Installer maintainer · D1 | Immutable source, release, architecture, build recipe, approved change scope and independently reviewed account state diagram. Map each operation to source, including confirmation and cleanup. |
| E02 | Release owner · D1 | Signed provenance, signing root, exact ISO SHA-256 and size, immutable profile digest, boot policy and reference measurements. Account for all loaded components and mutable inputs. Reject an unexplained measurement. |
| E03 | Platform owner · D1/D3 | Approved normalized vCenter origin, trust policy, UUID and build. Establish complete inventory visibility, unique VM ID, instance and BIOS UUIDs, host, power, configuration version, power epoch, absent Tools and distinct current guest boot. Recheck each step. |
| E04 | Media custodian · D3/D4 | Approved datastore and backing, receipt ownership, recorded attached drive and connection state, approved boot path and fresh exact byte verification before each delivery. Demonstrate protection through consumption, including against replacement at the same path. |
| E05 | Verifier owner · D1/D3 | Independent enrollment, verifier trust and withdrawal policy, authenticated pre-grant boot identity source, freshness and measurement appraisal. Demonstrate joint binding of grant, challenge, build, VM, boot, route and session. Include clone, reboot, resume, rollback and substitute-image rejection. |
| E06 | Transport owner · D2/D3 | Reviewed route diagram, actual versions, UART, endpoint pins, peer certificates, revocation and TLS termination points. Prove pre-grant exclusive reservation without serial access. Bind the outer connection and lease epoch to the inner mutually authenticated TLS 1.3 exporter. Exclude concurrent readers, writers and alternate paths. |
| E07 | Approval owner · D3 | Independently reviewed grant schema and authority to issue and revoke. Cover installation ID, controller, full E01–E06 scope, approved service, each ordered step, exact account, protected local binding and revision, supported encoding, expiry and revocation epoch. Deny self-approval. |
| E08 | Installer owner · D3/D4 | Source and state evidence for sole input owner, empty focused private field, echo, tracing and logging disabled, locked generation and one-use ticket. Prove that even a restored focus invalidates the old ticket and the service cannot be resumed after installation. |
| E09 | SDK custodian · D5 | Approved SDK-only reference metadata and opt-in, per-VM identity, Environment and variable identity, exact account, concealment, expiry, revision and value-continuity checks. Review failure handling, encoding and memory lifecycle without disclosing any value. |
| E10 | Authority owner · D4 | Durable external grant ledger and failure model. Map every mutable predicate to its enforcing owner and demonstrate one decision ordering revocation, ticket use and consumption under the slot lock. Include simultaneous controllers, partition, crash and restore cases. |
| E11 | Controller owner · D3/D5 | Monotonic timing and clock-skew analysis for every dependency, fixed session and record budgets, worst-case and cancellation traces. Demonstrate fail-closed behavior at equality and on partial delivery. No assumption that average latency guarantees completion. |
| E12 | Security reviewer · D5 | Reviewed payload format, recipient boundaries, bounded decoding, authenticated shutdown, cleanup, negative disclosure tests and independent inspection of all output paths. No production receiver accepts a fixture marker. |
| E13 | Recovery owner · D4/D6 | Restricted recovery procedure for stopped, unknown and acknowledged outcomes. Show how to revoke grant, route, tickets and binding, reconcile ledger and installer state, rotate potentially exposed credentials and require fresh approval. No replay or automatic transport switch. |
| E14 | Phase approver · D6 | Before each phase, record the specific mandate, permitted operations, isolation, data classification, stop conditions, owner, revocation and cleanup authority and expiration. Record read-only scope for design. For a lab require explicit new scope and a disposable target. Even after inert trials, credential work requires separate written approval. |
| E15 | Independent reviewer · D6 | At phase exit, sign the disposition for the exact candidate, phase and matrix revision. Link all applicable results, unresolved findings and rejected configurations. Reopen review for changes in trust roots, dependencies, endpoint topology, software, media or policy. |

## Decision gates

- **Entry** requires E14 for the proposed phase and an accepted E15 from every preceding phase. Drafting a later design in parallel does not advance the candidate. The present work is document review only.
- **4A intake** requires E01–E02, named platform and workflow owners and an identified pre-grant source for E05–E06. Record missing capabilities as blockers. A product family or unsupported installer fork is insufficient.
- **4B design** requires independent review of D1–D6 and E03–E13 design artifacts, including a feasible way to obtain those pins without opening the route.
- **Later verification** requires fresh runtime evidence for each applicable row. In 4C–4E label E09 decisions synthetic and keep real SDK evidence outstanding. Never transfer a verdict across builds, profiles or environments. Requalify changed candidates from the earliest affected gate and repeat dependent tests.
- **Exit** requires an E15 disposition based on the current phase's evidence. A rejected or missing disposition blocks the next phase. Design acceptance never counts as runtime verification.
- **Release** remains outside this workstream. Even full qualification does not permit merge, installation, activation or bypass of graphical review.
