import json
import os
import tempfile
import unittest
from copy import deepcopy
from datetime import date, datetime, timezone
from hashlib import file_digest, sha256
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

import asterism.bundle as bundle_module
from asterism.live.capture import CaptureGap
from asterism.live.backup import _check_task_input
from asterism.bundle import export_bundle, import_bundle
from asterism.live.contracts import (
    CapturedPage,
    Extraction,
    Investigation,
    Review,
    Scope,
    StartRun,
    Verdict,
)
from asterism.live.operations import Operations
from asterism.live.publication import (
    candidate_rows,
    decide,
    evidence,
    merge_entities,
    published,
    undo_merge,
)
from asterism.live import queue, restored_runs
from asterism.live.queue import claim
from asterism.live.repository import approval, cancel, create
from asterism.live.runner import work
from asterism.live.web import app_for
from asterism.store import ArtifactStore, DomainError, connect, migrate, revoke_source
from tests.archive_fixtures import historical_archive
from tests.workspace_client import workspace_client


OWNER = "live-backup-owner"
SOURCE = "https://press.example.org/production"
EXCERPT = "Orbit Studio said it plans to seek ₹120 crore for Lantern Film."
TEXT = f"Financing update\n{EXCERPT}"


class OfflineProviders:
    def search(self, provider, query, scope):
        return [SOURCE], {"input": 5}

    def complete(self, provider, prompt, payload, schema):
        if schema is Extraction:
            return Extraction(
                claims=[
                    {
                        "subject": {
                            "name": "Orbit Studio",
                            "kind": "organization",
                            "context": "Film producer",
                        },
                        "relationship": "plans financing for",
                        "object": {
                            "name": "Lantern Film",
                            "kind": "work",
                            "context": "Film production",
                        },
                        "statement": EXCERPT,
                        "attribution": "Orbit Studio",
                        "qualifiers": [{"name": "Target", "value": "₹120 crore"}],
                        "excerpt": EXCERPT,
                    }
                ]
            ), {"input": 10}
        if schema is Verdict:
            return Verdict(
                status="supported", reason="The statement matches the passage"
            ), {"input": 10}
        raise AssertionError("Unexpected provider call")


def offline_capture(url, scope):
    if url != SOURCE:
        raise AssertionError("Unexpected capture call")
    return CapturedPage(
        url=url,
        title="Production update",
        text=TEXT,
        published_on=date(2025, 3, 4),
        content_type="text/html",
        retrieved_at=datetime.now(timezone.utc),
        digest=sha256(TEXT.encode()).hexdigest(),
    )


def approved_run(conn, owner, *, max_calls=3):
    question = "What financing did Orbit Studio announce?"
    project = create(
        conn, owner, Investigation(title="Financing review", question=question)
    )["id"]
    return approval(
        conn,
        owner,
        project,
        StartRun(
            scope={
                "goal": question,
                "questions": [question],
                "queries": ["Orbit Studio financing"],
                "domains": ["example.org"],
                "date_from": "2025-03-01",
                "date_to": "2025-03-31",
            },
            roles={
                "planning": "openai",
                "discovery": "openai",
                "extraction": "openai",
                "verification": "openai",
            },
            request_id=uuid4(),
            question=question,
            max_calls=max_calls,
        ),
    )


class LiveBackupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        cls.restore_dsn = os.environ.get("ASTERISM_TEST_RESTORE_DSN")
        if not cls.dsn or not cls.restore_dsn:
            raise unittest.SkipTest("Set both PostgreSQL integration test DSNs")
        with (
            psycopg.connect(cls.dsn) as source,
            psycopg.connect(cls.restore_dsn) as restore,
        ):
            targets = {
                (conn.info.host, conn.info.port, conn.info.dbname)
                for conn in (source, restore)
            }
            if len(targets) != 2 or any(
                conn.info.server_version // 10_000 != 16 for conn in (source, restore)
            ):
                raise RuntimeError("Supply distinct PostgreSQL 16 test databases")
        for dsn in (cls.dsn, cls.restore_dsn):
            with connect(dsn) as conn:
                migrate(conn)

    def test_live_backup_preserves_approved_evidence_and_fences_out_of_scope_task(self):
        with tempfile.TemporaryDirectory(
            prefix="asterism-live-bundle-test-"
        ) as directory:
            root = Path(directory)
            original = root / "original.json"
            modified = root / "modified.json"
            regenerated = root / "regenerated.json"
            artifacts = ArtifactStore(root / "original-artifacts")
            restored_artifacts = ArtifactStore(root / "restored-artifacts")
            with connect(self.dsn) as conn:
                project = approved_run(conn, OWNER)["project_id"]
            work(
                self.dsn,
                artifacts,
                OWNER,
                OfflineProviders(),
                once=True,
                capture_page=offline_capture,
            )
            with connect(self.dsn) as conn:
                (candidate,) = candidate_rows(conn, project)
                decide(
                    conn,
                    artifacts,
                    OWNER,
                    project,
                    candidate["id"],
                    Review(decision="approve", reason="Exact anchored announcement"),
                )
                export_bundle(conn, artifacts, OWNER, project, original)
            bundle = historical_archive(original, 6)
            self.assertEqual(bundle["manifest"]["version"], 6)
            self.assertEqual(
                bundle["published_claim_revision_ids"], [str(candidate["id"])]
            )

            # Checksums do not give an altered backup approval for new discovery queries.
            discovery = next(
                row
                for row in bundle["private_records"]["live_task"]
                if row["kind"] == "discovery"
            )
            discovery["input"] = {"query": "Out-of-scope lead"}
            discovery["input_key"] = "out-of-scope lead"
            bundle["manifest"]["records_sha256"] = sha256(
                json.dumps(
                    bundle["private_records"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            modified.write_text(json.dumps(bundle), encoding="utf-8")
            with connect(self.restore_dsn) as conn:
                with self.assertRaisesRegex(
                    DomainError, "outside its approved queries"
                ):
                    import_bundle(conn, restored_artifacts, OWNER, modified)
                self.assertIsNone(
                    conn.execute(
                        "select id from project where id = %s", (project,)
                    ).fetchone()
                )
                imported = import_bundle(conn, restored_artifacts, OWNER, original)
                result = evidence(
                    conn, restored_artifacts, OWNER, project, candidate["id"]
                )
                export_bundle(conn, restored_artifacts, OWNER, project, regenerated)
            self.assertEqual(
                imported["published_claim_revision_ids"], [str(candidate["id"])]
            )
            self.assertEqual(result["quotation"], EXCERPT)
            self.assertEqual(result["locator"], SOURCE)
            self.assertEqual(result["source_published_on"], date(2025, 3, 4))
            self.assertEqual(result["start_offset"], len("Financing update\n"))
            self.assertEqual(regenerated.read_bytes(), original.read_bytes())

    def test_live_identity_backup_preserves_merges_reversals_and_exact_evidence(self):
        owner = OWNER + "-identity"
        alias_excerpt = "OS said it plans to seek ₹120 crore for Lantern Film."

        class AliasedProviders(OfflineProviders):
            def complete(self, provider, prompt, payload, schema):
                result, usage = super().complete(provider, prompt, payload, schema)
                if schema is Extraction:
                    (original,) = result.claims
                    alias = original.model_copy(
                        update={
                            "subject": original.subject.model_copy(
                                update={"name": "OS"}
                            ),
                            "statement": alias_excerpt,
                            "excerpt": alias_excerpt,
                        }
                    )
                    result = Extraction(claims=[original, alias])
                return result, usage

        def aliased_capture(url, scope):
            page = offline_capture(url, scope)
            text = f"{page.text}\n{alias_excerpt}"
            return page.model_copy(
                update={"text": text, "digest": sha256(text.encode()).hexdigest()}
            )

        def subjects(findings):
            return {
                item["claim_revision_id"]: item["subject"]["id"] for item in findings
            }

        def citation(item):
            return tuple(
                item[field]
                for field in (
                    "quotation",
                    "locator",
                    "snapshot_id",
                    "sha256",
                    "start_offset",
                    "end_offset",
                )
            )

        with tempfile.TemporaryDirectory(
            prefix="asterism-live-identity-test-"
        ) as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "source-artifacts")
            restored = ArtifactStore(root / "restored-artifacts")
            original_bundle = root / "source.json"
            bad_bundle = root / "modified.json"
            regenerated = root / "regenerated.json"
            with connect(self.dsn) as conn:
                project = approved_run(conn, owner, max_calls=4)["project_id"]
            work(
                self.dsn,
                artifacts,
                owner,
                AliasedProviders(),
                once=True,
                capture_page=aliased_capture,
            )

            with connect(self.dsn) as conn:
                for candidate in candidate_rows(conn, project):
                    decide(
                        conn,
                        artifacts,
                        owner,
                        project,
                        candidate["id"],
                        Review(decision="approve", reason="Verified exact text"),
                    )
                originals = published(conn, artifacts, project)
                entity_ids = {
                    item["subject"]["name"]: item["subject"]["id"] for item in originals
                }
                citations = {
                    claim_id: citation(
                        evidence(conn, artifacts, owner, project, claim_id)
                    )
                    for claim_id in subjects(originals)
                }
                source, target = entity_ids["OS"], entity_ids["Orbit Studio"]
                merge = merge_entities(
                    conn,
                    artifacts,
                    owner,
                    project,
                    source,
                    target,
                    "OS is the same studio",
                )
                reversal = undo_merge(
                    conn, owner, project, merge["id"], "Reopen review"
                )
                final_merge = merge_entities(
                    conn,
                    artifacts,
                    owner,
                    project,
                    source,
                    target,
                    "Confirmed identity",
                )
                export_bundle(conn, artifacts, owner, project, original_bundle)

            bundle = historical_archive(original_bundle, 7)
            self.assertEqual(bundle["manifest"]["version"], 7)
            self.assertEqual(
                len(bundle["private_records"]["live_identity_decision"]), 3
            )
            unknown = str(uuid4())
            for decision in bundle["private_records"]["live_identity_decision"]:
                decision["target_entity_id"] = unknown
            bundle["manifest"]["records_sha256"] = bundle_module._digest(
                bundle["private_records"]
            )
            bad_bundle.write_text(json.dumps(bundle), encoding="utf-8")

            merged = {claim_id: target for claim_id in subjects(originals)}
            with connect(self.restore_dsn) as conn:
                with self.assertRaises(DomainError):
                    import_bundle(conn, restored, owner, bad_bundle)
                self.assertIsNone(
                    conn.execute(
                        "select id from project where id = %s", (project,)
                    ).fetchone()
                )
                import_bundle(conn, restored, owner, original_bundle)
                self.assertEqual(subjects(published(conn, restored, project)), merged)
                self.assertEqual(
                    subjects(
                        published(conn, restored, project, revision=merge["sequence"])
                    ),
                    merged,
                )
                self.assertEqual(
                    subjects(
                        published(
                            conn, restored, project, revision=reversal["sequence"]
                        )
                    ),
                    subjects(originals),
                )
                self.assertEqual(
                    {
                        claim_id: citation(
                            evidence(conn, restored, owner, project, claim_id)
                        )
                        for claim_id in citations
                    },
                    citations,
                )
                export_bundle(conn, restored, owner, project, regenerated)
                undo_merge(
                    conn, owner, project, final_merge["id"], "Reverse after restore"
                )
                self.assertEqual(
                    subjects(published(conn, restored, project)), subjects(originals)
                )
            self.assertEqual(regenerated.read_bytes(), original_bundle.read_bytes())

    def test_restored_provider_lease_is_fenced_before_and_after_approval(self):
        with tempfile.TemporaryDirectory(
            prefix="asterism-live-lease-test-"
        ) as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            backup = root / "lease.json"
            owner = OWNER + "-lease"
            # Only the backup should retain this deliberately interrupted run.
            with connect(self.dsn) as conn, conn.transaction(force_rollback=True):
                run = approved_run(conn, owner)
                (task,) = claim(conn, owner, run, "discovery")
                export_bundle(conn, artifacts, owner, run["project_id"], backup)
            with connect(self.restore_dsn) as conn:
                import_bundle(conn, artifacts, owner, backup)
                active = conn.execute(
                    "select lease, status from live_task where id = %s", (task["id"],)
                ).fetchone()
            self.assertEqual(active, {"lease": task["lease"], "status": "running"})

            providers = Mock()
            work(self.restore_dsn, artifacts, owner, providers, once=True)
            self.assertEqual(providers.mock_calls, [])
            with connect(self.restore_dsn) as conn:
                self.assertIsNone(queue.open_run(conn, owner, run["id"]))
                self.assertFalse(queue.owns_lease(conn, owner, run, task))
                with self.assertRaises(queue.LeaseLost):
                    queue.reserve_request(conn, owner, run, task)
                (plan,) = restored_runs.pending(conn, owner, run["project_id"])["runs"]
                self.assertEqual(plan["budget"]["used_calls"], 1)
                self.assertEqual(plan["tasks"][0]["status"], "running")
                restored_runs.approve(
                    conn,
                    owner,
                    run["project_id"],
                    run["id"],
                    plan["review_token"],
                    Mock(),
                )
                self.assertFalse(queue.owns_lease(conn, owner, run, task))
            work(self.restore_dsn, artifacts, owner, providers, once=True)
            self.assertEqual(providers.mock_calls, [])
            with connect(self.restore_dsn) as conn:
                attempts = conn.execute(
                    "select lease, status, provider from live_attempt where task_id = %s",
                    (task["id"],),
                ).fetchall()
                restored = conn.execute(
                    "select status from live_run where id = %s", (run["id"],)
                ).fetchone()
            self.assertEqual(
                attempts,
                [{"lease": task["lease"], "status": "uncertain", "provider": "openai"}],
            )
            self.assertEqual(restored["status"], "partial")

    def test_queued_legacy_restore_needs_new_local_approval_at_each_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            archive = root / "queued.json"
            reexport = root / "resumed.json"
            owner = f"queued-restore-{uuid4()}"
            with connect(self.dsn) as conn, conn.transaction(force_rollback=True):
                run = approved_run(conn, owner)
                project, run_id = run["project_id"], run["id"]
                export_bundle(conn, artifacts, owner, project, archive)
            historical_archive(archive, 6)
            with connect(self.restore_dsn) as conn:
                import_bundle(conn, artifacts, owner, archive)
            guard = Mock()
            work(
                self.restore_dsn, artifacts, owner, guard, once=True, capture_page=guard
            )
            self.assertEqual(guard.mock_calls, [])
            app = app_for(self.restore_dsn, artifacts, owner, guard)
            with workspace_client(app, base_url="http://127.0.0.1") as client:
                path = f"/api/live/{project}/restored-runs"
                workspace = client.get(f"/api/live/{project}/workspace").json()
                self.assertTrue(workspace["runs"][0]["restore_approval_required"])
                (plan,) = client.get(path).json()["runs"]
                guard.validate.side_effect = DomainError(
                    "Selected provider is unavailable"
                )
                failed = client.post(
                    f"{path}/{run_id}/approve",
                    json={"review_token": plan["review_token"]},
                )
                self.assertGreaterEqual(failed.status_code, 400)
                self.assertEqual(client.get(path).json()["runs"], [plan])
            with connect(self.restore_dsn) as conn:
                self.assertEqual(queue.claim(conn, owner, run, "discovery"), [])
                self.assertFalse(
                    queue.advance(conn, owner, run, "discovery")["progressed"]
                )
                (plan,) = restored_runs.pending(conn, owner, project)["runs"]
                self.assertEqual(
                    plan["tasks"],
                    [
                        {
                            "phase": "discovery",
                            "status": "queued",
                            "input": {"query": "Orbit Studio financing"},
                            "label": "Orbit Studio financing",
                        }
                    ],
                )
                self.assertEqual(plan["budget"]["used_calls"], 0)
                with self.assertRaises(DomainError):
                    restored_runs.approve(
                        conn,
                        "someone else",
                        project,
                        run_id,
                        plan["review_token"],
                        Mock(),
                    )
                with self.assertRaises(DomainError):
                    restored_runs.approve(
                        conn, owner, project, run_id, "0" * 64, Mock()
                    )
                self.assertIsNone(queue.open_run(conn, owner, run_id))
                approved = restored_runs.approve(
                    conn, owner, project, run_id, plan["review_token"], Mock()
                )
                self.assertEqual(
                    restored_runs.approve(
                        conn, owner, project, run_id, plan["review_token"], Mock()
                    ),
                    approved,
                )
                self.assertEqual(
                    restored_runs.pending(conn, owner, project)["runs"], []
                )
                export_bundle(conn, artifacts, owner, project, reexport)
            # Re-exported history carries no authority into a second installation.
            with connect(self.dsn) as conn:
                import_bundle(conn, artifacts, owner, reexport)
                self.assertIsNone(queue.open_run(conn, owner, run_id))
                with self.assertRaises(DomainError):
                    restored_runs.approve(
                        conn, owner, project, run_id, plan["review_token"], Mock()
                    )
                (second,) = restored_runs.pending(conn, owner, project)["runs"]
                cancel(conn, owner, project, run_id)
                self.assertEqual(
                    restored_runs.pending(conn, owner, project)["runs"], []
                )
                with self.assertRaises(DomainError):
                    restored_runs.approve(
                        conn, owner, project, run_id, second["review_token"], Mock()
                    )
            work(
                self.restore_dsn,
                artifacts,
                owner,
                OfflineProviders(),
                once=True,
                capture_page=offline_capture,
            )
            with connect(self.restore_dsn) as conn:
                (candidate,) = candidate_rows(conn, project)
                self.assertEqual(candidate["quotation"], EXCERPT)
                self.assertEqual(candidate["verdict"], "supported")

    def test_restored_review_redacts_withdrawn_inputs_and_rejects_its_stale_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            archive = root / "verify.json"
            owner = f"restored-verification-{uuid4()}"
            with connect(self.dsn) as conn:
                run = approved_run(conn, owner)
            project, run_id = run["project_id"], run["id"]
            operations = Operations(
                self.dsn, artifacts, owner, OfflineProviders(), offline_capture
            )
            for phase in ("discovery", "capture", "extraction"):
                with connect(self.dsn) as conn:
                    active = queue.open_run(conn, owner, run_id)
                    (task,) = queue.claim(conn, owner, active, phase)
                operations.execute(active, task)
                with connect(self.dsn) as conn:
                    queue.advance(conn, owner, active, phase)

            with connect(self.dsn) as conn:
                export_bundle(conn, artifacts, owner, project, archive)
                cancel(conn, owner, project, run_id)
            with connect(self.restore_dsn) as conn:
                import_bundle(conn, artifacts, owner, archive)
                (plan,) = restored_runs.pending(conn, owner, project)["runs"]
                (verification,) = plan["tasks"]
                self.assertEqual(verification["phase"], "verification")
                self.assertEqual(verification["label"], EXCERPT)
                (candidate,) = candidate_rows(conn, project)
                revoke_source(conn, owner, project, candidate["snapshot_id"])
                (revised,) = restored_runs.pending(conn, owner, project)["runs"]
                self.assertEqual(revised["tasks"][0]["label"], "Evidence unavailable")
                self.assertEqual(revised["tasks"][0]["input"], {})
                with self.assertRaisesRegex(DomainError, "current plan"):
                    restored_runs.approve(
                        conn, owner, project, run_id, plan["review_token"], Mock()
                    )
                self.assertIsNone(queue.open_run(conn, owner, run_id))

    def test_multiple_large_originals_round_trip_without_one_inline_artifact_map(self):
        class ThreeLeads(OfflineProviders):
            def search(self, provider, query, scope):
                return [f"{SOURCE}/{i}" for i in range(3)], {}

        def pdf(url, scope):
            original = b"%PDF-1.4\n" + url[-1:].encode() * (13 * 1024 * 1024)
            return offline_capture(SOURCE, scope).model_copy(
                update={
                    "url": url,
                    "content_type": "text/plain",
                    "raw_bytes": original,
                    "pdf_evidence": {
                        "original_sha256": sha256(original).hexdigest(),
                        "original_bytes": len(original),
                        "original_content_type": "application/pdf",
                        "pages_reviewed": 1,
                        "captured_pages": [1],
                        "pages_with_operator_name": [],
                        "extractor": "Fixture decoder",
                        "text_scope": "One page",
                    },
                }
            )

        owner = f"large-originals-{uuid4()}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, restored = (
                ArtifactStore(root / "source"),
                ArtifactStore(root / "restore"),
            )
            archive = root / "large.asterism"
            with connect(self.dsn) as conn:
                project = approved_run(conn, owner, max_calls=10)["project_id"]
            work(self.dsn, source, owner, ThreeLeads(), once=True, capture_page=pdf)
            with connect(self.dsn) as conn:
                export_bundle(conn, source, owner, project, archive)
            with archive.open("rb") as handle:
                self.assertEqual(
                    handle.read(len(bundle_module.MAGIC)), bundle_module.MAGIC
                )
            # Byte corruption is rejected before anything reaches the destination.
            with archive.open("r+b") as handle:
                handle.seek(-1, 2)
                last = handle.read(1)
                handle.seek(-1, 2)
                handle.write(bytes([last[0] ^ 1]))
            with connect(self.restore_dsn) as conn:
                with self.assertRaisesRegex(DomainError, "checksum mismatch"):
                    import_bundle(conn, restored, owner, archive)
                self.assertFalse(restored.root.exists())
            with archive.open("r+b") as handle:
                handle.seek(-1, 2)
                handle.write(last)
            with connect(self.restore_dsn) as conn:
                import_bundle(conn, restored, owner, archive)
                regenerated = root / "regenerated.asterism"
                export_bundle(conn, restored, owner, project, regenerated)
            with archive.open("rb") as a, regenerated.open("rb") as b:
                self.assertEqual(
                    file_digest(a, "sha256").digest(), file_digest(b, "sha256").digest()
                )
            self.assertEqual(
                sorted(p.name for p in restored.root.iterdir()),
                sorted(p.name for p in source.root.iterdir()),
            )

    def test_pre_policy_history_can_restore_more_than_25_captures(self):
        owner = f"legacy-network-{uuid4()}"
        question = "Which records are available?"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "legacy.json"
            artifacts = ArtifactStore(root / "captured")
            with connect(self.dsn) as conn:
                project_id = create(
                    conn, owner, Investigation(title=question, question=question)
                )["id"]
                approval(
                    conn,
                    owner,
                    project_id,
                    StartRun(
                        scope={
                            "goal": question,
                            "questions": [question],
                            "queries": [f"group {n}" for n in range(6)],
                        },
                        roles=dict.fromkeys(
                            ("planning", "discovery", "extraction", "verification"),
                            "openai",
                        ),
                        request_id=uuid4(),
                        question=question,
                        max_network_requests=30,
                    ),
                )
            providers = Mock()
            providers.search.side_effect = lambda role, query, scope: (
                [f"https://example.org/{query[-1]}/{n}" for n in range(5)],
                {},
            )
            capture = Mock(
                side_effect=CaptureGap("http_unavailable", "Missing registry record")
            )
            work(self.dsn, artifacts, owner, providers, once=True, capture_page=capture)
            self.assertEqual(capture.call_count, 30)
            with connect(self.dsn) as conn:
                export_bundle(conn, artifacts, owner, project_id, archive)
            historical_archive(archive, 6)
            with connect(self.restore_dsn) as conn:
                restored = ArtifactStore(root / "restored")
                import_bundle(conn, restored, owner, archive)
                regenerated = root / "reexport.json"
                export_bundle(conn, restored, owner, project_id, regenerated)
            self.assertEqual(regenerated.read_bytes(), archive.read_bytes())

    def test_direct_follow_up_archive_keeps_the_exact_approved_url(self):
        scope = Scope.model_validate(
            {
                "goal": "Read the filing",
                "questions": ["What changed?"],
                "queries": [],
                "direct_url": SOURCE,
                "domains": ["example.org"],
            },
            context={"direct_capture": True},
        )

        def capture_task(url):
            return {"kind": "capture", "input": {"url": url}, "input_key": url}

        _check_task_input(capture_task(SOURCE), scope, {}, {})
        with self.assertRaisesRegex(DomainError, "differs from its approved URL"):
            _check_task_input(capture_task(SOURCE + "-other"), scope, {}, {})

    def test_pdf_backup_keeps_only_linked_original_and_uses_its_bounded_envelope(self):
        owner = OWNER + "-pdf"
        with tempfile.TemporaryDirectory(prefix="asterism-live-pdf-test-") as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            restored = ArtifactStore(root / "restored")
            original = b"%PDF-1.4\n%" + (b"x" * 3000) + b"\n%%EOF\n"
            digest = artifacts.put(original)
            with connect(self.dsn) as conn:
                project = approved_run(conn, owner)["project_id"]

            def pdf_text(url, scope):
                return offline_capture(url, scope).model_copy(
                    update={"content_type": "text/plain"}
                )

            work(
                self.dsn,
                artifacts,
                owner,
                OfflineProviders(),
                once=True,
                capture_page=pdf_text,
            )
            text_bundle = root / "text.json"
            pdf_bundle = root / "pdf.json"
            inflated_text = root / "inflated-text.json"
            with connect(self.dsn) as conn:
                export_bundle(conn, artifacts, owner, project, text_bundle)
                historical_archive(text_bundle, 6)
                text_bytes = text_bundle.read_bytes()
                self.assertNotIn(digest, json.loads(text_bytes)["artifacts"])
                conn.execute(
                    """update live_task set result = jsonb_set(result, '{pdf_evidence}', %s)
                       where project_id = %s and kind = 'capture' and status = 'succeeded'""",
                    (
                        Jsonb(
                            {
                                "original_sha256": digest,
                                "original_bytes": len(original),
                                "original_content_type": "application/pdf",
                                "pages_reviewed": 2,
                                "captured_pages": [1],
                                "pages_with_operator_name": [1, 2],
                                "extractor": "Offline test extractor",
                                "text_scope": "One page",
                            }
                        ),
                        project,
                    ),
                )
                with patch.object(bundle_module, "MAX_BUNDLE_BYTES", len(text_bytes)):
                    export_bundle(conn, artifacts, owner, project, pdf_bundle)

            historical_archive(pdf_bundle, 6)
            payload = pdf_bundle.read_bytes()
            self.assertGreater(len(payload), len(text_bytes))
            pdf = json.loads(payload)
            self.assertEqual(pdf["manifest"]["version"], 6)
            self.assertIn(digest, pdf["manifest"]["artifact_sha256"])
            missing = deepcopy(pdf)
            missing["manifest"]["artifact_sha256"].remove(digest)
            del missing["artifacts"][digest]
            missing_file = root / "missing.json"
            missing_file.write_text(json.dumps(missing), encoding="utf-8")
            inflated_text.write_bytes(text_bytes + b" ")

            wrong_size = deepcopy(pdf)
            capture = next(
                row
                for row in wrong_size["private_records"]["live_task"]
                if row["kind"] == "capture"
            )
            capture["result"]["pdf_evidence"]["original_bytes"] -= 1
            wrong_size["manifest"]["records_sha256"] = bundle_module._digest(
                wrong_size["private_records"]
            )
            wrong_size_file = root / "wrong-size.json"
            wrong_size_file.write_text(json.dumps(wrong_size), encoding="utf-8")
            with (
                connect(self.restore_dsn) as conn,
                patch.object(bundle_module, "MAX_BUNDLE_BYTES", len(text_bytes)),
            ):
                for invalid, reason in (
                    (inflated_text, "exceeds the size limit"),
                    (missing_file, "Bundle artifacts do not match"),
                    (
                        wrong_size_file,
                        "Original PDF does not match its recorded format or size",
                    ),
                ):
                    with self.subTest(bundle=invalid.name):
                        with self.assertRaisesRegex(DomainError, reason):
                            import_bundle(conn, restored, owner, invalid)
                import_bundle(conn, restored, owner, pdf_bundle)
                regenerated = root / "regenerated.json"
                export_bundle(conn, restored, owner, project, regenerated)
            self.assertEqual(restored.read(digest), original)
            self.assertEqual(regenerated.read_bytes(), payload)

    def test_v10_bundle_requires_v10_coverage_records(self):
        owner = f"v10-minimal-{uuid4()}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "base.json"
            inflated = root / "inflated-v10.json"
            artifacts = ArtifactStore(root / "captured")
            restored = ArtifactStore(root / "restored")
            with connect(self.dsn) as conn, conn.transaction(force_rollback=True):
                project = approved_run(conn, owner)["project_id"]
                export_bundle(conn, artifacts, owner, project, archive)
            v9 = historical_archive(archive, 9)
            v10 = deepcopy(v9)
            v10["private_records"]["live_candidate_question"] = []
            v10["manifest"]["version"] = 10
            v10["manifest"]["records_sha256"] = bundle_module._digest(
                v10["private_records"]
            )
            inflated.write_text(json.dumps(v10), encoding="utf-8")
            with connect(self.restore_dsn) as conn:
                with self.assertRaisesRegex(
                    DomainError, "Coverage bundle must contain"
                ):
                    import_bundle(conn, restored, owner, inflated)


if __name__ == "__main__":
    unittest.main()
