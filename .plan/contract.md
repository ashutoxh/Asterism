# Evidence and architecture contract

**Status** · Phase 0 design and developer test contracts. The current public-web workspace captures accessible HTML and plain text, checks candidate claims against their excerpts and requires a publication decision for each graph connection. The specifications below also describe proposed capabilities. [Product plan](README.md) · [Verification history](acceptance.md)

## Records and ownership

Use versioned request schemas and stable record IDs. Every project-owned reference resolves within the authorized project. Store facts as typed claims and preserve the specific revision referenced by each published surface.

| Record group | Required information |
| --- | --- |
| Project, scope, run | Project owner/access policy, approved scope revision, subject/lenses, exclusions, relevant dates, geographies and languages, source and privacy policy, permitted providers/tools, cost/work limits. A run pins its input scope and records state, timestamps and a stop reason. |
| Question, task, attempt | Approved question ID, purpose, priority, dependencies and coverage. Task adds project/run/scope IDs, allowed endpoints and relations, capability grant and reservation. Attempt adds lease, operation IDs, status, result references and usage. |
| Entity, alias, identity decision | Typed internal entity, provisional or canonical identity, evidence-backed display attributes, scoped aliases with scripts/languages and external ID namespaces. Identity decisions record candidate pairs, supporting evidence, affected IDs and reversals. |
| Claim revision | Subject ID, predicate, typed object ID or literal, version or domain context, qualifiers, event/validity time, attribution, kind, event state and review state. Preserve previous revisions and material time, identity and financial qualifiers when deduplicating. |
| Source, snapshot, evidence item | Locator, publisher/source type and access/rights policy. Snapshot records retrieval time, source publication time if known, content references/hashes and extraction version. Evidence item records exact original passage or field, authorized context, language and anchor. |
| Evidence link, origin, decision | Link gives evidence role and supported qualifier scope. Origin records the underlying source and basis or uncertainty. Decision records check type, verdict, reason, reviewed inputs, reviewer and policy/tool versions. |
| Financial record, derivation | Arrangement or observation records parties, purpose, instrument or metric, scope, event state, dates, original amount, unit, currency, decimal value or bounds, precision, estimate and rounding metadata. Derivation records input claim revisions, rule/version, rate source if applicable, units, formula and assumptions. |
| Publication, displayed span, view state | Project/view revision, audience policy, active time range and eligible claim references. A factual summary clause or search snippet carries supporting IDs. View state records positions, selection, filters and as-of time. |
| Ledger, audit/outbox, bundle manifest | Budget reservations and settlements with uncertain exposure and pricing assumptions. Ordered events with actor and revision references. Manifest carries schema version, permitted artifacts, checksums, omissions and access limits. |

The original media example used these proposed relation rules.

| Predicate | Endpoints | Required qualifiers and expansion |
| --- | --- | --- |
| `character_relationship` | Character → Character | Specific story version and relationship kind. Expansion stays within that version unless a comparison question is approved. |
| `portrayed` | Person → Character | Credited work/version, with role detail where supported. Follow approved credits and professional links. |
| `produced` | Organization or Person → Work | Work/installment and role context. Production may lead to approved ownership or financing questions. |
| `owns_interest_in` | Person or Organization → Organization | Validity/as-of context and percentage only if supported. Ownership traversal preserves time and attribution. |
| `party_to_financing` | Person or Organization → Arrangement | Party role and event state. The arrangement identifies its work or financing purpose and eligible amount terms. A receipt requires evidence of a completed transfer. |

The registry defines allowed endpoint types, required qualifiers, temporal meaning, evidence requirements, sensitivity and expansion rules. Each new lens brings its own rules and labeled examples. Identity matching uses stable external IDs and version context where available. Keep unresolved same-name entities separate and audit every merge or split.

## Review and publication

