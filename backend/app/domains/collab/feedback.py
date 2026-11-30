"""Manager completion feedback flow for finished collaboration commitments."""

from collections.abc import Sequence
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, select

from app.authz.policies import manages_department
from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.change_request import assignment_feedback
from app.domains.change_request.assignment_feedback import (
    FeedbackConflict,
    FeedbackInput,
)
from app.domains.collab.models import (
    CollabCommitment,
    CollabGoal,
    CollabWork,
    CommitmentStatus,
)
from app.domains.collab.policy import CollabForbidden
from app.domains.org.models import Employee, EmploymentStatus
from app.domains.work.models import Task


class CommitmentNotFound(HTTPException):
    """Raised when the target collaboration commitment does not exist in the org."""

    def __init__(self, detail: str = "未找到这条协作承诺") -> None:
        super().__init__(status_code=404, detail=detail)


def _extract_levels(required_capabilities: Sequence[object]) -> dict[str, str | None]:
    levels: dict[str, str | None] = {}
    for item in required_capabilities:
        if isinstance(item, dict) and isinstance(key := item.get("key"), str):
            level: JsonValue = item.get("minimum_level")
            levels[key] = level if isinstance(level, str) and level else None
    return levels


def _lock_cmt(
    p: Principal, db: Session, cid: UUID, *, forbid_self: bool
) -> tuple[CollabCommitment, Employee]:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise CollabForbidden("系统账号不可操作协作承诺")
    CC, E = CollabCommitment, Employee
    j = (col(E.org_id) == CC.org_id) & (col(E.id) == CC.employee_id)
    stmt = select(CC, E).join(E, j).where(CC.org_id == p.org_id, CC.id == cid)
    opts = {"populate_existing": True}
    row = db.exec(stmt.with_for_update(of=CC).execution_options(**opts)).one_or_none()
    if row is None:
        raise CommitmentNotFound()
    cmt, emp = row
    if forbid_self and p.employee_id == cmt.employee_id:
        raise CollabForbidden("不能给自己标记完工")
    if not (p.is_org_admin or manages_department(p, emp.department_id)):
        raise CollabForbidden()
    return cmt, emp


def _audit_cmt(
    p: Principal,
    db: Session,
    action: str,
    c: CollabCommitment,
    extra: dict[str, JsonValue] | None = None,
) -> None:
    det: dict[str, JsonValue] = {"goal_id": str(c.goal_id), "work_id": str(c.work_id)}
    det |= {"employee_id": str(c.employee_id), **(extra or {})}
    record_audit(
        db,
        org_id=p.org_id,
        actor_type=p.actor_type,
        actor_id=str(p.user_id),
        action=action,
        target_type="collab_commitment",
        target_id=str(c.id),
        details=det,
        flush=False,
    )
    db.flush()


def complete_commitment(
    principal: Principal, session: Session, commitment_id: UUID
) -> tuple[CollabCommitment, Employee]:
    """Mark an active commitment DONE under manager/admin lock (never self-complete)."""
    cmt, emp = _lock_cmt(principal, session, commitment_id, forbid_self=True)
    if cmt.status != CommitmentStatus.ACTIVE:
        raise FeedbackConflict("仅活跃协作承诺可标记完工")
    cmt.status, cmt.closed_at = CommitmentStatus.DONE, utc_now()
    session.add(cmt)
    _audit_cmt(principal, session, "collab.commitment_completed", cmt)
    return cmt, emp


def link_commitment_task(
    principal: Principal, session: Session, commitment_id: UUID, task_id: UUID | None
) -> tuple[CollabCommitment, Employee]:
    """Link or unlink a tenant Task on an active collaboration commitment."""
    cmt, emp = _lock_cmt(principal, session, commitment_id, forbid_self=False)
    if cmt.status != CommitmentStatus.ACTIVE:
        raise FeedbackConflict("仅活跃协作承诺可关联任务")
    if task_id is not None:
        q = select(Task.id).where(Task.org_id == principal.org_id, Task.id == task_id)
        if session.exec(q).one_or_none() is None:
            raise HTTPException(status_code=404, detail="未找到目标任务")
    cmt.linked_task_id = task_id
    session.add(cmt)
    tk: dict[str, JsonValue] = {
        "task_id": str(task_id) if task_id is not None else None
    }
    _audit_cmt(principal, session, "collab.commitment_task_linked", cmt, tk)
    return cmt, emp


def submit_commitment_feedback(
    principal: Principal,
    session: Session,
    commitment_id: UUID,
    body: FeedbackInput,
) -> UUID:
    """Record restricted manager feedback for a completed commitment (ADR-0053)."""
    if principal.actor_type != ActorKind.USER or principal.user_id is None:
        raise CollabForbidden("系统账号不可提交工作反馈")

    row = session.exec(
        select(CollabCommitment, Employee, CollabWork, CollabGoal)
        .join(
            Employee,
            (col(Employee.org_id) == CollabCommitment.org_id)
            & (col(Employee.id) == CollabCommitment.employee_id),
        )
        .join(
            CollabWork,
            (col(CollabWork.org_id) == CollabCommitment.org_id)
            & (col(CollabWork.id) == CollabCommitment.work_id),
        )
        .join(
            CollabGoal,
            (col(CollabGoal.org_id) == CollabCommitment.org_id)
            & (col(CollabGoal.id) == CollabCommitment.goal_id),
        )
        .where(
            CollabCommitment.org_id == principal.org_id,
            CollabCommitment.id == commitment_id,
        )
        .with_for_update(of=CollabCommitment)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise CommitmentNotFound()

    commitment, employee, work, goal = row
    if principal.employee_id == commitment.employee_id:
        raise CollabForbidden("不能给自己提交工作反馈")
    if not (
        principal.is_org_admin or manages_department(principal, employee.department_id)
    ):
        raise CollabForbidden()
    if commitment.status != CommitmentStatus.DONE:
        raise FeedbackConflict("协作承诺完成后才能写反馈")
    if employee.employment_status != EmploymentStatus.ACTIVE:
        raise FeedbackConflict("员工已离职")

    return assignment_feedback.create_feedback(
        principal,
        session,
        body,
        assignment_id=commitment.id,
        employee_id=commitment.employee_id,
        closed_at=commitment.closed_at,
        levels=_extract_levels(work.required_capabilities),
        requester_user_id=goal.owner_user_id,
        requesting_department_id=goal.context_department_id,
    )


def has_commitment_feedback(
    session: Session, org_id: UUID, commitment_ids: list[UUID]
) -> set[UUID]:
    """Return commitment IDs in the org that already have active feedback evidence."""
    recorded = assignment_feedback.recorded_feedback(session, org_id, commitment_ids)
    return {cid for cid in commitment_ids if str(cid) in recorded}
