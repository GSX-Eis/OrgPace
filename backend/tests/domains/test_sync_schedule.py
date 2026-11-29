from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlmodel import Session, select

from app.connectors.jira.client import jira_client_for
from app.core.db import engine
from app.domains.org.models import ExternalIdentity
from app.domains.source import schedule, sync
from app.domains.source.models import SourceConnection, SyncRun
from app.worker.app import app
from app.worker.tasks import dispatch_scheduled
from tests.api.routes.test_sources import BODY
from tests.authz.test_tenant_access import tenant_data  # noqa: F401
from tests.connectors.test_mock_jira import jira  # noqa: F401
from tests.domains.test_sync import context, run_sync, start  # noqa: F401
from tests.utils.migrations import migrate


@pytest.mark.parametrize(
    "anchor,period,expected",
    [
        ("2028-01-31", "monthly", "2028-02-29"),
        ("2026-11-30", "quarterly", "2027-02-28"),
        ("2028-02-29", "yearly", "2029-02-28"),
    ],
)
def test_calendar_period(anchor: str, period: str, expected: str) -> None:
    assert (
        schedule.add_period(datetime.fromisoformat(anchor), period).date().isoformat()
        == expected
    )


def connection_for(db: Session, org: UUID) -> SourceConnection:
    return db.exec(
        select(SourceConnection).where(
            SourceConnection.org_id == org, SourceConnection.kind == "jira"
        )
    ).one()


def test_save_schedule(
    request: pytest.FixtureRequest, client: TestClient, db: Session
) -> None:
    org, base, auth, _, users = request.getfixturevalue("context")
    assert (
        client.get(base + "/sources/jira", headers=auth).json()["sync_schedule"]
        == "off"
    )
    before = datetime.now(UTC)
    response = client.put(
        base + "/sources/jira", headers=auth, json={**BODY, "sync_schedule": "monthly"}
    )
    assert response.status_code == 200
    assert (
        schedule.add_period(before, "monthly")
        <= datetime.fromisoformat(response.json()["next_sync_at"])
        <= schedule.add_period(datetime.now(UTC), "monthly")
    )
    connection = connection_for(db, org)
    db.add(
        SyncRun(
            org_id=org,
            connection_id=connection.id,
            requested_by_user_id=users[0].id,
            status="succeeded",
            finished_at=datetime(2028, 2, 29, 13, tzinfo=UTC),
        )
    )
    db.commit()
    for period, expected in (
        ("quarterly", "2028-05-29T13:00:00Z"),
        ("yearly", "2029-02-28T13:00:00Z"),
        ("off", None),
    ):
        response = client.put(
            base + "/sources/jira", headers=auth, json={**BODY, "sync_schedule": period}
        )
        assert response.status_code == 200
        assert response.json()["next_sync_at"] == expected
    assert (
        client.put(
            base + "/sources/jira",
            headers=auth,
            json={**BODY, "sync_schedule": "daily"},
        ).status_code
        == 422
    )
    dispatch_scheduled(timestamp=0)
    db.expire_all()
    assert not db.exec(
        select(SyncRun).where(SyncRun.org_id == org, SyncRun.trigger == "schedule")
    ).all()
    assert start(client, base, auth)


def make_due(db: Session, org: UUID) -> None:
    connection = connection_for(db, org)
    connection.sync_schedule = "monthly"
    connection.next_sync_at = datetime(2020, 1, 15, tzinfo=UTC)
    db.add(connection)
    db.commit()


