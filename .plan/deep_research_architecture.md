# Asterism deep-research architecture

**Revised 26 November 2026.** This document describes Asterism’s public-web research engine and its release acceptance criteria. [Product plan](README.md)

## From a question to a connection

A reader asks a question, optionally adds keywords, and chooses **Review search plan**. The planner shows what the research should establish, the exact queries it proposes, and any date or source restrictions. The reader can edit the plan. **Approve & search** authorizes that batch. The investigation is saved in the sidebar and can be reopened, continued with an approved follow-up, or deleted.

The worker discovers public sources and the application captures them. **Review evidence** shows a candidate, its passage and the verifier’s decision. A supported candidate needs a separate publication decision before it becomes a graph edge. A reader can search the board, trace a path between two entities, and inspect the evidence for each step. Two documented steps through an intermediary establish only those two relationships. [Research API](../asterism/live/web.py) · [Publication rules](../asterism/live/publication.py) · [Path tracing](../asterism/board/static/paths.js)

**Research inputs are public web sources.** The application stores its own captured evidence, settings and investigation history privately. Reading personal files, scanning folders and uploading documents are outside the research boundary. Synthetic records exercise the developer test suite.

```mermaid
flowchart LR
    P[Editable plan] -->|Approve search| D[Discover URLs]
    D --> C[Capture public sources]
    C --> E[Extract claims and passages]
    E --> V[Verify support]
    V -->|Supported| R[Review evidence]
    V -->|Unsupported or uncertain| H[Hold with reason]
    R -->|Publish| G[Searchable graph]
    G -->|Select connection| S[Open exact passage]
```

## The engine today

| Component | Implemented behavior |
| --- | --- |
| Browser and API | A native HTML, CSS and JavaScript board calls FastAPI. Pydantic inputs describe the question, scope, provider roles and limits. [Contracts](../asterism/live/contracts.py) |
| Providers | Roles are independently selectable. With the two signed-in macOS launchers ready, Claude Code searches and Codex plans, extracts and verifies. This combination uses the existing logins. Other configured providers can fill their supported roles. [Provider setup](../asterism/live/provider_setup.md) |
| Coordination | A separate LangGraph runner uses one PostgreSQL queue for discovery, capture, extraction and verification. An approved run uses one to three workers. Leases fence writes and recorded attempts support cancellation and recovery. An ambiguous provider attempt requires inspection. [Runner](../asterism/live/runner.py) · [Queue](../asterism/live/queue.py) |
| Source capture | Each approved query queues up to five distinct leads. The application captures eligible HTML, plain text, isolated PDFs and supported SEC/GLEIF records. Each outgoing HTTP request, including a redirect, checks its destination and consumes the approved network budget. Search snippets supply leads. [Capture service](../asterism/live/capture.py) · [Pipeline](../asterism/live/operations.py) |
| Evidence | Extraction receives bounded windows ranked across the snapshot. A primary passage and up to five supporting passages are anchored by their Unicode offsets. Verification receives the approved questions, passages and surrounding context. Access, correction history, verifier support and user approval govern publication. [Evidence checks](../asterism/live/publication.py) |

The evidence drawer opens the cited table row and each supporting passage. Funding stages and periods stay attached to the individual claim.

## Design and acceptance requirements

### 1. Read tables and long sources in context

Start with public HTML. Preserve section headings, table captions, row and column labels, units and footnotes in a versioned text representation. Rank bounded windows against each approved evidence question across the full snapshot. Pass the selected windows, their snapshot positions and associated headers to the extractor. Record what was examined and where coverage ran out.

One candidate may cite several spans within one snapshot. Each span records its role, snapshot digest, exact quotation and half-open Unicode character offsets. The primary span gives the relationship or table row. Supporting spans identify the entity, period, units or qualification. The application checks each position against the immutable snapshot and the windows actually supplied. Include those positions in candidate deduplication so the same text in two rows stays distinguishable.

The verifier sees all cited spans and their surrounding context. If a footnote changes the meaning, it must travel with the claim into the evidence drawer and cited export. A missing unit, unsupported payment status or unresolved identity keeps the candidate out of published findings. Use the same span validation for review, graph, path, report, export, history and restore. Current access applies whenever evidence is read.

### 2. Represent what a financial source actually says

| Research question | What the graph should preserve |
| --- | --- |
| What holdings, income, or valuations appear in a public financial disclosure? | Record a disclosed holding, reported income, and a dated net-worth estimate as separate claims. Identify the owner or recipient named in the record, the period, amount or range, and who reported it. Committee receipts belong to the named committee rather than personal income. A disclosure range alone cannot establish an exact personal net worth. |
| What funding did a public agency authorize versus actually disburse to a program? | Identify donor, recipient, program, year, and form of support. Distinguish requests, authorizations, appropriations, obligations, and disbursements. Distinguish an approved contract ceiling from a documented delivery. Label the basis of any valuation and whether the figure is annual or cumulative. |

