"""Tests for collab commitment tracking refresh and worker periodic tasks."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, select

from app.domains.audit.models import AuditEvent
from app.domains.collab import models as cm
from app.domains.collab.tracking import refresh_tracking_for_org
from app.domains.org.models import (
    Employee,
    EmploymentStatus,
    ExternalIdentity,
    Organization,
    OrgMembership,
)
from app.domains.work.models import Task
from app.models import User
from app.worker import tasks as worker_tasks
from app.worker.app import app
from tests.utils.org import cleanup_new_users, delete_test_organization

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
W_START, W_END = date(2026, 12, 7), date(2026, 12, 13)
S = cm.CommitmentTrackingState


@pytest.fixture
def tx_db(db: Session) -> Generator[Session]:
    with db.begin_nested() as sp:
        yield db
        sp.rollback()


def _mk[T](db: Session, cls: type[T], oid: UUID, **kw: Any) -> T:
    row = cast(Any, cls)(org_id=oid, **kw)
    db.add(row)
    db.flush()
    return cast(T, row)


def _seed_org(
    db: Session, *, timezone: str = "UTC"
) -> tuple[UUID, UUID, UUID, cm.CollabGoal, cm.CollabWork]:
    oid, uid, eid = uuid4(), uuid4(), uuid4()
    mail = f"track-{oid.hex[:8]}@t.local"
    db.add(Organization(id=oid, slug=f"tr-{oid.hex[:8]}", name="T", timezone=timezone))
    db.add(User(id=uid, username=mail, email=mail, hashed_password="x"))
    db.flush()
    _mk(db, Employee, oid, id=eid, display_name="Emp")
    _mk(db, OrgMembership, oid, user_id=uid, employee_id=eid)
    goal = _mk(
        db,
        cm.CollabGoal,
        oid,
        title="G",
        target_start=W_START,
        target_end=W_END,
        owner_user_id=uid,
    )
    work = _mk(
        db,
        cm.CollabWork,
        oid,
        goal_id=goal.id,
        title="W",
        window_start=W_START,
        window_end=W_END,
    )
    return oid, uid, eid, goal, work


def _mk_cmt(
    db: Session,
    oid: UUID,
    goal: cm.CollabGoal,
    work: cm.CollabWork,
    eid: UUID,
    *,
    end_date: date = W_END,
    task_id: UUID | None = None,
    status: cm.CommitmentStatus = cm.CommitmentStatus.ACTIVE,
    state: cm.CommitmentTrackingState = S.NO_TASKS,
    changed_at: datetime | None = None,
) -> cm.CollabCommitment:
    return _mk(
        db,
        cm.CollabCommitment,
        oid,
        goal_id=goal.id,
        work_id=work.id,
        employee_id=eid,
        allocation_percent=40,
        start_date=W_START,
        end_date=end_date,
        status=status,
        linked_task_id=task_id,
        tracking_state=state,
        tracking_changed_at=changed_at,
    )


STATE_CASES = [
    ("none", "", None, False, False, True, S.NO_TASKS),
    ("jira", "In Progress", "indeterminate", False, False, True, S.ON_TRACK),
    ("csv:sync", "进行中", None, False, False, True, S.ON_TRACK),
    ("jira", "Done", "done", True, True, False, S.TASKS_DONE),
    ("csv:sync", "已完成", None, False, False, True, S.TASKS_DONE),
    ("jira", "Open", "new", True, False, True, S.OVERDUE),
    ("csv:sync", "处理中", None, True, False, True, S.OVERDUE),
    ("jira", "In Progress", "indeterminate", True, True, True, S.HANDED_OVER),
    ("csv:sync", "进行中", None, False, True, True, S.HANDED_OVER),
    ("none", "", None, False, False, False, S.HANDED_OVER),
    ("jira", "In Progress", "indeterminate", False, False, False, S.HANDED_OVER),
    ("jira", "Unknown", None, True, False, True, S.STATUS_UNKNOWN),
    ("csv:sync", "", None, True, False, True, S.STATUS_UNKNOWN),
]


@pytest.mark.parametrize(
    ("source", "status", "category", "late", "reassigned", "emp_active", "expected"),
    STATE_CASES,
)
def test_tracking_state_matrix(
    tx_db: Session,
    source: str,
    status: str,
    category: str | None,
    late: bool,
    reassigned: bool,
    emp_active: bool,
    expected: cm.CommitmentTrackingState,
) -> None:
    oid, _, eid, goal, work = _seed_org(tx_db)
    if not emp_active:
        emp = tx_db.get(Employee, eid)
        assert emp is not None
        emp.employment_status = EmploymentStatus.INACTIVE
        tx_db.flush()

    if reassigned:
        other_eid = uuid4()
        _mk(tx_db, Employee, oid, id=other_eid, display_name="Other")
        _mk(
            tx_db,
            ExternalIdentity,
            oid,
            source=source,
            external_id="ext-other",
            employee_id=other_eid,
        )

    task_id: UUID | None = None
    if source != "none":
        people = (
            [{"id": "ext-other", "role": "assignee"}]
            if reassigned and source == "jira"
            else ([{"id": "ext-other"}] if reassigned else [])
        )
        attrs: dict[str, Any] = {"people": people}
        if category is not None:
            attrs["status_category"] = category
        task = _mk(
            tx_db,
            Task,
            oid,
            source=source,
            external_key=f"KEY-{uuid4().hex[:6]}",
            title="Synthetic task",
            status=status,
            attributes=attrs,
        )
        task_id = task.id

    end_date = NOW.date() - timedelta(days=1) if late else NOW.date()
    initial = S.ON_TRACK if expected == S.NO_TASKS else S.NO_TASKS
    row = _mk_cmt(
        tx_db, oid, goal, work, eid, end_date=end_date, task_id=task_id, state=initial
    )
    assert refresh_tracking_for_org(tx_db, oid, now=NOW) == 1
    tx_db.refresh(row)
    assert row.tracking_state == expected
    assert row.tracking_changed_at == NOW


def test_refresh_tracking_idempotent_and_skips_inactive_commitments(
    tx_db: Session,
) -> None:
    oid, _, eid, goal, work = _seed_org(tx_db)
    task = _mk(
        tx_db,
        Task,
        oid,
        source="jira",
        external_key="K-1",
        title="Task 1",
        attributes={"status_category": "indeterminate"},
    )
    active = _mk_cmt(tx_db, oid, goal, work, eid, end_date=NOW.date(), task_id=task.id)
    unchanged = _mk_cmt(tx_db, oid, goal, work, eid, end_date=NOW.date())
    old_ts = NOW - timedelta(days=2)
    done = _mk_cmt(
        tx_db,
        oid,
        goal,
        work,
        eid,
        end_date=NOW.date() - timedelta(days=1),
        task_id=task.id,
        status=cm.CommitmentStatus.DONE,
        state=S.ON_TRACK,
        changed_at=old_ts,
    )
    cancelled = _mk_cmt(
        tx_db,
        oid,
        goal,
        work,
        eid,
        end_date=NOW.date() - timedelta(days=1),
        task_id=task.id,
        status=cm.CommitmentStatus.CANCELLED,
        state=S.NO_TASKS,
        changed_at=old_ts,
    )

    assert refresh_tracking_for_org(tx_db, oid, now=NOW) == 1
    for r in (active, unchanged, done, cancelled):
        tx_db.refresh(r)
    assert active.tracking_state == S.ON_TRACK and active.tracking_changed_at == NOW
    assert (
        unchanged.tracking_state == S.NO_TASKS and unchanged.tracking_changed_at is None
    )
    assert done.tracking_state == S.ON_TRACK and done.tracking_changed_at == old_ts
    assert (
        cancelled.tracking_state == S.NO_TASKS
        and cancelled.tracking_changed_at == old_ts
    )

    assert refresh_tracking_for_org(tx_db, oid, now=NOW + timedelta(hours=3)) == 0
    tx_db.refresh(active)
    assert active.tracking_changed_at == NOW


def test_refresh_tracking_respects_org_timezone(tx_db: Session) -> None:
    u_oid, _, u_eid, u_goal, u_work = _seed_org(tx_db, timezone="UTC")
    t_oid, _, t_eid, t_goal, t_work = _seed_org(tx_db, timezone="Asia/Tokyo")
    cutoff = date(2026, 12, 7)
    check_now = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)  # Dec 8 01:00 in Tokyo
    tu = _mk(
        tx_db,
        Task,
        u_oid,
        source="jira",
        external_key="U-1",
        title="UTC",
        attributes={"status_category": "new"},
    )
    tt = _mk(
        tx_db,
        Task,
        t_oid,
        source="jira",
        external_key="T-1",
        title="Tokyo",
        attributes={"status_category": "new"},
    )
    cu = _mk_cmt(tx_db, u_oid, u_goal, u_work, u_eid, end_date=cutoff, task_id=tu.id)
    ct = _mk_cmt(tx_db, t_oid, t_goal, t_work, t_eid, end_date=cutoff, task_id=tt.id)

    assert refresh_tracking_for_org(tx_db, u_oid, now=check_now) == 1
    assert refresh_tracking_for_org(tx_db, t_oid, now=check_now) == 1
    tx_db.refresh(cu)
    tx_db.refresh(ct)
    assert cu.tracking_state == S.ON_TRACK
    assert ct.tracking_state == S.OVERDUE


@pytest.mark.parametrize(
    ("task_name", "cron", "lock_name"),
    [
        ("collab.expire_patches", "*/5 * * * *", "collab_expire_patches"),
        ("collab.refresh_tracking", "0 0 * * *", "collab_refresh_tracking"),
    ],
)
def test_collab_periodic_tasks_registered(
    task_name: str, cron: str, lock_name: str
) -> None:
    periodic = app.periodic_registry.periodic_tasks[(task_name, "")]
    assert periodic.cron == cron
    assert periodic.task.queueing_lock == lock_name


def test_collab_worker_periodic_tasks_isolate_org_failures(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    existing_users = set(db.exec(select(User.id)).all())
    a = _seed_org(db)
    b = _seed_org(db)
    first_oid, second_oid = sorted((a[0], b[0]))
    _, second_uid, second_eid, second_goal, second_work = a if second_oid == a[0] else b

    patch = _mk(
        db,
        cm.CollabPatch,
        second_oid,
        goal_id=second_goal.id,
        kind=cm.PatchKind.PROPOSE,
        status=cm.PatchStatus.PENDING,
        proposed_by_user_id=second_uid,
        hold_expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    task_b = _mk(
        db,
        Task,
        second_oid,
        source="jira",
        external_key="B-1",
        title="B",
        attributes={"status_category": "done"},
    )
    cmt_b = _mk_cmt(
        db,
        second_oid,
        second_goal,
        second_work,
        second_eid,
        end_date=W_END,
        task_id=task_b.id,
    )
    db.commit()

    marker = "synthetic-collab-worker-secret-marker"
    real_expire, real_refresh = (
        worker_tasks.expire_patches,
        worker_tasks.refresh_tracking_for_org,
    )
    expire_seen, refresh_seen = [], []

    try:

        def fault_expire(session: Session, *, org_id: UUID | None = None) -> int:
            assert org_id is not None
            if org_id not in {first_oid, second_oid}:
                return 0
            expire_seen.append(org_id)
            if org_id == first_oid:
                org = session.get(Organization, org_id)
                assert org is not None
                org.name = marker
                session.flush()
                raise RuntimeError(marker)
            return real_expire(session, org_id=org_id)

        def fault_refresh(session: Session, org_id: UUID) -> int:
            if org_id not in {first_oid, second_oid}:
                return 0
            refresh_seen.append(org_id)
            if org_id == first_oid:
                org = session.get(Organization, org_id)
                assert org is not None
                org.name = marker
                session.flush()
                raise ValueError(marker)
            return real_refresh(session, org_id)

        monkeypatch.setattr(worker_tasks, "expire_patches", fault_expire)
        monkeypatch.setattr(worker_tasks, "refresh_tracking_for_org", fault_refresh)
        worker_tasks.expire_collab_patches(0)
        worker_tasks.refresh_collab_tracking(0)

        assert expire_seen == [first_oid, second_oid]
        assert refresh_seen == [first_oid, second_oid]

        db.expire_all()
        failed_org = db.get(Organization, first_oid)
        assert failed_org is not None and failed_org.name != marker

        refreshed_patch = db.get(cm.CollabPatch, patch.id)
        assert refreshed_patch is not None
        assert refreshed_patch.status == cm.PatchStatus.FAILED
        assert refreshed_patch.fail_reason == "expired"
        audits = db.exec(
            select(AuditEvent).where(
                AuditEvent.org_id == second_oid,
                AuditEvent.action == "collab.patch_failed",
                AuditEvent.target_id == str(patch.id),
            )
        ).all()
        assert len(audits) == 1

        refreshed_cmt = db.get(cm.CollabCommitment, cmt_b.id)
        assert (
            refreshed_cmt is not None and refreshed_cmt.tracking_state == S.TASKS_DONE
        )
        assert refreshed_cmt.tracking_changed_at is not None

        assert str(first_oid) in caplog.text
        assert "RuntimeError" in caplog.text and "ValueError" in caplog.text
        assert marker not in caplog.text
    finally:
        db.rollback()
        delete_test_organization(db, a[0], b[0])
        cleanup_new_users(db, existing_users)
        db.commit()