```text
Candidate → authorized scope and schema → evidence fidelity → semantic support
          → identity, dates, financial normalization and origin checks
          → comparable-conflict and risk review → decision

Decision → Held for review → re-evaluate after missing input or human decision
         → Rejected → record reason and evidence in authorized history
         → Accepted → evaluate publication eligibility for view and audience

Published → refresh, correction, scope/access change or invalidated dependency
          → new view revision with current eligibility and authorized history
```

- **Candidate submission.** The application verifies the worker, scope revision, allowed relation, question and reference integrity. Candidate IDs, attempt IDs and idempotency keys support replay. Recheck obsolete-scope results against the current scope before admitting them to its view.
- **Fidelity and support.** Match anchors against a preserved version using documented reversible normalization. Validate structured fields against the original record. Check the complete claim for actor, action, negation, context, dates, amounts, units, attribution and transaction state. A fabricated excerpt fails fidelity. An unsupported strengthened statement fails semantic support. Missing required evidence, unavailable validation or unresolved identity goes to a reason-coded hold when review can resolve it.
- **Origin, conflict and review.** Assess independence at evidence/claim level. Group reports sharing a documented origin and keep unclear origins explicit. Compare claims on matching entity, metric, scope, period, geography, currency basis and event state before flagging conflict. Hold consequential or ambiguous cases for the configured review. An accepted attributed claim may still carry a dispute. Review state, evidence verdict, attribution, event state, claim kind and freshness are independent fields.
- **Publish.** The application uses one eligibility boundary for normal findings and every published surface. It requires an accepted revision or eligible labeled derivation, applicable scope and view eligibility, mandatory decisions and an intact trace the current audience can inspect. Decisions apply to the specific claim revision and evidence reviewed. An acceptance flag, worker-supplied verdict, manual approval or generated text alone grants no publication eligibility. An unsupported manual edit can remain a labeled private note or review item. Commit the decision, view update and outbox event together. Board labels, counts, search excerpts, generated summaries and published exports consume the same boundary. A private audit bundle may include separately authorized and labeled review records.
- **Revise.** Corrections, retractions and authorized evidence removal create new decisions and view revisions. Reassess affected claims and derivations, update current and historical applicability, and preserve authorized audit metadata. Derivations cite each input revision and inherit its eligibility constraints. Multi-hop paths display the original claims in order.

## Provenance and source policy

**Displayed assertion → publication record or report clause → claim revision or derivation → evidence item or input revisions → captured source version → original locator and extraction/review history.**

Store original-language excerpts and surrounding context with stable offsets or selectors. Translations carry their own label and point to the original. For a table keep headers, row/column labels, units and footnotes. Structured data retains a record and field path. Future document evidence records page/region and identifies OCR text. Keep source publication, described event, retrieval and acceptance dates distinct. For financial comparisons use decimal arithmetic, explicit units/rounding and evidenced rate sources. “Amount undisclosed in reviewed sources” describes a scoped result. Unknown is represented as missing or undisclosed data.

Investigations use public announcements, official records and accessible reporting within the approved web scope. Search results provide leads. The application retrieves the source independently, stores the captured text and records capture failures. Personal files, uploads and directory indexing are outside the research source policy. Restoring a private backup reconstructs saved project records and web evidence.

The proposed retention and sharing policy calls for enough permitted context to check each claim, explicit retention windows and portrait terms, and a record of omissions in shared exports. Source suitability depends on the claim and its attribution.

## Historical queries

Support two independent dimensions. Store the relevant date or interval with its known precision on the claim, and store when each source version, review and publication became part of the project. Source publication and retrieval timestamps remain separate.

| Query | Meaning |
| --- | --- |
| **Relationship date** | Given a project revision, which findings applied on the selected date? A later-captured source may establish an earlier relationship. Use the recorded validity interval or event date. Unknown applicability remains explicit and cannot establish an active relationship at a selected date. |
| **Investigation revision** | What was published in this saved revision, or in the last saved revision at or before a selected time? Later evidence, decisions and publications do not appear in that snapshot. An optional relationship-date filter can narrow the revision further. |

