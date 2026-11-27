# Working in Asterism

Start with the code map below and open only the modules and tests relevant to the change. The [README](README.md) has setup and verification commands. The [plan](.plan/README.md) describes product intent and future milestones.

Research uses the public web. Keep local files, folder browsing, uploads and filesystem indexing out of investigation inputs. Use synthetic sources only in developer tests and their fixture harness. Saved projects and captured web snapshots are application-managed data.

## Code map

| Area | Location |
| --- | --- |
| Product CLI, shared administrative commands and developer fixture CLI | `asterism/__main__.py`, `asterism/cli.py`, `devtools/fixture_cli.py` |
| PostgreSQL access, project and scope writes, source artifact storage | `asterism/store.py` |
| Public-web publication eligibility and evidence, fixture publication checks | `asterism/live/publication.py`, `asterism/findings.py` |
| Shared browser board and developer fixture server | `asterism/board/static/`, `asterism/board/server.py` |
| Private browser launch, local API authentication and browser requests | `asterism/live/serve.py`, `asterism/live/workspace_access.py`, `asterism/live/web.py`, `asterism/board/static/workspace-session.js` |
| Saved public-web investigations and sidebar | `asterism/live/repository.py`, `asterism/board/static/investigations.js` |
| Shortest paths through eligible board findings | `asterism/board/static/paths.js` |
| Read-only claim and queue diagnostics | `asterism/board/engineering.py`, `asterism/board/static/engineering.js` |
| Developer board catalog, synthetic data and assets | `asterism/board/saved.py`, `asterism/board/fixtures/` |
| Local fixture capture, deterministic review, and persistence pipeline | `asterism/evidence/` |
| Local worker pool, lease fencing, and budget ledger | `asterism/workers/` |
| Fixture provider wire formats and candidate authorization | `asterism/workers/adapters/` |
| Live research API, approvals, task runner, and board projection | `asterism/live/` |
| Live question coverage, follow-up scope and per-request budgets | `asterism/live/questions.py`, `asterism/live/follow_ups.py`, `asterism/live/queue.py` |
| HTML table parsing, window ranking, and multi-span financial checks | `asterism/live/documents.py`, `asterism/live/financial.py`, `asterism/live/publication.py` |
| Bounded capture parsing and resource supervision | `asterism/live/capture.py`, `asterism/live/parser_worker.py`, `asterism/live/process_limits.py` |
| Source-strategy playbooks, sandboxed PDF decoder, and registry connectors | `asterism/live/playbooks.py`, `asterism/live/pdf_worker.py`, `asterism/live/connectors.py` |
| Reversible live entity merges and identifier merge suggestions | `asterism/live/identity.py`, `asterism/live/publication.py` |
| Live provider setup and supported capabilities | `asterism/live/provider_setup.md` |
| Provider settings and health | `asterism/live/provider_settings.py`, `asterism/live/settings_web.py`, `asterism/live/provider_health.py`, `asterism/board/static/settings.js` |
| Signed-in CLI launchers and Claude search authorization | `asterism/live/cli_isolation.py`, `asterism/live/cli_macos.py`, `asterism/live/provider_claude_search_hook.py` |
| Durable project event cursors | `asterism/events.py` |
| Approved follow-up questions, expansion limits, and stop records | `asterism/expansion/` |
| Synthetic F01/F02 definitions and loading | `asterism/synthetic.py`, `asterism/fixture.py` |
| Private backup, large artifact transport, historical formats and restore approval | `asterism/bundle.py`, `asterism/bundle_transport.py`, `asterism/live/backup.py`, `asterism/live/restored_runs.py`, `asterism/board/static/restored-runs.js` |
| Identity decisions, evidence origins, source corrections and conflict comparison | `asterism/provenance/` |
| PostgreSQL schema and constraints | `migrations/` |
| CLI, pipeline and board integration tests | `tests/` |
| Shared local announcement fixture | `asterism/evidence/fixtures/` |

## Changes and reviews

- Organize by feature or responsibility. Keep a feature and its supporting code close together. Use a small module for a small feature. Grow it into a package when it has several related modules. Update this map when entry points move.
- Put a rule in one canonical place and call it from each user-facing entry point. Keep publication eligibility shared across findings, evidence inspection and exports. Reuse existing contracts and schema terminology.
- Use descriptive names, short straight-line functions and explicit inputs. Comments explain invariants or decisions that code alone cannot convey. Add abstractions when they remove real repetition or protect a real boundary.
- Remove code superseded by your change in the same patch. Check old call sites, imports, tests, fixtures, configuration and docs for leftovers. Keep compatibility paths with active callers and applied migrations intact.
- Make changes easy to review. Match the existing style, keep the diff scoped to the task, and include setup changes or migrations needed to exercise the normal entry point. Run focused tests and report what was verified and what remains open. Use disposable databases for PostgreSQL integration tests.
