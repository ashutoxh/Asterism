"""Start the private workspace and its separate research process."""

import socket
from contextlib import asynccontextmanager, contextmanager, nullcontext
from multiprocessing import get_context

import uvicorn

from ..store import connect, require_local_database
from .provider_settings import ProviderSettings
from .providers import Providers
from .runner import work
from .web import app_for
from .workspace_access import announce_workspace


def _run_worker(dsn, artifacts, owner):
    work(dsn, artifacts, owner, Providers(settings=ProviderSettings(artifacts.root)))


@contextmanager
def _worker_process(app, dsn, artifacts, owner):
    worker = get_context("spawn").Process(
        target=_run_worker, args=(dsn, artifacts, owner), name="asterism-research"
    )
    worker.start()
    app.state.research_worker = worker
    try:
        yield
    finally:
        if worker.is_alive():
            worker.terminate()
        worker.join(timeout=3)
        if worker.is_alive():
            worker.kill()
            worker.join()
        app.state.research_worker = None
        worker.close()


def serve(dsn, artifacts, owner, port, *, external_runner=False):
    require_local_database(dsn)
    with connect(dsn) as conn:
        conn.execute("select 1 from live_run limit 0")
        conn.execute("select 1 from live_restore_approval limit 0")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"

        @asynccontextmanager
        async def lifespan(app):
            worker = (
                nullcontext()
                if external_runner
                else _worker_process(app, dsn, artifacts, owner)
            )
            with worker, announce_workspace(address, app.state.workspace_token):
                yield

        settings = ProviderSettings(artifacts.root)
        app = app_for(
            dsn,
            artifacts,
            owner,
            Providers(settings=settings),
            lifespan=lifespan,
            settings=settings,
        )
        config = uvicorn.Config(app, proxy_headers=False, access_log=False)
        uvicorn.Server(config).run(sockets=[listener])
