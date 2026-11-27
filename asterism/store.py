"""PostgreSQL transactions, project access, and content-addressed source storage."""

import os
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

MIGRATIONS = (
    "001_foundation.sql",
    "002_local_text_review.sql",
    "003_provenance.sql",
    "004_worker_queue.sql",
    "005_expansion.sql",
    "006_recovery_events.sql",
    "007_saved_investigations.sql",
    "008_live_research.sql",
    "009_live_identity.sql",
    "010_live_evidence_spans.sql",
    "011_deep_research_r2_r3.sql",
    "012_live_question_evidence.sql",
    "013_live_restore_approval.sql",
)


class DomainError(ValueError):
    """An operation failed a foundation contract."""


class ProjectUnavailable(DomainError):
    """A project is missing, deleted, or outside the operator's ownership."""


class ArtifactStore:
    def __init__(self, root: Path):
        self.root = root

    def read(self, digest: str) -> bytes:
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise DomainError("Invalid artifact digest")
        try:
            payload = (self.root / digest).read_bytes()
        except OSError as exc:
            raise DomainError(f"Artifact unavailable: {digest}") from exc
        if sha256(payload).hexdigest() != digest:
            raise DomainError(f"Artifact checksum mismatch: {digest}")
        return payload

    def put(self, payload: bytes) -> str:
        digest = sha256(payload).hexdigest()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        destination = self.root / digest
        with NamedTemporaryFile(dir=self.root, delete=False) as pending:
            temporary_path = Path(pending.name)
            try:
                pending.write(payload)
                pending.flush()
                os.fsync(pending.fileno())
                try:
                    os.link(temporary_path, destination)
                except FileExistsError:
                    self.read(digest)
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                temporary_path.unlink()
        return digest


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(
        dsn,
        row_factory=dict_row,
        options="-c search_path=asterism,pg_catalog -c timezone=UTC",
    )


def require_local_database(dsn: str) -> None:
    options = conninfo_to_dict(dsn)
    if options.get("service") or os.environ.get("PGSERVICE"):
        raise DomainError("Pass direct local PostgreSQL connection settings")
    hosts = options.get("host", os.environ.get("PGHOST", "")).split(",")
    addresses = options.get("hostaddr", os.environ.get("PGHOSTADDR", "")).split(",")
    loopback = {"127.0.0.1", "::1"}
    if any(
        host and host not in loopback | {"localhost"} and not host.startswith("/")
        for host in hosts
    ):
        raise DomainError("This workspace requires a local PostgreSQL host")
    if any(address and address not in loopback for address in addresses):
        raise DomainError("This workspace requires a local PostgreSQL address")


def migrate(conn: psycopg.Connection) -> dict:
    migration_dir = Path(__file__).resolve().parent.parent / "migrations"
    supported_versions = tuple(range(1, len(MIGRATIONS) + 1))
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(715120012)")
        conn.execute("create schema if not exists asterism")
        conn.execute(
            """create table if not exists asterism.schema_migration (
                version integer primary key, applied_at timestamptz not null default now()
            )"""
        )
        applied_versions = tuple(
            row["version"]
            for row in conn.execute(
                "select version from asterism.schema_migration order by version"
            )
        )
        if applied_versions != supported_versions[: len(applied_versions)]:
            raise DomainError("Unsupported database schema version")

        pending_versions = supported_versions[len(applied_versions) :]
        for version in pending_versions:
            migration = migration_dir / MIGRATIONS[version - 1]
            conn.execute(migration.read_text(encoding="utf-8"))
            conn.execute(
                "insert into asterism.schema_migration (version) values (%s)",
                (version,),
            )
    return {"schema_version": supported_versions[-1], "applied": bool(pending_versions)}


def require_project(
    conn, owner: str, project_id: UUID, *, lock: Literal["read", "write"] | None = None
) -> dict:
    query = "select * from project where id = %s and owner = %s"
    if lock == "write":
        query += " for update"
    elif lock == "read":
        query += " for share"
    project = conn.execute(query, (project_id, owner)).fetchone()
    # Use a fresh read after obtaining the lock, since a deletion may have held it.
    if (
        project is None
        or conn.execute(
            "select 1 from saved_investigation where project_id = %s and deleted_at is not null",
            (project_id,),
        ).fetchone()
    ):
        raise ProjectUnavailable("Project not found or access denied")
    return project


def audit(
    conn, project_id: UUID, event_type: str, *, claim=None, snapshot=None
) -> None:
    conn.execute(
        """insert into audit_event (project_id, id, event_type, claim_revision_id, snapshot_id)
        values (%s, %s, %s, %s, %s)""",
        (project_id, uuid4(), event_type, claim, snapshot),
    )


def create_project(conn, owner: str, title: str) -> dict:
    if not title.strip() or not owner.strip():
        raise DomainError("A project requires a title and an owner")
    project_id = uuid4()
    conn.execute(
        "insert into project (id, owner, title) values (%s, %s, %s)",
        (project_id, owner, title.strip()),
    )
    audit(conn, project_id, "project_created")
    return {"project_id": project_id}


def delete_investigation(conn, owner: str, project_id: UUID) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        conn.execute(
            """insert into saved_investigation (project_id, deleted_at)
               values (%s, statement_timestamp()) on conflict (project_id) do update
               set deleted_at = excluded.deleted_at""",
            (project_id,),
        )
        audit(conn, project_id, "investigation_deleted")
    return {"id": project_id}


def approve_scope(conn, owner: str, project_id: UUID) -> dict:
    require_project(conn, owner, project_id, lock="write")
    scope_id = uuid4()
    scope = conn.execute(
        """insert into scope (project_id, id, version)
        select %s, %s, coalesce(max(version), 0) + 1 from scope where project_id = %s
        returning version""",
        (project_id, scope_id, project_id),
    ).fetchone()
    audit(conn, project_id, "scope_approved")
    return {"scope_id": scope_id, "version": scope["version"]}


def approved_scope(conn, project_id: UUID) -> UUID:
    scope = conn.execute(
        "select id from scope where project_id = %s order by version desc limit 1",
        (project_id,),
    ).fetchone()
    if scope is None:
        raise DomainError(
            "Approve the fixture scope before processing an investigation"
        )
    return scope["id"]


def revoke_source(conn, owner: str, project_id: UUID, snapshot_id: UUID) -> dict:
    require_project(conn, owner, project_id, lock="write")
    record = conn.execute(
        """update source_access set allowed = false
        where project_id = %s and snapshot_id = %s and allowed returning snapshot_id""",
        (project_id, snapshot_id),
    ).fetchone()
    if record:
        audit(conn, project_id, "source_access_revoked", snapshot=snapshot_id)
    elif not conn.execute(
        "select 1 from source_access where project_id = %s and snapshot_id = %s",
        (project_id, snapshot_id),
    ).fetchone():
        raise DomainError("Source snapshot not found or access denied")
    return {"snapshot_id": snapshot_id, "allowed": False}
