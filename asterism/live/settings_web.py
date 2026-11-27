"""Loopback routes for configuring providers and checking workspace health."""

from fastapi import APIRouter
from psycopg import Error as DatabaseError

from ..store import DomainError, connect
from .provider_health import can_test, check_api_model
from .provider_settings import APISettings, require_api_provider


def lock_settings(conn):
    # Approving work and editing its provider settings use the same lock.
    conn.execute("select pg_advisory_xact_lock(92112009)")


def _check_idle(conn, provider):
    active = conn.execute(
        """select 1 from live_dispatchable_run r
           join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
           where r.status in ('queued', 'running')
             and %s in (select value from jsonb_each_text(s.roles))
           limit 1""",
        (provider,),
    ).fetchone()
    if active:
        raise DomainError(
            "Finish or cancel research using this provider before changing its settings"
        )


def settings_routes(dsn, providers, store, worker_status):
    router = APIRouter(prefix="/api/live/settings")

    @router.get("")
    def settings():
        try:
            with connect(dsn) as conn:
                conn.execute("select 1")
            database_ready = True
        except DatabaseError:
            database_ready = False
        return {
            "providers": providers.settings_view(),
            "workspace": {"database_ready": database_ready, "worker": worker_status()},
        }

    @router.put("/{provider}")
    def save(provider: str, fields: APISettings):
        require_api_provider(provider)
        with connect(dsn) as conn:
            lock_settings(conn)
            _check_idle(conn, provider)
            store.save(provider, fields)
        return settings()

    @router.delete("/{provider}")
    def clear(provider: str):
        require_api_provider(provider)
        with connect(dsn) as conn:
            lock_settings(conn)
            _check_idle(conn, provider)
            store.clear(provider)
        return settings()

    @router.post("/{provider}/test")
    def test_api(provider: str):
        if not can_test(provider):
            raise DomainError("This provider has local readiness checks")
        key, model = providers.api_credentials(provider)
        return check_api_model(provider, key, model)

    return router