Both modes recheck current project and evidence permissions at read time. If the evidence is no longer accessible, suppress the affected finding from the strict view and re-evaluate its dependents. Older versions and audit records remain subject to the same access checks.

## Provenance decisions in developer fixtures

Phase 4 stores merges and their reversals, origin assignments and source corrections as append-only records with a reason and recorded time. Canonical identity is a projection over active merges. Source statements and evidence retain their original identities and text. Entity matching and origin attribution are controlled by the local operator. Equal amounts use exact decimal values, with the original expression available in the finding. Distinct recorded origins supporting the same comparable value contribute to its count. Unassigned origins contribute zero.

Corrections remove published claims dependent on the corrected snapshot from the current projection and recompute comparisons over the surviving eligible findings. An optional replacement is another captured snapshot. Each replacement claim retains its own evidence and review. An investigation view before the correction replays the earlier identity, origin and source state, while current access can still remove evidence from that view. Private bundle version 2 restores the decision history before checking current eligibility. [Acceptance results](acceptance.md#phase-4-offline-provenance-verification)

## First persistence slice

Define exact versioned fields, enums, required references and transitions for projects and approved scope revisions, questions and fixture runs, entities and claim revisions, source snapshots and evidence links, review decisions, publication records, audit events and the private manifest. Distinguish entity objects from typed literals. Preserve the original financial expression and serialize normalized values as decimals. Enforce project-scoped references in storage where feasible and in the application eligibility boundary. Preserve a referenced snapshot as an immutable version with a verified artifact checksum and stable excerpt anchor. A changed source gets a new version. Use prerecorded F01/F02 review decisions through the trusted application path, with a hold when required validation is unavailable. [First-slice acceptance gate](acceptance.md#first-persistence-slice-gate)

## Interfaces

| Interface | Proposed contract |
| --- | --- |
| Projects, scope and runs | Create/open projects, draft/approve a scope revision, manage approved questions, start/pause/resume/cancel a run. Return versioned records, explicit status and reason codes. Use expected revisions for concurrent edits and idempotency keys for retriable mutations. |
| Board, search and evidence | Authorized project/view revision, pagination/cursor, selected as-of date, typed nodes/edges and claim references. Claim detail returns exact permitted evidence, qualifiers, origin, conflict and review metadata. Stream sequence numbers support reconnect and replay. |
| Review and export | Authorized review accepts, rejects or holds with a reason. Private versioned JSON import/export preserves canonical semantic content and verifies artifact checksums. Review and export use the same audience boundaries as other views. |
| Worker task and result | Server issues project/run/scope/question IDs, allowed relation types, subject and approved evidence references, source/language limits, tools, reservation and schema version. Worker returns candidates, capture IDs, proposed identities/origins, noticed conflicts, gaps, follow-ups, completion state, usage and provider operation references. |
| Worker tools and model roles | Worker can search, request authorized capture, retrieve permitted evidence and submit results. Model adapter handles individual planning, extraction, review and grounded-writing calls. Agent-worker adapter handles a bounded task through the same submission contract. Record versions, permitted data classes, output capabilities and accounting. |

## Threat and privacy boundaries

| Trust boundary | Proposed control |
| --- | --- |
| Retrieved content, imported bundles and worker output | Treat as untrusted data. Application capability grants and approved scope govern actions. Validate schemas and references, render sanitized excerpts and bound parsing and artifact sizes. |
| Public capture | Use a narrowly scoped fetch service. Enforce permitted protocols and connection destinations, including redirect and retry checks. Deny private/local destinations and enforce resource limits. |
| Project and audience | Apply authorization to graph traversal, counts, search, evidence, streams, reviews and exports. Bind the private prototype to loopback with appropriate session protections. |
| Worker and provider | Grant discovery access to the approved public-web search. Supply model roles with the question and captured web evidence appropriate to their task. Personal folders and files are outside the source boundary. Keep credentials out of research inputs, logs and exports. |
| History and deletion | Record decision reasons, scope and policy versions, operation IDs and structured outcomes. Keep private research telemetry disabled by default. Honor authorized deletion and revalidate claims after evidence becomes unavailable. |

## Budget, recovery and stopping

The public-web workspace enforces an optional provider-call limit and records tasks with capture or extraction gaps. The design targets below include price-based reservations and coverage for individual questions.

- Atomically enforce `settled spend + outstanding reservations + maximum reserved cost for proposed work ≤ approved cap`. Include verification, retries and billable tools. Keep timed-out exposure reserved until reconciled or otherwise accounted for. Apply rate, task and concurrency limits. Strict cap mode admits bounded providers. Display known, reserved and uncertain cost separately.
- Persist tasks, attempts, leases, operations, accepted changes and publication events. Use stable operation IDs, appropriate semantic uniqueness and optimistic revision checks. A retry can repeat work while committing one logical result. An acknowledgment follows durable storage. Stream from an ordered outbox, resume by sequence and return an authorized snapshot when replay is unavailable. Backups restore both project records and evidence artifacts.
- Cancel new dispatches and reconcile in-flight work and billing. Coverage reports distinguish answered, partially answered, unresolved, conflicted, inaccessible and deferred questions. End with a specific reason such as user cancellation, exhausted budget, inaccessible sources or no further useful scoped tasks. Reopening preserves those outcomes.

### Developer fixture history

Phase 5 uses a fixed test batch with one to three process workers and one local budget unit per attempt. PostgreSQL reserves a unit when it issues a lease under the batch lock. All attempts count toward the cap. A lease that expires settles its unit and can yield one new attempt, up to three per task. The coordinator checks the approved scope, pinned source and current lease before publication, then fences settlement in the same transaction as the claim, evidence and audit changes. A late attempt rolls back the entire merge. A copied private bundle preserves the batch, task inputs and ledger. [Fixture worker commands](../devtools/README.md#workers-and-recovery)

Phase 6 binds an expansion to one published anchor and its approved scope. The local fixture catalog proposes one question at a time. The operator records approval for that exact question before its batch is created. Only candidates matching the fixture branch's subject, work and relation can enter it. Each new batch can use the remaining plan budget after all prior attempts. The worker rechecks scope and the anchor before reservation and settlement. Findings are compared by canonical endpoints, predicate, event state, event date and normalized money qualifiers. A new source for an already supported fact retains its evidence with zero new facts counted. Terminal limits and unavailable inputs produce persisted stop codes, with timestamps and reasons. [Offline expansion commands](../devtools/README.md#workers-and-recovery)

Phase 7 reuses lease fencing for crash recovery and cancellation. A batch cancellation settles unfinished attempts and blocks new dispatch in the same transaction. Completed claim revisions remain governed by the usual publication checks. A PostgreSQL project lock serializes the cursor sequence with the source mutation, so interrupted or rolled-back publications cannot leave an event behind. The loopback SSE endpoint replays notifications after the client cursor. On a reset, the client fetches the current authorized snapshot. The version 5 bundle restores cursors and cancellation records alongside the existing fixture artifacts and lease ledger. [Recovery and event commands](../devtools/README.md#workers-and-recovery)

Phase 8 uses one version 1 submission contract across the local-model, Claude and Codex mock transports. The coordinator pins the task, scope, source snapshot and checksum, and exact typed candidate nominated for that task. The adapter receives those fields and the nominated quotation. The coordinator retains the complete source and review authority. It decodes one final reply, validates the submission against the approved request, and applies the same evidence and publication checks as the native worker. Provider failures and unbound replies settle as failed attempts. An eligible submission can still be rejected or held by the evidence review. [Offline adapter commands](../devtools/README.md#workers-and-recovery)