def test_concurrent_dispatch_and_missed_periods(
    request: pytest.FixtureRequest, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = request.getfixturevalue("context")[0]
    connection = connection_for(db, org)
    connection.config = {**connection.config, "project_keys": ["PLAT"]}
    db.add(connection)
    make_due(db, org)
    now = datetime(2030, 4, 20, tzinfo=UTC)
    queued, release = Event(), Event()
    original = schedule._enqueue

    def enqueue(session: Session, run: SyncRun) -> None:
        original(session, run)
        queued.set()
        assert release.wait(10)

    def first_worker() -> None:
        with Session(engine) as session:
            schedule.dispatch_due_syncs(session, now)

    monkeypatch.setattr(schedule, "_enqueue", enqueue)
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(first_worker)
        try:
            assert queued.wait(10)
            with Session(engine) as other:
                schedule.dispatch_due_syncs(other, now)
        finally:
            release.set()
        pending.result(timeout=10)
    db.expire_all()
    runs = db.exec(select(SyncRun).where(SyncRun.org_id == org)).all()
    assert len(runs) == 1 and runs[0].trigger == "schedule"
    assert runs[0].input == {"project_keys": ["PLAT"]}
    assert connection_for(db, org).next_sync_at == datetime(2030, 5, 15, tzinfo=UTC)
    schedule.dispatch_due_syncs(db, now)
    assert db.exec(select(SyncRun).where(SyncRun.org_id == org)).all() == runs
    jobs = (
        db.execute(
            text(
                "SELECT args FROM procrastinate_jobs WHERE task_name = 'sources.sync_run' AND args->>'org_id' = :org"
            ),
            {"org": str(org)},
        )
        .scalars()
        .all()
    )
    assert len(jobs) == 1 and jobs[0]["run_id"] == str(runs[0].id)
    assert (
        app.periodic_registry.periodic_tasks[("sources.dispatch_scheduled", "")].cron
        == "0 * * * *"
    )


@pytest.mark.parametrize("status", ["queued", "running", "failed"])
def test_active_or_failed_run(
    request: pytest.FixtureRequest, client: TestClient, db: Session, status: str
) -> None:
    org, base, auth, *_ = request.getfixturevalue("context")
    run_id = start(client, base, auth)
    run = db.get(SyncRun, UUID(run_id))
    assert run is not None
    run.status = status
    db.add(run)
    db.commit()
    make_due(db, org)
    now = datetime.now(UTC)
    schedule.dispatch_due_syncs(db, now)
    db.expire_all()
    assert connection_for(db, org).next_sync_at > now
    runs = db.exec(select(SyncRun).where(SyncRun.org_id == org)).all()
    assert len(runs) == (2 if status == "failed" else 1)


@pytest.mark.parametrize("deployment", ["cloud", "data_center"])
def test_scheduled_incremental_jql(
    request: pytest.FixtureRequest,
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    deployment: str,
) -> None:
    org, base, auth, *_ = request.getfixturevalue("context")
    if deployment == "data_center":
        client.put(
            base + "/sources/jira",
            headers=auth,
            json={
                **BODY,
                "deployment": deployment,
                "auth_type": "pat",
                "secret": "mock-dc-pat",
                "start_date": "2000-01-01",
            },
        ).raise_for_status()
    run_sync(db, org, start(client, base, auth))
    water = connection_for(db, org).synced_until
    assert water is not None
    calls: list[Any] = []
    http = request.getfixturevalue("jira")
    http.event_hooks["request"].append(calls.append)
    monkeypatch.setattr(sync, "jira_client_for", lambda c: jira_client_for(c, http))
    make_due(db, org)
    schedule.dispatch_due_syncs(db, datetime.now(UTC))
    run = db.exec(
        select(SyncRun).where(SyncRun.org_id == org, SyncRun.trigger == "schedule")
    ).one()
    result = run_sync(db, org, str(run.id))
    assert result.status == "succeeded" and result.counts["tasks_added"] == 0
    searches = [call for call in calls if "/search" in call.url.path]
    assert searches
    expected = (water - timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    assert all(
        expected in str(call.url.params.get("jql", "")) + call.content.decode()
        for call in searches
    )


@pytest.mark.slow
def test_schedule_migration(migration_engine: Engine) -> None:
    migrate(migration_engine, "downgrade", "a84e001bc001")
    assert "sync_schedule" not in {
        c["name"] for c in inspect(migration_engine).get_columns("source_connection")
    }
    migrate(migration_engine, "upgrade", "head")
    with migration_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM alembic_version")
            ).scalar_one()
            == 1
        )
    migrate(migration_engine, "downgrade", "a84e001bc001")
    migrate(migration_engine, "upgrade", "head")


