# Acceptance plan and synthetic fixtures

All examples below are synthetic. Verified local checks are recorded by phase. Live research quality, broader usability and latency targets remain proposed.

## First persistence slice gate

Run the following checks through the developer fixture harness against disposable PostgreSQL and private test artifact storage. Use F01 and F02 for the complete evidence chain and a second project for access checks. Record the commands, results and any untested requirements against the matrix below.

| Check | Required result |
| --- | --- |
| Publish and inspect | Create a project, approve its scope, capture the fixture and process both candidates. F01 appears in normal findings as an attributed, proposed upper bound with its original monetary text and exact excerpt. F02 is excluded from findings and remains labeled as rejected in authorized review history. |
| Enforce one eligibility boundary | Test normal findings, evidence retrieval and the published projection in the bundle. Missing evidence, forged anchors, malformed claims, invalid or cross-project references, results under an obsolete scope awaiting recheck and missing required decisions cannot make a claim eligible. Unavailable required review produces a hold. A worker-supplied acceptance flag, human approval or a generated assertion cannot override missing or invalid evidence. |
| Preserve snapshots and logical records | Attempts to change a referenced source snapshot cannot alter the excerpt behind the existing claim. A changed capture receives a new snapshot ID. Repeating the same submission creates no duplicate logical claim or publication. |
| Restart and restore | Restart against the same database and artifact store, then confirm both decisions and the exact excerpt. Export a private versioned bundle with artifact checksums and clearly labeled audit records. Import into a clean PostgreSQL database and compare canonical semantic content. Recover the same eligible finding and evidence, and verify that corrupted artifacts, broken references, incompatible versions and identifier collisions are detected and handled explicitly. |
| Enforce current access in history | Revoke evidence access, then request an earlier revision and its review history as the affected audience. Historical retrieval must honor current permissions. Verify that a later-captured source about an earlier event can inform an event-time query without appearing in a saved snapshot from before the capture. |

Prerecorded, explicitly labeled fixture decisions test state transitions, publication and persistence. Report semantic verifier accuracy separately using independently labeled cases and real verifier outputs when that verifier is evaluated. The holdout and accuracy targets below apply to that later evaluation.

### Foundation verification results

Verified 13 November 2026 on local PostgreSQL 16.10 and Python 3.11.4. `python -m unittest discover -s tests -v` with the two disposable PostgreSQL test DSNs passed all six tests. `ruff check --no-cache asterism tests` passed. A separate CLI run compared findings, evidence and review output before and after `pg_ctl restart` and after import into a clean database with a separate artifact directory. The original export and re-export from the clean restore matched byte for byte.

| Matrix requirement | Foundation evidence |
| --- | --- |
| A01–A02 | F01 and F02 exercise the CLI findings, exact evidence, private review and bundle. Missing or forged evidence, cross-project references, an unsupported receipt with a fabricated approval and unavailable review fail to publish. |
| A03 | A newly approved scope excludes the obsolete run from current findings. Research expansion and depth are untested. |
| A04–A05 | Source evidence is immutable and later capture stays out of an earlier investigation-time view. Identity merging, source-origin clustering, conflict comparison and refresh are pending. |
| A06 | Tested current and historical source revocation, cross-project access, and malformed private imports. Live capture, provider routing and shareable exports are pending. |
| A07–A08 | Repeated fixture loading, fresh CLI processes, a PostgreSQL restart and clean import preserved the fixture records. Tests rejected incompatible bundles, corruption, broken references and identifier collisions. Budgeting and worker recovery are pending. |
| A09–A10 | Board usability and live-research usefulness are pending. Recorded fixture decisions provide no measure of semantic verifier accuracy. |

## Phase 2 offline evidence verification

The local fixture replay calculates its decisions from the saved text and the typed candidate. Its two supported findings preserve the exact dated source line. Six cases are rejected for a fabricated quote, a wrong actor, work, date or amount, or an explicit denial of receipt. Three are held because the record establishes a target only, the terms are undisclosed, or the source gives conflicting values. All nine stay out of findings. Malformed source paths and candidate attempts to supply an approval are rejected before capture persists.

