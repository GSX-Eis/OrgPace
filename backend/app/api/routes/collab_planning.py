"""Planning tree, project derivation, decision doc archiving, and dispatch audit routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.domains.collab import planning

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


@router.get("/plan-goals")
def list_plan_goals(
    principal: OrgPrincipalDep,
    session: SessionDep,
    quarter: str | None = None,
    q: str | None = None,
) -> planning.PlanGoalsTreeOut:
    return planning.list_plan_goals(principal, session, quarter=quarter, q=q)


@router.post("/plan-goals", status_code=201)
def create_plan_goal(
    principal: OrgPrincipalDep, session: SessionDep, body: planning.PlanGoalCreateInput
) -> planning.PlanGoalNodeOut:
    res = planning.create_plan_goal(principal, session, body)
    session.commit()
    return res


@router.patch("/plan-goals/{plan_goal_id}")
def update_plan_goal(
    principal: OrgPrincipalDep,
    session: SessionDep,
    plan_goal_id: UUID,
    body: planning.PlanGoalUpdateInput,
) -> planning.PlanGoalNodeOut:
    res = planning.update_plan_goal(principal, session, plan_goal_id, body)
    session.commit()
    return res


@router.get("/plan-goals/{plan_goal_id}")
def get_plan_goal_detail(
    principal: OrgPrincipalDep, session: SessionDep, plan_goal_id: UUID
) -> planning.PlanGoalDetailOut:
    return planning.get_plan_goal_detail(principal, session, plan_goal_id)


@router.post("/plan-goals/{plan_goal_id}/derive-project", status_code=201)
def derive_project_from_plan_goal(
    principal: OrgPrincipalDep,
    session: SessionDep,
    plan_goal_id: UUID,
    body: planning.PlanDeriveProjectInput,
) -> planning.DerivedProjectOut:
    res = planning.derive_project_from_plan_goal(principal, session, plan_goal_id, body)
    session.commit()
    return res


@router.post("/plan-goals/{plan_goal_id}/docs", status_code=201)
def create_plan_doc(
    principal: OrgPrincipalDep,
    session: SessionDep,
    plan_goal_id: UUID,
    body: planning.PlanDocCreateInput,
) -> planning.PlanDocOut:
    res = planning.create_plan_doc(principal, session, plan_goal_id, body)
    session.commit()
    return res


@router.get("/dispatch-audits")
def list_dispatch_audits(
    principal: OrgPrincipalDep,
    session: SessionDep,
    project_id: UUID | None = None,
    audit_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> planning.DispatchAuditListOut:
    return planning.list_dispatch_audits(
        principal, session, project_id=project_id, audit_id=audit_id, limit=limit
    )
