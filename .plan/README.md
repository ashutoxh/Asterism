# Asterism product plan

Asterism researches the public web and turns a question into a saved, searchable relationship graph. Every published connection opens the captured passage that supports it. [Run the workspace](../README.md)

The [deep-research architecture](deep_research_architecture.md) describes the engine, financial evidence rules and outstanding release criteria.

## What an investigation should answer

- **Public financial disclosures.** Which holdings, income streams, or valuations did a public filing report, for which period, and in what amount or range? An estimate should identify its source, date, and uncertainty. Each holding, income stream, and estimate is a separate claim.
- **Public budgets and institutional funding.** Which donor or agency funded which program, when, and according to which public record? A pledge, an appropriation, an authorization, and a disbursement describe different events. The map should let a reader inspect the evidence for each.
- **Connections across topics.** A reader can trace a path through people, organizations and events, inspect each step and see which questions the available evidence leaves open. A multi-step path establishes only the relationships documented along it.

## Product boundaries

| Decision | Rule |
| --- | --- |
| Research sources | Investigations use public web sources within the approved scope. Personal files, folders, uploads and filesystem indexing are outside the product. |
| Approval | The planner proposes a goal, evidence questions, search queries and restrictions. The user can edit them before approving the search. Further research requires an approved follow-up. |
| Publication | An exact passage from an accessible captured source, a supporting verifier decision and user approval are required for a connection to appear. Preserve attribution, dates and qualifications. |
| Saved research | Keep projects, scope revisions, run activity, evidence snapshots and review history in private application storage. A private backup can restore these records. |
| Board | Use a dark, searchable map with labeled connections. Support selection on desktop and mobile, a name on every entity card and evidence access from each path step. |

## Current implementation

FastAPI and Pydantic handle the browser and provider contracts. A separate LangGraph worker uses the PostgreSQL task queue to run discovery, capture, extraction and verification. The capture service retrieves public HTML, plain text, isolated PDFs and supported public registry JSON. Verified findings retain their exact passages and question associations. The board uses native HTML, CSS and JavaScript. The workspace supports authenticated CLI and API providers by role. [Code map](../AGENTS.md) · [Provider setup](../asterism/live/provider_setup.md)

The developer suite uses recorded and synthetic data to verify evidence access, retries, graph navigation and backup compatibility. Historical fixture results and design targets are documented separately. [Verification record](acceptance.md) · [Evidence contract](contract.md) · [Board design](board.md)
