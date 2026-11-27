# Fixture verification

Run these commands from the repository root with the project's Python environment and disposable PostgreSQL databases. The fixture harness is for regression tests of evidence review, graphs, queue recovery and backup compatibility. The public-web workspace starts with `python -m asterism serve-web`. [Product setup](../README.md)

## Prepare a fixture project

```sh
createdb asterism_demo
export ASTERISM_DSN='dbname=asterism_demo'
export ASTERISM_ARTIFACTS="$PWD/.asterism/demo-artifacts"
.venv/bin/python -m devtools.fixture_cli migrate
.venv/bin/python -m devtools.fixture_cli create-project 'Synthetic financing test'
```

Use the returned project ID as `PROJECT` in the examples below.

## Evidence and board checks

```sh
.venv/bin/python -m devtools.fixture_cli approve-scope "$PROJECT"
.venv/bin/python -m devtools.fixture_cli process-local "$PROJECT" asterism/evidence/fixtures/announcement.json
.venv/bin/python -m devtools.fixture_cli findings "$PROJECT"
.venv/bin/python -m devtools.fixture_cli review "$PROJECT"
.venv/bin/python -m devtools.fixture_cli serve "$PROJECT" --port 0
```

Use the printed loopback URL to exercise selection, path tracing, report citations and evidence access. For the dense graph, serve a fresh fixture project with `--fixture dense`, approve its scope and run the synthetic batch. [Recorded board checks](../.plan/acceptance.md#dense-offline-board-verification)

## Workers and recovery

```sh
.venv/bin/python -m devtools.fixture_cli queue-local "$PROJECT" asterism/evidence/fixtures/announcement.json --workers 2 --budget 13
.venv/bin/python -m devtools.fixture_cli work-local "$PROJECT" '<batch id>' --recover
.venv/bin/python -m devtools.fixture_cli worker-status "$PROJECT" '<batch id>'
```

Use `python -m devtools.fixture_cli --help` for follow-up, cancellation and mock-response commands. The automated tests cover expired leases, retry idempotency, budget accounting and backups of in-progress work. [Integration test command](../README.md#developer-verification)

## Backup and restore

Export the fixture project with `python -m asterism export "$PROJECT" /path/to/backup.json`. Set `ASTERISM_DSN` to a second empty disposable database and `ASTERISM_ARTIFACTS` to an empty artifact directory. Run `python -m asterism migrate` followed by `python -m asterism import /path/to/backup.json`. Re-export and compare both bundles to verify the round trip. [Recorded persistence checks](../.plan/acceptance.md#first-persistence-slice-gate)
