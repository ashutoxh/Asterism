# Asterism

**Asterism** is a local-first, evidence-backed research workspace that turns public-web questions into searchable relationship graphs. Every published connection opens the exact source passage, metadata, and provenance chain behind it.

```
Ask a question → Review & approve search plan → Discover & capture public sources
→ Extract & verify claims → Review & publish → Explore graph, paths, and cited exports
```

---

## Why Asterism

- **Approval-gated research:** The planner drafts search queries, sub-questions, domain/date filters, and topic-specific evidence rules. Nothing hits the web until you approve the plan, and proposed follow-ups wait for separate approval.
- **Exact, anchored evidence:** Published findings link to immutable captured snapshots with SHA-256 digests and half-open Unicode character offsets. Financial and structured claims retain their original wording, units, fiscal period, stage (e.g., pledge vs. disbursement, contract approval vs. delivery), and qualifying footnotes.
- **Primary-source capture:** Captures public HTML (preserving tables, headers, units, and footnotes), plain text, sandboxed PDFs, generic public JSON endpoints, and structured corporate registries (SEC EDGAR, GLEIF LEI). Leads are ranked toward primary sources, and paywalls, blocks, or budget stops are recorded explicitly as coverage gaps.
- **Local-safety boundaries:** Runs on loopback with a per-launch Bearer credential, treats retrieved pages and archives as untrusted input, parses HTML/text/JSON in resource-bounded subprocesses (CPU, memory, wall-time, and output limits), isolates PDF decoding with OS-level sandboxing, and requires explicit local re-approval before resuming active runs imported from a backup.
- **Durable & portable storage:** Projects, scope revisions, task leases, review history, reversible entity merges, and captured artifacts live in local PostgreSQL 16 and private artifact storage, with checksummed backup/restore bundles (including streaming binary archives for large PDFs).

---

## Requirements

- **Python** 3.11+
- **PostgreSQL** 16 (local)
- **PDF support (optional):**
  - macOS: `brew install poppler` (uses `pdftotext` + `sandbox-exec`)
  - Linux: install `poppler-utils` and `bubblewrap` (`bwrap`) with unprivileged user namespaces enabled

---

## Quick Start

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

createdb asterism_web
export ASTERISM_DSN='dbname=asterism_web'
export ASTERISM_ARTIFACTS="$PWD/.asterism/web-artifacts"

.venv/bin/python -m asterism migrate
.venv/bin/python -m asterism serve-web
```

Open the private `#access=...` URL printed by `serve-web`. When stdout is redirected, Asterism writes the launch URL to an owner-only (`0600`) file and prints its path. The browser strips the credential from the address bar and stores it in `sessionStorage` for the current tab; restarting `serve-web` rotates the credential.

To run the background research worker separately:

```sh
.venv/bin/python -m asterism serve-web --external-runner
.venv/bin/python -m asterism work-web
```

---

## Providers

Asterism supports selectable providers per role (**Planning**, **Discovery**, **Extraction**, and **Verification**):

- **API providers:** OpenAI (`openai`), Anthropic (`anthropic`), and Z.AI (`zai`). Configure model IDs and API keys in the top-bar **Settings** modal (saved to an owner-only file next to `ASTERISM_ARTIFACTS`, excluded from backups) or via environment variables.
- **Signed-in CLI launchers (macOS):** Run `serve-web --use-existing-cli-logins` (and `work-web --use-existing-cli-logins` if running an external worker) to use existing local Claude Code and Codex CLI sign-ins inside isolated per-task workspaces.

See [asterism/live/provider_setup.md](asterism/live/provider_setup.md) for all six adapters, environment variables, and custom isolation helpers.

---

## Using the Workspace

1. **Create an investigation:** Click **New investigation**, enter a research question (and optional keywords), and select **Review search plan**.
2. **Edit & approve scope:** Adjust queries, sub-questions, topic-specific evidence rules, date/domain bounds, worker count (`1–3`), provider-call cap, and HTTP request cap (`1–200`, including redirects). Undated sources (including PDFs) are kept by default when date bounds are set unless you enable strict publication-date filtering.
3. **Review evidence:** Inspect the exact source passage, supporting spans, and automated verification result. Publish or reject claims individually, or use the batch review bar (up to 50 claims per batch, atomic against concurrent changes).
4. **Explore & export:** Search published findings, filter by relationship, trace shortest paths between entities, inspect historical revisions, and download cited **JSON**, **CSV**, or **Markdown** reports.
5. **Entity merges & backups:** Use CLI commands (`entities`, `merge-entities`, `undo-merge`, `provenance-history`) for reversible canonical identity merges, and `export` / `import` for private checksummed backups. Active runs restored from a backup pause until you review their exact plan and approve resumption in the workspace.

---

## Architecture & Docs

- [Code map & contribution rules](AGENTS.md)
- [Product plan](.plan/README.md) · [Deep-research architecture](.plan/deep_research_architecture.md) · [Evidence contract](.plan/contract.md)
- [Provider setup](asterism/live/provider_setup.md)
- [Developer fixture harness](devtools/README.md)

---

## Developer Verification

Run the test suite against two separate, disposable PostgreSQL 16 databases:

```sh
createdb asterism_test
createdb asterism_test_restore
ASTERISM_TEST_DSN='dbname=asterism_test' \
ASTERISM_TEST_RESTORE_DSN='dbname=asterism_test_restore' \
.venv/bin/python -m unittest discover -s tests -v
```

---

## Boundaries

Research inputs come solely from the public web within your approved scope. Local files, folders, uploads, and filesystem indexing stay outside investigation inputs. Saved projects, settings, and captured snapshots are application-managed private data.
