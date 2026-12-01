"""Tracking state computation and refresh for active collaboration commitments."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import tuple_
from sqlmodel import Session, col, select

from app.domains.base import utc_now
from app.domains.collab.models import (
    CollabCommitment,
    CommitmentStatus,
    CommitmentTrackingState,
)
from app.domains.org.models import (
    Employee,
    EmploymentStatus,
    ExternalIdentity,
    Organization,
)
from app.domains.work.models import Task
from app.worker.enqueue import defer_rt_feedback

_CSV_DONE_STATUSES = frozenset(
    {"done", "completed", "closed", "完成", "已完成", "已关闭"}
)


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _task_completed(task: Task) -> bool | None:
    if task.source == "jira":
        category = task.attributes.get("status_category")
        if category == "done":
            return True
        if category in ("new", "indeterminate"):
            return False
        return None
    if task.source.startswith("csv:") and task.status and task.status.strip():
        return task.status.strip().casefold() in _CSV_DONE_STATUSES
    return None


def _task_owner_key(task: Task) -> tuple[str, str] | None:
    people = task.attributes.get("people")
    if not isinstance(people, list):
        return None
    for index, person in enumerate(people):
        if isinstance(person, dict) and (
            (task.source == "jira" and person.get("role") == "assignee")
            or (task.source.startswith("csv:") and index == 0)
        ):
            key = person.get("id")
            if isinstance(key, str):
                return task.source, key
    return None


def compute_commitment_tracking_state(
    commitment: CollabCommitment,
    *,
    employee_status: EmploymentStatus | str | None,
    task: Task | None,
    task_owner_employee_id: UUID | None,
    current_date: date,
) -> CommitmentTrackingState:
    """Compute the latest tracking state for a single active CollabCommitment."""
    task_done = _task_completed(task) if task is not None else None
    if task_done is True:
        return CommitmentTrackingState.TASKS_DONE
    if employee_status != EmploymentStatus.ACTIVE:
        return CommitmentTrackingState.HANDED_OVER
    if task is None:
        return CommitmentTrackingState.NO_TASKS
    if (
        task_owner_employee_id is not None
        and task_owner_employee_id != commitment.employee_id
    ):
        return CommitmentTrackingState.HANDED_OVER
    if current_date > commitment.end_date and task_done is False:
        return CommitmentTrackingState.OVERDUE
    if task_done is None:
        return CommitmentTrackingState.STATUS_UNKNOWN
    return CommitmentTrackingState.ON_TRACK


def _load_task_owner_employees(
    session: Session, org_id: UUID, tasks_by_id: Mapping[UUID, Task]
) -> dict[UUID, UUID]:
    owner_keys = {
        key
        for task in tasks_by_id.values()
        if (key := _task_owner_key(task)) is not None
    }
    if not owner_keys:
        return {}
    ident_rows = session.exec(
        select(
            ExternalIdentity.source,
            ExternalIdentity.external_id,
            ExternalIdentity.employee_id,
        ).where(
            ExternalIdentity.org_id == org_id,
            tuple_(col(ExternalIdentity.source), col(ExternalIdentity.external_id)).in_(
                sorted(owner_keys)
            ),
            col(ExternalIdentity.employee_id).is_not(None),
        )
    ).all()
    emp_by_key = {
        (src, ext_id): emp_id
        for src, ext_id, emp_id in ident_rows
        if emp_id is not None
    }
    return {
        task_id: emp_id
        for task_id, task in tasks_by_id.items()
        if (key := _task_owner_key(task)) is not None
        and (emp_id := emp_by_key.get(key)) is not None
    }


def refresh_tracking_for_org(
    session: Session, org_id: UUID, *, now: datetime | None = None
) -> int:
    """Recompute tracking_state for active commitments in org; return updated count."""
    commitments = session.exec(
        select(CollabCommitment)
        .where(
            CollabCommitment.org_id == org_id,
            CollabCommitment.status == CommitmentStatus.ACTIVE,
        )
        .order_by(col(CollabCommitment.id))
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    if not commitments:
        return 0

    eff_now = _utc(now) if now is not None else utc_now()
    tz_name = (
        session.exec(
            select(Organization.timezone).where(Organization.id == org_id)
        ).first()
        or "Asia/Shanghai"
    )
    current_date = eff_now.astimezone(ZoneInfo(tz_name)).date()

    emp_ids = sorted({row.employee_id for row in commitments})
    emp_statuses = dict(
        session.exec(
            select(Employee.id, Employee.employment_status).where(
                Employee.org_id == org_id,
                col(Employee.id).in_(emp_ids),
            )
        ).all()
    )

    task_ids = sorted(
        {row.linked_task_id for row in commitments if row.linked_task_id is not None}
    )
    tasks_by_id = (
        {
            task.id: task
            for task in session.exec(
                select(Task).where(Task.org_id == org_id, col(Task.id).in_(task_ids))
            ).all()
        }
        if task_ids
        else {}
    )
    task_owners = _load_task_owner_employees(session, org_id, tasks_by_id)

    updated = 0
    rt_alerts: list[tuple[CollabCommitment, CommitmentTrackingState]] = []
    for row in commitments:
        task = (
            tasks_by_id.get(row.linked_task_id)
            if row.linked_task_id is not None
            else None
        )
        new_state = compute_commitment_tracking_state(
            row,
            employee_status=emp_statuses.get(row.employee_id),
            task=task,
            task_owner_employee_id=(
                task_owners.get(row.linked_task_id)
                if row.linked_task_id is not None
                else None
            ),
            current_date=current_date,
        )
        if new_state != row.tracking_state:
            row.tracking_state = new_state
            row.tracking_changed_at = eff_now
            session.add(row)
            updated += 1
            if new_state in (
                CommitmentTrackingState.OVERDUE,
                CommitmentTrackingState.HANDED_OVER,
            ):
                rt_alerts.append((row, new_state))
    if updated:
        session.flush()
    for row, state in rt_alerts:
        is_ov = state == CommitmentTrackingState.OVERDUE
        k = "tracking_overdue" if is_ov else "tracking_handed_over"
        pl: dict[str, object] = {
            "commitment_id": str(row.id),
            "work_id": str(row.work_id),
        }
        if is_ov or current_date > row.end_date:
            pl["delay_days"] = max(1, (current_date - row.end_date).days)
        tid = row.linked_task_id
        if not is_ov and tid is not None and (to_e := task_owners.get(tid)) is not None:
            pl["new_employee_id"] = str(to_e)
        defer_rt_feedback(session, org_id, k, row.employee_id, pl)
    return updated
