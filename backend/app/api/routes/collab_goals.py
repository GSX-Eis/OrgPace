"""Read-only Goal/Work query and manual Goal creation routes."""

from __future__ import annotations

from typing import Any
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


@router.get("/patches")
def list_collab_patches(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID | None = None,
    status: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
) -> list[queries.PatchOut]:
    kw: dict[str, Any] = {"goal_id": goal_id, "status": status}
    return queries.list_patches(principal, session, pending_for_me=pending_for_me, **kw)


@router.get("/patches/{patch_id}")
def get_collab_patch_detail(
    principal: OrgPrincipalDep, session: SessionDep, patch_id: UUID
) -> queries.PatchOut:
    return queries.get_patch_detail(principal, session, patch_id)


@router.post("/patches/preview")
def preview_collab_patch(
    principal: OrgPrincipalDep, session: SessionDep, body: queries.PatchPreviewInput
) -> queries.PatchPreviewOut:
    return queries.preview_goal_patch(principal, session, body)


@router.get("/draft-cards/{card_id}")
def get_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.DraftCardOut:
    return queries.get_draft_card(principal, session, card_id)