Keep the source’s original wording, currency, scale, bounds, precision and fiscal period. Normalize units using decimal arithmetic. An undisclosed amount stays unknown. A total needs cited inputs with matching measures and non-overlapping periods. A currency conversion needs its own dated rate and derivation. Conflicting amounts stay visible as attributed claims when they refer to comparable facts.

Keep existing entity IDs and reversible merge history. An evidenced identifier can suggest a match for review. A shared website or similar name does not establish that two legal entities are the same. Count independent sources using documented underlying origins. If three articles quote one filing, show the filing and its three reports. Similar wording alone leaves their independence unresolved. [Identity ledger](../asterism/live/identity.py) · [Evidence and financial contract](contract.md)

### 3. Reach better public records

Use the evidence question to select source types. Public financial disclosures call for dated statutory filings, while institutional funding questions may require both budget appropriations and disbursement ledgers. Keep general web search available for questions without a specialized source strategy.

Add public PDF and structured registry capture when a tested question needs them. A PDF starts from an approved public URL. Preserve the original digest, extraction version and page anchors. Run the decoder in a process with restricted filesystem access, no network and bounded time, memory, pages and output. For a registry response, preserve its locator, retrieval metadata, original digest, and the field path and exact value used. SEC filings and GLEIF records are candidates for corporate identity questions. Qualify each connector against its intended evidence question before enabling it.

Registry requests and links found on captured pages go through the application fetch service. Check both the approved scope and the connector’s permitted hosts on every hop. Preserve source publication date separately from retrieval time and the period a record describes. Record a gap when the required date, content or permission cannot be established.

### 4. Go deeper through approved follow-ups

Give each evidence question a durable ID. Track which queries, captures, candidates and reviewed findings address it. Show whether it is answered, partial, disputed or unresolved, with a reason and links to the relevant records. The Engineering timeline can then explain what a worker did, while the reader can see what the run established.

At the end of a batch, the planning role may propose a specific next query or public record, linked to an unanswered question and the source that prompted it. Show the reader the exact proposed work, restrictions and limits. A new query, newly proposed fetch outside the approved batch or broader scope needs approval before dispatch. Existing approvals retain their original single batch. The user’s approval to search and their later decision to publish remain distinct. [Approved query enforcement](../asterism/live/providers.py) · [Run creation](../asterism/live/repository.py)

Keep the existing runner and queue. Reserve each provider attempt, including model-assisted reassessment and separate extraction calls, against the applicable call limit. Show planning-preview usage separately from attempts charged to an approved run. Bound network requests, redirects, retries and captured bytes separately. Report known costs and mark uncertain charges explicitly. Persist the parent approval, task identity, attempts, source references and stop reason. Use run-wide deduplication for previously captured leads, honor cancellation, and never automatically repeat a provider call with uncertain billing.

## Delivery and release gates

| Release | Deliverable and acceptance check |
| --- | --- |
| 1 | **An inspectable financial table.** Put the same amount in two fiscal years beyond character 32,000 of a test report. The approved finding opens the correct row, year, unit and material footnote on desktop and mobile. Changing the year or claiming a completed payment when the source records a pledge fails verification. |
| 1, same release | **Compatible evidence storage.** Introduce a new bundle format with the first persisted multi-span records. Keep readers for v1–v7, including v6 live records, v7 reversible merges and legacy PDF attachments. Explicitly convert old row shapes and validate them according to their version. Round-trip the table finding, restore a prior interrupted run under its original approval, and replay and undo an existing merge. Recheck revocation across map, evidence, history and exports. [Bundle formats](../asterism/bundle.py) · [Live restore checks](../asterism/live/backup.py) |
| 2 | **Public-record quality.** Run two separately approved public-web investigations, one covering public financial disclosures and one covering institutional grant funding. Audit each published edge against its captured source. Check ranges, dates, recipients, funding stages, shared origins, and unanswered questions. Add PDF or registry support against a demonstrated coverage gap and test backup and restore of the new evidence format. |
| 3 | **Bounded follow-ups.** Demonstrate that a proposed new query waits for approval. Compare one and three workers under the same approved limits and record coverage, duplicates, elapsed time and reported usage. Interrupt, resume and cancel runs. Confirm exact evidence remains reachable and the timeline explains why each run stopped. |

## Qualification notes

- Repository integration tests run on two fresh PostgreSQL 16 databases. The PDF checks exercise OS-level isolation on macOS; Linux `bubblewrap` PDF isolation requires host qualification on Linux.
- On desktop (1440 × 1000) and mobile touch (390 × 844) viewports, equal-value multi-year financial rows open their respective fiscal-year row, units, and qualifying footnotes while preserving original snapshot digests and offsets across database upgrades.
- Under controlled providers, single-worker and multi-worker runs produce identical published findings and citations, recover cleanly from interrupted capture leases, and fence late provider responses on cancellation.