@pytest.mark.parametrize("enabled", [True, False])
def test_scheduled_sync_queues_incremental_for_manual_records(
    request: pytest.FixtureRequest, client: TestClient, db: Session, enabled: bool
) -> None:
    org, base, auth, employees, _ = request.getfixturevalue("context")
    assert (
        client.put(
            base + "/drafting-settings", headers=auth, json={"enabled": enabled}
        ).status_code
        == 200
    )
    db.add(
        ExternalIdentity(
            org_id=org,
            source="jira",
            external_id="demo-jira-01",
            employee_id=employees[0].id,
        )
    )
    db.commit()
    run_sync(db, org, start(client, base, auth))
    query = text(
        "SELECT args, lock FROM procrastinate_jobs WHERE task_name='profiles.draft_incremental' AND args->>'org_id'=:org"
    )
    assert not db.execute(query, {"org": str(org)}).all()
    make_due(db, org)
    schedule.dispatch_due_syncs(db, datetime.now(UTC))
    run = db.exec(
        select(SyncRun).where(SyncRun.org_id == org, SyncRun.trigger == "schedule")
    ).one()
    result = run_sync(db, org, str(run.id))
    assert result.status == "succeeded" and result.counts["tasks_added"] == 0
    if not enabled:
        assert not db.execute(query, {"org": str(org)}).all()
        return
    job = db.execute(query, {"org": str(org)}).one()
    assert str(employees[0].id) in job.args["employee_ids"]
    assert job.lock == f"initial-profiles:{org}"


_VALID_JIRA_CONFIG: dict[str, Any] = {
    "deployment": "cloud",
    "base_url": "https://jira.example.com",
    "auth_type": "api_token",
    "username": "synthetic@example.com",
    "project_keys": ["PLAT"],
    "start_date": "2000-01-01",
}


def _two_tenant_connections(
    orgs: list[Any], users: list[Any], next_sync_at: datetime
) -> tuple[SourceConnection, SourceConnection]:
    connections = [
        SourceConnection(
            org_id=org.id,
            kind="jira",
            updated_by_user_id=user.id,
            config=dict(_VALID_JIRA_CONFIG),
            sync_schedule="monthly",
            next_sync_at=next_sync_at,
        )
        for org, user in zip(orgs, [users[0], users[3]], strict=True)
    ]
    bad, good = sorted(connections, key=lambda c: c.id)
    return bad, good


