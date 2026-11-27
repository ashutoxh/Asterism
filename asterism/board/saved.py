"""Saved synthetic investigations for the developer board harness."""

from pathlib import Path
from uuid import UUID

from ..evidence.capture import DEMO_MANIFEST
from ..store import (
    DomainError,
    ProjectUnavailable,
    create_project,
    require_project,
)

BOARD_FIXTURES = {
    "announcement": DEMO_MANIFEST,
    "dense": Path(__file__).resolve().with_name("fixtures") / "dense-announcement.json",
}


def require_console(conn, owner: str, original_id: UUID) -> None:
    """A deleted startup project can still identify its owner's console."""
    if (
        conn.execute(
            """select 1 from project p where p.id = %s and p.owner = %s
               and not exists (select 1 from live_investigation l where l.project_id = p.id)""",
            (original_id, owner),
        ).fetchone()
        is None
    ):
        raise ProjectUnavailable("Project not found or access denied")


def default_investigation(conn, owner: str, original_id: UUID) -> UUID:
    row = conn.execute(
        """select p.id from project p left join saved_investigation i on i.project_id = p.id
           where p.owner = %s and i.deleted_at is null
                 and not exists (select 1 from live_investigation l where l.project_id = p.id)
           order by (p.id = %s) desc, p.created_at desc, p.id desc limit 1""",
        (owner, original_id),
    ).fetchone()
    if row is None:
        raise ProjectUnavailable("No saved investigations are available")
    return row["id"]


def list_investigations(
    conn, owner: str, original_id: UUID, original_manifest: Path
) -> dict:
    original_fixture = next(
        (name for name, path in BOARD_FIXTURES.items() if path == original_manifest),
        "announcement",
    )
    investigations = conn.execute(
        """select p.id, p.title, p.created_at, i.fixture, coalesce(i.query, '') as query
           from project p left join saved_investigation i on i.project_id = p.id
           where p.owner = %s and i.deleted_at is null
                 and not exists (select 1 from live_investigation l where l.project_id = p.id) order by p.created_at desc, p.id desc""",
        (owner,),
    ).fetchall()
    default_id = investigations[0]["id"] if investigations else None
    for row in investigations:
        if row["id"] == original_id:
            default_id = original_id
            row["fixture"] = row["fixture"] or original_fixture
        else:
            row["fixture"] = row["fixture"] or "announcement"
    return {
        "investigations": investigations,
        "default_id": default_id,
        "live_available": False,
    }


def _text(value, field: str, *, allow_empty: bool) -> str:
    if isinstance(value, str):
        value = value.strip()
        if (value or allow_empty) and len(value) <= 160 and "\x00" not in value:
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise DomainError(f"Enter a valid {field}") from exc
            return value
    raise DomainError(f"Enter a {field} of up to 160 characters")


def create_investigation(conn, owner: str, fields: dict) -> dict:
    if fields.keys() not in ({"title", "fixture"}, {"title", "fixture", "query"}):
        raise DomainError("Supply an investigation title, fixture and optional query")
    fixture = fields["fixture"]
    if not isinstance(fixture, str) or fixture not in BOARD_FIXTURES:
        raise DomainError("Choose the announcement or dense fixture")
    title = _text(fields["title"], "title", allow_empty=False)
    query = _text(fields.get("query", ""), "query", allow_empty=True)

    with conn.transaction():
        project_id = create_project(conn, owner, title)["project_id"]
        return conn.execute(
            """with saved as (
                   insert into saved_investigation (project_id, fixture, query)
                   values (%s, %s, %s) returning project_id, fixture, query
               )
               select p.id, p.title, p.created_at, saved.fixture, saved.query
               from saved join project p on p.id = saved.project_id""",
            (project_id, fixture, query),
        ).fetchone()


def require_fixture_project(conn, owner: str, project_id: UUID) -> None:
    require_project(conn, owner, project_id)
    if conn.execute(
        "select 1 from live_investigation where project_id = %s", (project_id,)
    ).fetchone():
        raise ProjectUnavailable("Fixture investigation not found or access denied")


def investigation_manifest(
    conn, owner: str, project_id: UUID, original_id: UUID, original_manifest: Path
) -> Path:
    """Hold the project lock through a run so deletion cannot race fixture selection."""
    require_project(conn, owner, project_id, lock="write")
    row = conn.execute(
        "select fixture from saved_investigation where project_id = %s", (project_id,)
    ).fetchone()
    if row is not None and row["fixture"] is not None:
        return BOARD_FIXTURES[row["fixture"]]
    return (
        original_manifest
        if project_id == original_id
        else BOARD_FIXTURES["announcement"]
    )
