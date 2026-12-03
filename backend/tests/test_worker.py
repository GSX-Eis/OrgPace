import asyncio
import importlib
import sys
import types

import procrastinate
import pytest
from sqlalchemy import Engine, inspect, text
from sqlmodel import Session

from app.core.db import engine
from app.worker.app import app
from app.worker.tasks import ping, retry_stalled_jobs
from tests.utils.migrations import migrate


def recover_stalled_jobs() -> None:
    async def run() -> None:
        async with app.open_async():
            # Keep manual recovery independent of the cron job queued by workers.
            await retry_stalled_jobs.configure(
                queue="recovery", queueing_lock="test_recovery"
            ).defer_async(timestamp=0)
            await asyncio.wait_for(
                app.run_worker_async(wait=False, queues=["recovery"]), timeout=20
            )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(app.periodic_registry, "periodic_tasks", {})
        asyncio.run(run())


@pytest.mark.parametrize("worker", ["missing", "healthy", "stalled"])
def test_recover_only_stalled_jobs(
    db: Session, worker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app.periodic_registry, "periodic_tasks", {})
    job_id = ping.configure(
        connection=db.connection().connection.driver_connection
    ).defer()
    worker_id = None
    if worker != "missing":
        worker_id = db.execute(
            text(
                "INSERT INTO procrastinate_workers (last_heartbeat) VALUES "
                "(now() - :age * interval '1 minute') RETURNING id"
            ),
            {"age": int(worker == "stalled")},
        ).scalar_one()
    db.execute(
        text(
            "UPDATE procrastinate_jobs SET status = 'doing', worker_id = :worker WHERE id = :id"
        ),
        {"worker": worker_id, "id": job_id},
    )
    db.commit()
    try:
        recover_stalled_jobs()
        assert db.execute(
            text("SELECT status FROM procrastinate_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar_one() == ("doing" if worker == "healthy" else "todo")
    finally:
        db.execute(
            text("DELETE FROM procrastinate_jobs WHERE id = :id"), {"id": job_id}
        )
        db.execute(
            text("DELETE FROM procrastinate_workers WHERE id = :id"), {"id": worker_id}
        )
        db.commit()


def test_stalled_recovery_is_periodic() -> None:
    periodic = app.periodic_registry.periodic_tasks[("system.retry_stalled_jobs", "")]
    assert periodic.cron == "*/5 * * * *"
    assert periodic.task.queueing_lock == "retry_stalled_jobs"


def test_department_defaults_are_hourly_and_locked() -> None:
    periodic = app.periodic_registry.periodic_tasks[
        ("capabilities.fill_department_defaults", "")
    ]
    assert periodic.cron == "0 * * * *"
    assert periodic.task.queueing_lock == "department_defaults"


def test_worker_tasks_explicitly_registers_im_notification_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.domains.inbox import service as inbox_service

    # app.domains.__init__ aliases app.domains.im to models, so look up the real package in sys.modules.
    im_pkg = sys.modules["app.domains.im"]
    worker_pkg = sys.modules["app.worker"]
    saved_worker_app = sys.modules["app.worker.app"]
    fresh_app_mod = types.ModuleType("app.worker.app")
    fresh_app_mod.app = procrastinate.App(  # type: ignore[attr-defined]
        connector=saved_worker_app.app.connector
    )

    monkeypatch.setattr(inbox_service, "_item_added_hook", None)
    monkeypatch.delattr(worker_pkg, "tasks", raising=False)
    monkeypatch.delattr(im_pkg, "notifications", raising=False)
    monkeypatch.delitem(sys.modules, "app.worker.tasks", raising=False)
    monkeypatch.delitem(sys.modules, "app.domains.im.notifications", raising=False)
    monkeypatch.setitem(sys.modules, "app.worker.app", fresh_app_mod)
    for mod_name, attr in (
        ("app.domains.im.admin_todos", "dispatch_admin_todos"),
        ("app.domains.im.binding", "cleanup_events"),
    ):
        stub = types.ModuleType(mod_name)
        setattr(stub, attr, lambda *_a, **_kw: None)
        monkeypatch.setitem(sys.modules, mod_name, stub)

    importlib.import_module("app.worker.tasks")
    fresh_notifications = sys.modules["app.domains.im.notifications"]
    assert inbox_service._item_added_hook is fresh_notifications.enqueue


def test_ping_job_succeeds(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    db.rollback()
    # An empty registry stops Procrastinate's periodic deferrer without queuing jobs.
    monkeypatch.setattr(app.periodic_registry, "periodic_tasks", {})

    async def run() -> int:
        async with app.open_async():
            job_id = await ping.configure(queue="test_ping").defer_async()
            await asyncio.wait_for(
                app.run_worker_async(wait=False, queues=["test_ping"]), timeout=20
            )
            return job_id

    job_id = asyncio.run(run())
    with Session(engine) as session:
        status = session.execute(
            text("SELECT status FROM procrastinate_jobs WHERE id = :job_id"),
            {"job_id": job_id},
        ).scalar_one()
        assert status == "succeeded"


def test_worker_migration_roundtrip(db: Session, migration_engine: Engine) -> None:
    engine = migration_engine
    db.rollback()
    migrate(migration_engine, "downgrade", "84c2e7d91a60")
    try:
        assert {"user", "organization", "evidence"} <= set(
            inspect(engine).get_table_names()
        )
        assert not any(
            name.startswith("procrastinate_")
            for name in inspect(engine).get_table_names()
        )
        with Session(engine) as session:
            assert (
                session.execute(
                    text(
                        "SELECT count(*) FROM pg_proc WHERE proname LIKE 'procrastinate_%'"
                    )
                ).scalar_one()
                == 0
            )
            assert (
                session.execute(
                    text(
                        "SELECT count(*) FROM pg_type WHERE typname LIKE 'procrastinate_%'"
                    )
                ).scalar_one()
                == 0
            )
    finally:
        migrate(migration_engine, "upgrade", "head")
    assert "procrastinate_jobs" in inspect(engine).get_table_names()


def test_defer_rt_feedback_succeeds_under_open_async_worker_app(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """NERE-1998: sync defer_rt_feedback inside an active open_async worker must not raise TypeError."""
    from uuid import uuid4

    from app.worker.enqueue import defer_rt_feedback

    db.rollback()
    monkeypatch.setattr(app.periodic_registry, "periodic_tasks", {})
    org_id, emp_id = uuid4(), uuid4()
    payload = {"commitment_id": str(uuid4()), "work_id": str(uuid4())}

    def _enqueue_and_check(*, commit: bool) -> int:
        with Session(engine) as session:
            defer_rt_feedback(session, org_id, "tracking_handed_over", emp_id, payload)
            count = session.execute(
                text(
                    "SELECT count(*) FROM procrastinate_jobs "
                    "WHERE task_name = 'collab.evaluate_rt_feedback' "
                    "AND args->>'org_id' = :org "
                    "AND args->>'trigger_kind' = 'tracking_handed_over'"
                ),
                {"org": str(org_id)},
            ).scalar_one()
            if commit:
                session.commit()
            else:
                session.rollback()
            return int(count)

    async def _run() -> tuple[int, int]:
        async with app.open_async():
            rolled = await asyncio.to_thread(_enqueue_and_check, commit=False)
            committed = await asyncio.to_thread(_enqueue_and_check, commit=True)
            return rolled, committed

    try:
        with caplog.at_level("WARNING"):
            in_tx_before_rollback, in_tx_before_commit = asyncio.run(_run())
        assert in_tx_before_rollback == 1
        assert in_tx_before_commit == 1
        assert "TypeError" not in caplog.text
        persisted = db.execute(
            text(
                "SELECT count(*) FROM procrastinate_jobs "
                "WHERE task_name = 'collab.evaluate_rt_feedback' "
                "AND args->>'org_id' = :org "
                "AND args->>'trigger_kind' = 'tracking_handed_over'"
            ),
            {"org": str(org_id)},
        ).scalar_one()
        assert persisted == 1
    finally:
        db.execute(
            text("DELETE FROM procrastinate_jobs WHERE args->>'org_id' = :org"),
            {"org": str(org_id)},
        )
        db.commit()
