"""Read-only Goal/Work query and manual Goal creation routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.domains.collab import models as cm
from app.domains.collab import queries

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


@router.get("/goals")
def list_collab_goals(
    principal: OrgPrincipalDep, session: SessionDep, status: cm.GoalStatus | None = None
) -> list[queries.GoalSummary]:
    return queries.list_goals(principal, session, status=status)


@router.post("/goals", status_code=201)
def create_collab_goal(
    principal: OrgPrincipalDep, session: SessionDep, body: queries.GoalCreateInput
) -> queries.GoalSummary:
    res = queries.create_goal(principal, session, body)
    session.commit()
    return res


@router.get("/goals/{goal_id}")
def get_collab_goal_detail(
    principal: OrgPrincipalDep, session: SessionDep, goal_id: UUID
) -> queries.GoalDetail:
    return queries.get_goal_detail(principal, session, goal_id)
