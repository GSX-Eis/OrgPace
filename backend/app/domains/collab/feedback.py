"""Manager completion feedback flow for finished collaboration commitments."""

from collections.abc import Sequence
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, select

from app.authz.policies import manages_department
from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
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