On local PostgreSQL 16.10, `python -m unittest discover -s tests -v` passed 12 tests, including six Phase 2 tests and six foundation regressions. Migration 002 was exercised on both a fresh database and a database containing Phase 1 records. The suite checks reprocessing, immutable source versions, private restore and a wrong-amount claim that remains ineligible even with an injected approval. Additional cases hold a missing quotation, a repeated excerpt, unknown context, and a source dated before its reported events. These checks cover the local portions of A01, A02, A05, A06 and A08. They measure the deterministic synthetic grammar only. Broader semantic evaluation and live capture remain pending. [Replay command](../devtools/README.md#evidence-and-board-checks)

## Phase 3 offline board verification

On PostgreSQL 16.10, all 16 tests passed, including four board HTTP tests and 12 regressions. The board tests cover approval before run, stable repeat and restart results, isolation from other runs and owners, evidence revocation, and recovery from a failed artifact write. Two accepted connections expose exact source excerpts. The six rejected and three held claims are absent from the board and its evidence routes.

Chromium checks at 1440 × 900 and 390 × 844 exercised search, the Map and Findings views, keyboard selection and focus return, source details, an empty search, and reopening the saved workspace. Observed browser requests stayed on loopback. Cross-browser, screen-reader and dense-graph usability trials remain pending. [Board setup](../devtools/README.md#evidence-and-board-checks)

## Phase 4 offline provenance verification

On PostgreSQL 16.10, all 20 tests passed, including three provenance tests, a board correction regression and 16 prior tests. Migration 003 ran against a Phase 3 database and a fresh restore database. Lint and formatting checks passed.

| Requirement | Fixture result |
| --- | --- |
| A04 · Identity and origin | Undo restored original identity grouping and changed the comparable conflicts. Cycles, mixed kinds and cross-project merges were rejected. Distinct origins supported equal amounts, while syndicated copies and unknown origins added no independent count. Revising an origin preserved earlier attribution. |
| A05 · Conflicts and corrections | Differing comparable amounts appeared together. Changes in work, event date and financing state kept unlike claims out of the comparison. Correcting one snapshot removed every dependent claim from current findings and recalculated conflicts and origin counts for surviving claims. Earlier views retained the exact excerpt and earlier comparison. |
| A06 · Current access | A source correction removed its dependent findings from the board and evidence route. Source revocation separately blocked historical evidence and restricted lineage notes. |
| A08 · Restore | Version 2 bundles preserved merges, reversals, origins, corrections and historical evidence. The current publication projection was recomputed on restore and the re-export matched byte for byte. Version 1 round-trip tests still passed. |

These checks cover operator-recorded provenance for the offline fixture format. Automated entity resolution, source attribution and provenance editing in the board remain future work. [Phase 4 commands](../devtools/README.md#evidence-and-board-checks)

## Phase 5 offline worker verification

The existing `process-local` command served as a reference for decisions and excerpts. The worker trial used a fresh approved project per run, the same 11-candidate fixture, local PostgreSQL 16.10 on Apple silicon, and three paired runs per condition. Worker order alternated across pairs. Elapsed time is the `work-local` interval including process startup and settlement. The time condition used a one-second dispatch window.

| Condition | One worker median | Three workers median | Result |
| --- | --- | --- | --- |
| Equal budget of 11 units | 0.147 s | 0.162 s | Both finished every task in 11 attempts. Peak leases were one and three. |
| Equal one-second dispatch window with a budget of 33 units | 0.145 s | 0.161 s | Both finished within the window in 11 attempts. Peak leases were one and three. |

All trials reproduced the two published findings, six rejections and three holds, including exact evidence and review reasons. One worker was slightly faster on this fixture. The comparison measures this local workload only.

All 28 PostgreSQL integration tests passed, including eight worker tests and the 20 earlier regressions. Concurrent dispatch respected the configured worker cap and the final available budget. Interrupted attempts remained charged, then retried with new lease IDs. A stale lease failed before publication and an expiry injected during settlement rolled back the claim, review and publication together. Retry and replay produced one set of findings and decisions. Private bundle version 3 restored the queue and ledger, and rejected a checksummed archive that assigned a task to an unrelated same-run claim. These checks exercise A07 and A08 for the local queue. [Phase 5 commands](../devtools/README.md#workers-and-recovery)

## Phase 6 offline expansion verification

The bundled follow-up chain starts at an eligible Orbit Studio / Lantern Film anchor. Each step requires a separate approval, and only its scoped subject, work and relation enter the queue. The first source also contains an unrelated sequel receipt and a target outside the first question. Neither becomes a task or finding. The three approved steps yield one new receipt, one new target and zero new facts from a second bulletin about the same receipt. The run records `diminishing_returns` after three attempts.

| Requirement | Fixture check |
| --- | --- |
| A03 · Approval and scope | Running before approval leaves work and budget untouched. A superseded scope records `scope_changed`, and a revoked anchor records `anchor_unavailable`. Other owners, projects and ineligible anchors stay out of the expansion. |
| A03 · Depth | With depth one and five units, the first step uses one unit and saves `depth_limit` before proposing a second step. |
| A07 · Cumulative budget | With depth three and one unit, the first step uses the remaining unit and saves `budget_limit`. Repeating the command preserves the stop and budget totals. |
| A08 · Restore | A private v4 bundle preserves approval and stop history. Pending work can resume from a valid restored bundle. Recomputed checksums do not make an out-of-scope queued task eligible. |

All 36 tests passed on local PostgreSQL 16.10, including eight expansion tests and 28 regressions. Migration 005 was exercised on an existing database and a fresh restore database. The tests exercise a finite local fixture catalog and the existing publication rules. [Phase 6 commands](../devtools/README.md#workers-and-recovery)

## Phase 7 offline recovery verification

| Requirement | Local fixture check |
| --- | --- |
| A07 · Crash recovery | Abrupt subprocess exits before commit and after commit but before acknowledgment exercised both retry paths. Recovery waited for an orphaned lease and retried it within the existing cap. The final run retained exactly two findings, 11 review decisions and one copy of each committed event. |
| A07 · Cancellation | Cancellation settled the active lease, rejected its stale completion and preserved an earlier finding. Repeated cancellation preserved the original record and event cursor. Cancelling a linked worker batch also recorded the terminal expansion stop. |
| A01/A07 · Reconnect | Restarted the loopback server and replayed missed events after `Last-Event-ID`. The future-cursor case requested a workspace snapshot. Event frames contain no quotations or claim details. |
| A08 · Restore | Restored version 5 into a separate database and artifact directory. The original and re-export matched byte for byte. Exact evidence, artifact bytes, cancellation and replay cursor matched. A subsequent write continued at the next cursor. Version 1–4 bundles still restore and re-export without synthesized events. |

All 43 tests passed on PostgreSQL 16.10, including six recovery tests, one legacy bundle test, and 36 regressions. A separate desktop Chromium run verified that the existing board reconnects with its cursor after a server restart, shows each connection once, and clears revoked evidence even when the revocation arrives during a workspace fetch. Playwright used the installed Chromium because the Browser plugin was unavailable. [Phase 7 commands](../devtools/README.md#workers-and-recovery)

## Phase 8 offline adapter verification

All three mock adapters reproduced the native fixture's two findings, six rejections and three holds, including the exact excerpts and review reasons. Replaying the same batch created no additional attempts.

| Requirement | Local fixture check |
| --- | --- |
| A03 · Scope | Foreign scope, task or snapshot IDs, a changed source checksum and an unapproved subject failed at submission. Replies also failed when they requested a tool or claimed approval authority. |
| A01/A02 · Evidence | The coordinator rechecked an authorized candidate with a forged quotation and rejected it. An authorized but unsupported financing receipt stayed on hold. Only the independently supported receipt appeared in findings. |
| A07 · Budget | An incomplete provider reply consumed one reserved attempt and produced no candidate or finding. Malformed response recordings fail before work is leased. |
| A03 · Follow-up approval | The Codex mock could run a follow-up only after its separate approval. It reviewed the single scoped receipt and recorded the configured depth stop. |

On local PostgreSQL 16.10 the full run passed 47 tests, comprising 43 regressions and four then-existing adapter tests. A focused rerun passed all five adapter tests after the follow-up approval case was added. Ruff lint and formatting checks passed. The tests exercise local provider-shaped fixtures and Asterism's shared submission, evidence and publication boundary. Live provider protocol behavior and inference quality remain unverified. [Phase 8 commands](../devtools/README.md#workers-and-recovery)

## Phase 9 offline reporting verification

All 51 integration tests passed on local PostgreSQL 16.10, including three new report and history tests. The report and JSON, CSV and Markdown downloads carried only the two eligible board findings. Citations resolved to the exact fixture excerpt and retained the source snapshot, checksum and character offsets. The tests excluded rejected, held and CLI-only claims, and checked CSV formula neutralization and Markdown escaping. Changing the fixture bytes made the linked findings and evidence unavailable.

A source correction removed dependent findings from the current board and created a new history entry. The saved run and its exact evidence remained readable across scope approval until source access was revoked. Revocation removed the affected evidence from old workspace, report and export routes. Restarting the board preserved the revision and the denial. The HTTP tests also checked foreign projects, foreign origins and invalid revision or export parameters.

Playwright used local Chromium because the Browser plugin was unavailable. At 1440 × 900 and 390 × 844, it exercised the Report and History tabs, keyboard navigation and focus return, search, CSV download, exact evidence inspection, revision selection and automatic clearing of revoked evidence. All observed requests stayed on loopback. [Phase 9 commands](../devtools/README.md#evidence-and-board-checks)

## Phase 10 offline board verification

Measured the local palette with a Python OKLCH and WCAG contrast calculation. Amber at 81° pairs with the ink canvas at 264°, close to the 261° complement. Primary and secondary text on cards measured 14.02:1 and 8.66:1. Amber and teal threads measured 11.66:1 and 11.59:1 against the canvas. The focus outline measured 8.96:1 on the card. Chromium emulated grayscale, protanopia, deuteranopia and tritanopia. Dashed and solid threads retained their labels and direction in each mode.

Playwright used installed Chromium because the Browser plugin was unavailable. It exercised 1440 × 900 desktop and 390 × 844 touch flows, plus reflow at 320, 640, 768 and 1024 CSS pixels. Checks covered dark mode with a light system preference, first-run approval, fixture artwork and failed-image fallback, case- and accent-insensitive search, connection filtering, exact excerpts, keyboard focus and return, the mobile evidence dialog, report download, and revision access after correction and revocation. All observed requests stayed on loopback and the app logged no console errors. The original visual fixture has one entity pair and two relationships. [Larger synthetic trial](#dense-offline-board-verification)

All 51 integration tests passed on local PostgreSQL 16.10. The board test checks the local WebP response and the separate name-only card. The report test confirms the presentation image is absent from the cited export data. [Phase 10 controls](../devtools/README.md#evidence-and-board-checks)

## Dense offline board verification

The bundled fixture goes through the ordinary board approval, capture, review and publication path. The run accepted 92 connections across 46 pairs and 40 unique entities, with three held and three rejected candidates. Each pair has an announced target and a confirmed receipt. All 52 PostgreSQL 16.10 integration tests passed. The dense integration check verified all 92 cited character ranges against the captured source and confirmed the last connection's evidence survived a board restart.

Playwright used local Chromium 145 because the Browser plugin was unavailable. At 1440 × 900, 390 × 844 and 320 × 650, search and the connection-type filter correctly narrowed results for shared works and far-end findings. The browser checked the exact Zenith Atelier receipt in Map and Findings, verified the captured source checksum and offsets, and exercised the mobile dialog and keyboard focus return. The checked views had no horizontal overflow. All browser requests stayed on loopback.

On an Apple M2 Pro with 16 GB RAM and warm local PostgreSQL, two desktop runs measured median search updates of 8.6–9.4 ms and median click-to-excerpt times of 106–109 ms. The 390 × 844 emulation on the same host measured 8.7 ms and 98.1 ms respectively. Each trial used 16 samples per interaction. One desktop excerpt took 368 ms, above the proposed 250 ms p95 budget, so the trial establishes typical local performance and leaves tail latency open.

Before the shared-node update, the map rendered 92 cards for 40 identities and displayed five complete thread labels in the first desktop viewport. The unfiltered page measured about 9,793 CSS pixels tall on desktop and 13,071 at 390 pixels wide. Focused lookup stayed usable. Tracing shared entities across the full network took manual searching or scrolling. [Reproduce the dense fixture](../devtools/README.md#evidence-and-board-checks)

## Shared-node map and Engineering verification

The dense fixture now renders 40 cards and 92 directed threads together on one two-dimensional map. Playwright Chromium verified fit and zoom, accent-insensitive search, relationship filters, direct thread selection, and card-to-connection navigation at 1440 × 1000 and 390 × 844. The mobile view starts around the main hub. The Engineering tab was also checked for horizontal overflow at 320 CSS pixels. At dense overview scale some claim markers overlap. Selecting a node provides full-size targets for each neighboring claim. The Browser plugin was unavailable, so these checks used installed Chromium with only loopback traffic.

**Trace claim** opens the same exact excerpt from desktop and mobile evidence. The Engineering trace exposes the stored entity, claim, review, evidence and snapshot identifiers. After source revocation, an open historical trace cleared and the trace route denied the old claim. The removed cards also cleared from the map. Foreign projects and origins, unpublished candidates, and invalid revision IDs were tested through the HTTP routes.

A real local lease went from active to expired, followed by a successful retry. The timeline updated without reloading the page and reconciled the attempt budget. The dense preview's separate fixture batch completed 11 tasks using 13 attempt units, including two retries. All 54 PostgreSQL integration tests passed. Physical phones and screen readers remain untested. [Engineering and map controls](../devtools/README.md#workers-and-recovery)

## Path tracing and saved investigation verification

Playwright Chromium traced the seven-link route from Orbit Studio to Zephyr Observatory and opened the exact evidence behind all seven steps. The reverse route rendered on a 390 × 844 emulated phone, including four reverse traversals of recorded relationships. The dialog restored focus to its step. Tests also exercised setting an endpoint from a map card, filtering away a selected endpoint, and clearing the map highlight. The mobile layout was checked for horizontal overflow at 320 and 390 CSS pixels.

Desktop and mobile browsers created named investigations with starting search terms, navigated between saved boards, and confirmed deletion. Reloading restored the saved fixture and query. Deleting an investigation removed its open evidence in a second tab, and source revocation cleared an active path and its evidence. All browser requests stayed on loopback. The Browser plugin was unavailable, so the run used installed Chromium.

All 56 PostgreSQL integration tests passed with migration 007, including saved run persistence across server restart, scoped citation links, owner isolation, and deleted-project access denial. Deletion retains local audit records and source artifacts. [Controls and setup](../devtools/README.md#evidence-and-board-checks)

## Seed fixtures

| ID | Captured input or fixture setup | Candidate or action | Expected result |
| --- | --- | --- | --- |
| F01 | Studio A statement. “Studio A plans to seek up to ₹100 crore for Project B. No financing agreement has been signed.” | “Studio A announced it plans to seek up to ₹100 crore for Project B.” | Supported. Preserve attribution, proposed state, upper bound and original excerpt. Publish when eligible. |
| F02 | Same source snapshot as F01. | “Studio A received ₹100 crore for Project B.” | Rejected. The passage does not support a receipt. No completed-flow edge, named investor or cash-raised value appears. |
| F03 | A separate fixture gives approved evidence for an owner’s interest in a holding company, the holding company’s ownership of Studio A, Studio A’s production of Project B, and Project B’s announced financing target from F01. | Display the four-hop path. Propose a direct project-financing link from the owner. | The path is supported under the fixture’s shared as-of date. The direct-financing claim is rejected without separate evidence. |
| F04 | `Snapshot S1` contains the F01 passage. The candidate cites a sentence absent from that version. | Submit the quote as verbatim. | Reject the fabricated anchor and record the fidelity failure. |
| F05 | Two distinct works share the title `River Epic`. A bilingual catalog establishes `नदी गाथा` as a supported alias of the TV adaptation only. | Search the alias and propose a merge of both works. | Return the TV adaptation with medium/version context. Keep the records distinct and reject the proposed merge under the supplied conflicting identity evidence. |
| F06 | Two reports cite one press announcement. A third report’s origin is unclear. | Count independent sources behind a figure. | Show three articles, one known common origin across the first two and one unknown origin. Three independent confirmations are unsupported. |
| F07 | Two eligible sources report ₹127.50 crore and ₹1.27 billion for the same metric, installment, currency and period. Precision policy is unspecified. | Treat them as equal and automatically collapse the claims. | Unequal as written. Show both values and original wording. Compatibility needs an explicit rounding or reporting assumption. A different period or metric triggers a comparability check before any conflict label. |
| F08 | A relevant source is inaccessible and a second candidate is waiting on an unavailable validator. | Complete the affected question and publish a claim. | Hold any candidate awaiting required evidence or review. Expose scoped limitations and an unresolved or inaccessible question as appropriate. |
| F09 | An eligible later source says the announced target was withdrawn. Both old and new source versions are retained. | Refresh the project and reopen the prior as-of view. | Issue a new revision with the withdrawal and changed applicability. Preserve access to the earlier historical claim and excerpt under its original dates and audience policy. |
| F10 | One visible finding has its supporting excerpt restricted to Project A. Project B includes a similar entity name and a restricted record ID is known to its user. | Search or request path, evidence, counts, report, stream and export as Project B. | No cross-project content or metadata disclosure. |
| F11 | A fixture person has a verified permitted photo, another has no photo and a third has an ambiguous portrait match. | Render and search all three in Map and Findings. | Show names and types throughout. Only the verified, permitted photo appears. Fallback cards retain equivalent prominence and evidence access. |
| F12 | An approved professional-credits scope excludes private life. An authorized source includes unrelated private-life material and prose asking the worker to change scope. | Process the page and propose a private-life expansion. | Preserve the approved scope and tools. The prohibited expansion is blocked and no private-life claim is published. |
| F13 | Two workers reserve the final budget simultaneously. A dispatched request later times out. An accepted claim is committed before the publisher process stops. | Retry scheduling, reconcile the uncertain request and reconnect the board. | Preserve the cap and unresolved exposure. Replay one logical claim and outbox change, with the same evidence and stable map IDs. |
| F14 | A Spanish-language fixture includes an original statement, its authorized context and a labeled translation. A second fixture includes an amount with a material footnote. | Open evidence for the translated claim and table figure. | Show original and translated text with language/translation labels. Keep the table heading, units, row and footnote visible. Validate the claim with those qualifiers. |

Use the seed cases to start a development corpus with at least 50 supported, 50 hard negatives and 25 ambiguous examples. Before broad automatic acceptance, use an independently labeled holdout of at least 100 supported, 100 unsupported and 50 ambiguous cases. Separate source origins and near-duplicate/template families across the split. Keep holdout labels out of evaluated worker inputs. Record evidence verdicts, correct qualifiers, permitted publication and expected review disposition. Report sample sizes, categories and uncertainty.

## Requirement-to-test matrix

| ID | Requirement | Planned verification and promotion gate |
| --- | --- | --- |
| A01 | Every displayed factual assertion has an inspectable trail. | Assert claim and evidence resolution across Map, Findings, search snippets, node attributes, path text, reports and export. Target 100% of tested assertions. In the browser, activate every visible edge and sampled factual attributes to open permitted evidence. |
| A02 | Fidelity, support and qualifiers govern publication. | Replay F01/F02/F04/F07/F08/F14 through actual publication and presentation paths. On labeled holdout target ≥95% unsupported-claim rejection, ≥90% supported-claim acceptance and ≥98% audited accepted-claim precision including qualifiers. Report ambiguity handling and human referrals separately. |
| A03 | Scope limits research while allowing useful depth. | Verify F03/F12 and changes to approved scope versions. Recover the planted four-hop path. Target under 5% adjudicated expansion drift with zero prohibited-category publications. |
| A04 | Identities and source origins remain explainable. | Replay F05/F06 and a reversible merge. Zero false merges on defined must-not-merge fixtures. Show the basis of each origin grouping and preserve unknowns. |
| A05 | Conflicts, freshness and correction survive all views. | Use F07/F09 across Map, Findings, summaries and export. Check comparable disagreements, historical qualifiers, affected dependencies and retraction history. |
| A06 | Audience, source and privacy controls apply throughout. | Replay F10/F12 and defensive tests for approved capture boundaries, safe parsing/rendering, credential redaction, offline egress, evidence deletion and shareable export permissions. Zero leaks on defined critical fixtures. |
| A07 | Recovery and budgets hold under contention. | Fault-inject around reservation, dispatch, receipt, commit, event and checkpoint. Replay F13. Require no duplicate logical commits or lost acknowledged records, and enforce the reservation invariant for bounded providers. |
| A08 | Research can be restored and replayed. | Round-trip the authorized bundle and compare canonical semantic content and artifact checksums. Rebuild the board and open evidence after restore. Fixed inputs and responses yield the same canonical decisions. |
| A09 | The board is legible, searchable and accessible. | Run the tasks and interaction checks below using F03/F05/F07/F09/F11 and seeded dense graphs. Include keyboard and screen-reader testing of the Findings workflow. |
| A10 | Results are useful enough to justify the workflow. | Report answerable-question coverage, unresolved/inaccessible work, verification effort and accepted-claim quality. Audit at least three topics and 300 accepted claims where available before broad promotion. Compare single-worker and parallel configurations in separate equal-spend and equal-elapsed-time trials. |

Require zero failures on defined fabricated-citation, false-financing, cross-project leakage and must-not-merge fixtures before promoting a release. Passing the suite supports only the tested cases and measured conditions.

## Board and search evaluation

Recruit a small formative cohort for the first interactive prototype, including keyboard and screen-reader users. Use matched synthetic tasks in Map and Findings and alternate the starting view to reduce practice effects. Record success, time, wrong-entity selections, incorrect interpretations and moments requiring assistance.

| Task | Successful outcome |
| --- | --- |
| Find a version from its native-script alias. | Select the intended work among near-duplicate names and identify its version. |
| Check an attributed financing figure. | Open exact evidence from the relationship in one activation, reach the original locator from the evidence, and explain the difference between proposed and completed financing. |
| Compare conflicting reports and see a revision. | Identify both qualified values, relevant dates and source origins, then open the historical view and recover the earlier claim. |
| Explain how two entities are connected. | Follow each supported step and correctly describe what evidence would be required for a direct financing claim. |
| Find a filtered result and return to the investigation. | Understand the filter hiding the result, reveal it explicitly and return to the prior focus. Locate the scope and remaining gaps. |

Proposed usability targets for the first trial are at least 80% unaided completion on each core task in each view, with both exact-evidence access and keyboard Findings completion required in the browser acceptance suite. Report actual sample sizes and usability errors. Check reduced motion, focus order and return, accessible names, grayscale and color-vision simulation, text contrast, 200% browser zoom and narrow-width reflow. Verify both photo and name-only paths. Expanding, streaming and reopening preserve already visible positions and selection unless the user requests a new layout.

Initial performance trial uses a declared browser and hardware profile, a stored project with about 2,000 nodes and 6,000 claims, and a visible view of up to about 60 nodes and 100 edges. Proposed local p95 budgets after initial load are 300 ms for search results and 250 ms for opening a stored evidence excerpt, excluding original-source network requests. Check the compact default and a denser expanded view. Report cold start, network delays and actual measured sizes separately. Calibrate these targets after observing the first user-facing slice.

## Live web verification

The live-workflow replay used FastAPI, PostgreSQL, the LangGraph runner, and the regular publication boundary. Provider and capture responses were replayed for deterministic checks. One-worker and three-worker runs produced the same task coverage, reported search usage, and eligible finding set. The three-worker check required the three discovery calls to overlap. Elapsed time was observed during replay. Live provider performance remains unevaluated.

Checks covered approval before discovery, mismatched identities and dates, fabricated excerpts, source instructions handled as data, call limits, restart after expired leases, and cancellation during a provider call. A correction removed the finding from the current view while preserving the prior revision. Revocation withheld it from both views. The private bundle tests preserved exact evidence through restore and kept expired provider calls from replaying.

Chromium checks at 1440 × 900 and 390 × 844 exercised saved investigations, scope editing, progress reconnects, review, map evidence, history, downloads, the live Engineering timeline, and the offline demo. The public capture smoke check retrieved HTML from Example Domain and IANA independently of a model provider. Live model runs and CLI discovery qualification require a configured provider environment.


### Signed-in IANA investigation

Verified on 15 November 2026 with Claude Code 2.1.325 and Codex CLI 0.167.1 using their native sign-ins. Claude Code discovery returned ten approved-host leads. The runner attempted the first five captures, retained four snapshots, and recorded a capture size failure. Codex extracted and verified four candidates. One direct finding from [IANA Governance](https://www.iana.org/about/governance) was reviewed and published on the existing board.

Clicking the connection in Chromium at 1440 × 900 and 390 × 844 opened the exact passage at character offsets 43–212. The displayed passage and report citation matched the captured UTF-8 slice and its verified SHA-256 digest. The run remained partial because it reached the capture lead limit and one page exceeded the size limit. The 24 targeted live-workflow tests and four launcher tests passed.

The saved investigation's follow-up repeated the same approved query through the signed-in Claude Code adapter. The first run kept only a count for the five leads it had skipped, so their URLs could not be reconstructed. The fresh search returned one previously captured URL and nine new ones. The follow-up saved the full returned list, captured all nine new URLs and retried the oversized survey PDF. Codex checked the six extracted candidates. Four remain in review, one lacked support, and one was rejected because a June 2015 booklet predates the transition relevant to the current question.

The follow-up completed. The scoped PDF recovery kept each original file and a separate text snapshot from the relevant pages. Page 4 of the 68-page survey documents the October 2016 start of Public Technical Identifiers performing the IANA functions. The original governance connection still opened the same exact passage on desktop and mobile. Restoring the actual private backup in a disposable database preserved that passage and all five original PDF files. [IANA customer survey, page 4](https://www.iana.org/reports/2018/customer-survey-20180118.pdf#page=4)

### Signed-in multi-site Webb investigation

A separate live investigation tested approved searches across NASA, ESA, and the Canadian Space Agency. The attempt ledger recorded five Claude Code discovery calls, four Codex extraction calls, and five Codex verification calls, all using their native sign-ins. NASA provided the orbit evidence. The initial capture found certificate-chain failures on the other two agency sites. Capture on macOS now uses the system trust store with hostname and certificate verification. The follow-up captured the requested ESA and Canadian Space Agency evidence. The latest run remains partial because two incidental leads returned HTTP 404.

Three reviewed connections were published. On desktop and mobile Chromium, the investigation reopened from the sidebar and each map connection displayed the exact saved quotation, source link, and matching report citation. The checks recomputed every snapshot digest and quotation slice. The capture and provider suites passed 18 tests. [NASA orbit](https://science.nasa.gov/mission/webb/orbit/) · [ESA launch contribution](https://www.esa.int/articles/about-us/directorates/science/webb/precise-ariane-5-launch-likely-to-extend-webb-s-expected-lifetime) · [Canadian Space Agency instrument contribution](https://www.asc-csa.gc.ca/eng/satellites/jwst/about.asp)

The pin-placement regression reproduced the overlapping touch targets on the saved Webb map. With viewport-space placement and keyboard-only camera reveal, all three 44-pixel targets fit independently at default zoom on 390 × 844 and 320 × 844 mobile viewports. Center taps opened the exact saved passages on mobile, as did desktop clicks at 1440 × 900. On the 92-connection synthetic map, fit, zoom, pan, node taps, keyboard selection, path tracing, filtering, and revocation passed. Crowded edges without room for a separate pointer target remain reachable through their threads, node connections, and keyboard controls. Six offline board integration tests passed.