@pytest.mark.parametrize("failure", ["config", "enqueue"])
def test_dispatch_rolls_back_queue_and_due_time(
    request: pytest.FixtureRequest,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    orgs, _, _, users = request.getfixturevalue("tenant_data")
    old = datetime(2020, 1, 15, tzinfo=UTC)
    now = datetime(2030, 4, 20, tzinfo=UTC)
    bad, good = _two_tenant_connections(orgs, users, old)
    if failure == "config":
        bad.config = {"deployment": "synthetic-invalid-config"}
    db.add_all([bad, good])
    db.commit()
    bad_org, good_org = bad.org_id, good.org_id
    original = schedule._enqueue

    def unavailable(session: Session, run: SyncRun) -> None:
        original(session, run)
        if run.org_id == bad_org and failure == "enqueue":
            raise RuntimeError("synthetic queue failure")

    monkeypatch.setattr(schedule, "_enqueue", unavailable)
    query = text(
        "SELECT args FROM procrastinate_jobs WHERE task_name = 'sources.sync_run' "
        "AND args->>'org_id' = :org"
    )
    try:
        assert (
            app.periodic_registry.periodic_tasks[
                ("sources.dispatch_scheduled", "")
            ].cron
            == "0 * * * *"
        )
        assert schedule.DISPATCH_FAILURE_BACKOFF > timedelta(hours=1)
        schedule.dispatch_due_syncs(db, now)
        db.expire_all()
        expected_backoff = now + schedule.DISPATCH_FAILURE_BACKOFF
        assert connection_for(db, bad_org).next_sync_at == expected_backoff
        assert not db.exec(select(SyncRun).where(SyncRun.org_id == bad_org)).all()
        assert not db.execute(query, {"org": str(bad_org)}).all()
        assert connection_for(db, good_org).next_sync_at > now
        run = db.exec(select(SyncRun).where(SyncRun.org_id == good_org)).one()
        assert run.trigger == "schedule" and run.input == {"project_keys": ["PLAT"]}
        job = db.execute(query, {"org": str(good_org)}).scalar_one()
        assert job["run_id"] == str(run.id)
        error_logs = [r for r in caplog.records if str(bad_org) in r.getMessage()]
        assert len(error_logs) == 1
        assert "synthetic queue failure" not in caplog.text
        assert "synthetic-invalid-config" not in caplog.text

        # Within the backoff window, repeated hourly cron ticks must not re-run or re-error.
        for offset in (
            timedelta(0),
            timedelta(hours=1),
            timedelta(hours=5),
            schedule.DISPATCH_FAILURE_BACKOFF - timedelta(seconds=1),
        ):
            schedule.dispatch_due_syncs(db, now + offset)
            db.expire_all()
            assert connection_for(db, bad_org).next_sync_at == expected_backoff
            assert not db.exec(select(SyncRun).where(SyncRun.org_id == bad_org)).all()
            assert not db.execute(query, {"org": str(bad_org)}).all()
            assert (
                len([r for r in caplog.records if str(bad_org) in r.getMessage()]) == 1
            )

        # Once the transient failure clears and the backoff window elapses, dispatch recovers.
        if failure == "config":
            repaired = connection_for(db, bad_org)
            repaired.config = dict(_VALID_JIRA_CONFIG)
            db.add(repaired)
            db.commit()
        else:
            monkeypatch.setattr(schedule, "_enqueue", original)

        schedule.dispatch_due_syncs(db, expected_backoff)
        db.expire_all()
        recovered_run = db.exec(select(SyncRun).where(SyncRun.org_id == bad_org)).one()
        assert recovered_run.trigger == "schedule"
        assert connection_for(db, bad_org).next_sync_at == schedule.add_period(
            expected_backoff, "monthly"
        )
        recovered_job = db.execute(query, {"org": str(bad_org)}).scalar_one()
        assert recovered_job["run_id"] == str(recovered_run.id)
    finally:
        db.rollback()
        db.execute(
            text(
                "DELETE FROM procrastinate_jobs WHERE args->>'org_id' IN (:bad, :good)"
            ),
            {"bad": str(bad_org), "good": str(good_org)},
        )
        db.commit()


def test_dispatch_backoff_failure_isolated_across_tenants(
    request: pytest.FixtureRequest,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    orgs, _, _, users = request.getfixturevalue("tenant_data")
    old = datetime(2020, 1, 15, tzinfo=UTC)
    now = datetime(2030, 4, 20, tzinfo=UTC)
    bad, good = _two_tenant_connections(orgs, users, old)
    bad.config = {"deployment": "synthetic-invalid-config"}
    db.add_all([bad, good])
    db.commit()
    bad_org, good_org = bad.org_id, good.org_id
    original_refresh = db.refresh

    def fail_bad_refresh(instance: object, *args: object, **kwargs: object) -> None:
        if isinstance(instance, SourceConnection) and instance.org_id == bad_org:
            raise RuntimeError("synthetic backoff refresh failure")
        original_refresh(instance, *args, **kwargs)

    monkeypatch.setattr(db, "refresh", fail_bad_refresh)
    try:
        schedule.dispatch_due_syncs(db, now)
        db.expire_all()
        assert connection_for(db, bad_org).next_sync_at == old
        assert connection_for(db, good_org).next_sync_at > now
        assert (
            len(db.exec(select(SyncRun).where(SyncRun.org_id == good_org)).all()) == 1
        )
        assert "synthetic backoff refresh failure" not in caplog.text
    finally:
        db.rollback()
        db.execute(
            text(
                "DELETE FROM procrastinate_jobs WHERE args->>'org_id' IN (:bad, :good)"
            ),
            {"bad": str(bad_org), "good": str(good_org)},
        )
        db.commit()
