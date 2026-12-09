"""Agent dispatch overview, suggestion actions, and per-project auto-execute routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.domains.collab import dispatch_engine

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


@router.get("/dispatch-overview")
def get_dispatch_overview(
    principal: OrgPrincipalDep,
    session: SessionDep,
    plan_goal_id: UUID | None = None,
    project_id: UUID | None = None,
) -> dispatch_engine.DispatchOverviewOut:
    res = dispatch_engine.get_dispatch_overview(
        principal, session, plan_goal_id=plan_goal_id, project_id=project_id
    )
    session.commit()
    return res


@router.post("/dispatch-suggestions/{suggestion_id}/adopt")
def adopt_dispatch_suggestion(
    principal: OrgPrincipalDep, session: SessionDep, suggestion_id: UUID
) -> dispatch_engine.DispatchSuggestionOut:
    res = dispatch_engine.adopt_suggestion(principal, session, suggestion_id)
    session.commit()
    return res


@router.post("/dispatch-suggestions/{suggestion_id}/ignore")
def ignore_dispatch_suggestion(
    principal: OrgPrincipalDep, session: SessionDep, suggestion_id: UUID
) -> dispatch_engine.DispatchSuggestionOut:
    res = dispatch_engine.ignore_suggestion(principal, session, suggestion_id)
    session.commit()
    return res


@router.post("/dispatch-suggestions/{suggestion_id}/restore")
def restore_dispatch_suggestion(
    principal: OrgPrincipalDep, session: SessionDep, suggestion_id: UUID
) -> dispatch_engine.DispatchSuggestionOut:
    res = dispatch_engine.restore_suggestion(principal, session, suggestion_id)
    session.commit()
    return res


@router.put("/projects/{project_id}/auto-execute")
def toggle_project_auto_execute(
    principal: OrgPrincipalDep,
    session: SessionDep,
    project_id: UUID,
    body: dispatch_engine.AutoExecuteToggleInput,
) -> dispatch_engine.AutoExecuteToggleOut:
    res = dispatch_engine.toggle_project_auto_execute(
        principal, session, project_id, body
    )
    session.commit()
    return res
