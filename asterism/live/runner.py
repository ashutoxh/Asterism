"""LangGraph coordinates bounded batches from the PostgreSQL live task queue."""

import logging
from concurrent.futures import ThreadPoolExecutor
from time import sleep

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg import OperationalError
from typing_extensions import TypedDict

from ..store import connect, require_local_database
from . import queue
from .operations import Operations
from .repository import ACTIVE_RUNS, PHASES


class WorkflowState(TypedDict, total=False):
    run_id: str
    phase: str
    progressed: bool


class Runner:
    def __init__(self, operations, checkpointer):
        self.ops = operations
        graph = StateGraph(WorkflowState)
        graph.add_node("load", self.load)
        graph.add_edge(START, "load")
        for phase in PHASES:
            graph.add_node(phase, self.batch)
            graph.add_edge(phase, END)
        graph.add_conditional_edges(
            "load",
            lambda state: state["phase"],
            {**{p: p for p in PHASES}, "done": END},
        )
        self.graph = graph.compile(checkpointer=checkpointer)

    def load(self, state):
        with connect(self.ops.dsn) as conn:
            run = queue.open_run(conn, self.ops.owner, state["run_id"])
        active = run and run["status"] in ACTIVE_RUNS
        return {"phase": run["phase"] if active else "done", "progressed": False}

    def batch(self, state):
        phase = state["phase"]
        with connect(self.ops.dsn) as conn:
            run = queue.open_run(conn, self.ops.owner, state["run_id"])
            if not run:
                return {"progressed": False}
            tasks = queue.claim(conn, self.ops.owner, run, phase)
        if tasks:
            with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                futures = [pool.submit(self.ops.execute, run, task) for task in tasks]
                for future in futures:
                    future.result()
        with connect(self.ops.dsn) as conn:
            result = queue.advance(conn, self.ops.owner, run, phase)
        return {"progressed": bool(tasks) or result["progressed"]}

    def tick(self):
        with connect(self.ops.dsn) as conn:
            runs = conn.execute(
                """select r.id from live_dispatchable_run r join project p on p.id = r.project_id
                   left join saved_investigation i on i.project_id = p.id
                   where p.owner = %s and i.deleted_at is null and r.status = any(%s)
                   order by r.created_at, r.id""",
                (self.ops.owner, list(ACTIVE_RUNS)),
            ).fetchall()
        progressed = False
        for run in runs:
            run_id = str(run["id"])
            with connect(self.ops.dsn) as lock:
                lock.autocommit = True
                acquired = lock.execute(
                    "select pg_try_advisory_lock(hashtextextended(%s, 92112)) as acquired",
                    (run_id,),
                ).fetchone()["acquired"]
                if acquired:
                    result = self.graph.invoke(
                        {"run_id": run_id}, {"configurable": {"thread_id": run_id}}
                    )
                    progressed = result["progressed"] or progressed
        return progressed


def work(dsn, artifacts, owner, providers, *, once=False, capture_page=None):
    require_local_database(dsn)
    kwargs = {"capture_page": capture_page} if capture_page is not None else {}
    operations = Operations(dsn, artifacts, owner, providers, **kwargs)
    logger = logging.getLogger(__name__)
    while True:
        try:
            with connect(dsn) as conn:
                conn.autocommit = True
                conn.execute("select pg_advisory_lock(92112008)")
                try:
                    saver = PostgresSaver(conn)
                    saver.setup()
                finally:
                    conn.execute("select pg_advisory_unlock(92112008)")
                runner = Runner(operations, saver)
                while True:
                    if not runner.tick():
                        if once:
                            return
                        sleep(0.75)
        except OperationalError:
            if once:
                raise
            logger.warning(
                "Local PostgreSQL is unavailable. The worker will reconnect."
            )
            sleep(2)
