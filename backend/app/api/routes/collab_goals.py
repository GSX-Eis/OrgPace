"""Read-only Goal/Work query and manual Goal creation routes."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.core.secrets import SecretUnavailable
from app.domains.bot import store as bot_store
from app.domains.collab import commit_gate, queries
from app.domains.collab import models as cm
from app.domains.collab import policy as cp

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


@router.get("/goals")
def list_collab_goals(
    principal: OrgPrincipalDep,
    session: SessionDep,
    status: cm.GoalStatus | None = None,
    include_bot_drafts: bool = False,
    plan_scope: bool = False,
) -> list[queries.GoalSummary]:
    bot_drafts = (
        bot_store.list_unsubmitted_collab_drafts(session, principal)
        if include_bot_drafts and status in (None, cm.GoalStatus.DRAFT)
        else ()
    )
    return queries.list_goals(
        principal,
        session,
        status=status,
        bot_drafts=bot_drafts,
        plan_scope=plan_scope,
    )


@router.get("/collaborator-candidates")
def list_collaborator_candidates(
    principal: OrgPrincipalDep, session: SessionDep
) -> list[queries.CollaboratorCandidateOut]:
    return queries.list_collaborator_candidates(principal, session)


@router.post("/goals", status_code=201)
def create_collab_goal(
    principal: OrgPrincipalDep, session: SessionDep, body: queries.GoalCreateInput
) -> queries.GoalSummary:
    res = queries.create_goal(principal, session, body)
    session.commit()
    return res


@router.get("/goals/{goal_id}")
def get_collab_goal_detail(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    plan_scope: bool = False,
) -> queries.GoalDetail:
    return queries.get_goal_detail(principal, session, goal_id, plan_scope=plan_scope)


@router.patch("/goals/{goal_id}")
def update_collab_goal(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    body: queries.GoalPatchInput,
) -> queries.GoalDetail:
    res = queries.update_goal(principal, session, goal_id, body)
    session.commit()
    return res


@router.post("/goals/{goal_id}/publish-preview")
def preview_collab_goal_publish(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    body: queries.PublishPreviewInput | None = None,
) -> queries.PublishPreviewOut:
    return queries.publish_preview(principal, session, goal_id, body)


@router.get("/goals/{goal_id}/works/{work_id}/candidates")
def list_work_candidates(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    work_id: UUID,
    allocation_percent: int | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
) -> queries.WorkCandidatesOut:
    return queries.list_work_candidates(
        principal,
        session,
        goal_id,
        work_id,
        allocation_percent=allocation_percent,
        window_start=window_start,
        window_end=window_end,
    )


@router.get("/goals/{goal_id}/available-people")
def list_available_people(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    window_start: date | None = None,
    window_end: date | None = None,
) -> queries.AvailablePeopleOut:
    return queries.list_available_people(
        principal,
        session,
        goal_id,
        window_start=window_start,
        window_end=window_end,
    )


@router.post("/draft-cards/{card_id}/materialize")
def materialize_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.GoalSummary:
    _, card, draft_pl, src_scope = resolve_collab_draft_card_with_scope(
        principal, session, card_id
    )
    res = queries.materialize_bot_draft(
        principal, session, card_id, card, draft_pl, source_scope=src_scope
    )
    sid = bot_store.bind_session_goal(session, principal, card_id, res.id)
    session.commit()
    return res.model_copy(update={"bot_session_id": sid}) if sid else res


@router.get("/patches")
def list_collab_patches(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID | None = None,
    patch_group_id: UUID | None = None,
    status: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
) -> list[queries.PatchOut]:
    kw: dict[str, Any] = {
        "goal_id": goal_id,
        "patch_group_id": patch_group_id,
        "status": status,
    }
    return queries.list_patches(principal, session, pending_for_me=pending_for_me, **kw)


@router.get("/patch-groups/{patch_group_id}")
def get_collab_patch_group_detail(
    principal: OrgPrincipalDep, session: SessionDep, patch_group_id: UUID
) -> queries.PatchGroupOut:
    return queries.get_patch_group_detail(principal, session, patch_group_id)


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


@router.post("/patch-groups/preview")
def preview_collab_patch_group(
    principal: OrgPrincipalDep,
    session: SessionDep,
    body: queries.PatchGroupPreviewInput,
) -> queries.PatchGroupPreviewOut:
    return queries.preview_goal_patch_group(principal, session, body)


def resolve_collab_draft_card_with_scope(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> tuple[
    cp.VisibilityMode,
    Mapping[str, Any],
    Mapping[str, Any] | None,
    dict[str, Any] | None,
]:
    vis = queries.require_draft_card_access(principal, session)
    try:
        found = bot_store.resolve_collab_draft_card_with_scope(
            session, principal, card_id
        )
    except (SecretUnavailable, ValueError) as exc:
        raise commit_gate.CollabNotFound("未找到该协作草稿卡") from exc
    except HTTPException as exc:
        if exc.status_code in {403, 404}:
            raise commit_gate.CollabNotFound("未找到该协作草稿卡") from exc
        raise
    if found is None:
        raise commit_gate.CollabNotFound("未找到该协作草稿卡")
    return vis, found[0], found[1], found[2]


def resolve_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> tuple[cp.VisibilityMode, Mapping[str, Any], Mapping[str, Any] | None]:
    vis, card, draft_pl, _ = resolve_collab_draft_card_with_scope(
        principal, session, card_id
    )
    return vis, card, draft_pl


@router.get("/draft-cards/{card_id}")
def get_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.DraftCardOut:
    vis, card, draft_pl = resolve_collab_draft_card(principal, session, card_id)
    return queries.get_draft_card(
        principal, session, card_id, card, vis, draft_payload=draft_pl
    )


def resolve_and_preview_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> tuple[
    UUID | None,
    commit_gate.NewGoalDraftInput | None,
    list[Any],
    str,
    bool,
    queries.PatchPreviewOut,
]:
    _, card, draft_pl = resolve_collab_draft_card(principal, session, card_id)
    gid, ng, ops, note, allow_elastic = queries.resolve_draft_card_payload(
        principal, session, card, draft_pl
    )
    pv = queries.preview_goal_patch(
        principal,
        session,
        queries.PatchPreviewInput(
            goal_id=gid, new_goal=ng, ops=ops, note=note, allow_elastic=allow_elastic
        ),
    )
    return gid, ng, ops, note, allow_elastic, pv


@router.post("/draft-cards/{card_id}/preview")
def preview_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.PatchPreviewOut | queries.PatchGroupPreviewOut:
    _, card, draft_pl = resolve_collab_draft_card(principal, session, card_id)
    if (
        mat_gid := queries.find_materialized_draft_goal_id(principal, session, card_id)
    ) is not None:
        raise HTTPException(
            409,
            {
                "code": "draft_card_already_materialized",
                "message": "该草稿卡已物化为项目，请直接编辑并提交该项目",
                "goal_id": str(mat_gid),
            },
        )
    single, group_in = queries.resolve_draft_card_request(
        principal, session, card, draft_pl
    )
    if group_in is not None:
        return queries.preview_goal_patch_group(principal, session, group_in)
    assert single is not None
    gid, ng, ops, note, allow_elastic = single
    return queries.preview_goal_patch(
        principal,
        session,
        queries.PatchPreviewInput(
            goal_id=gid, new_goal=ng, ops=ops, note=note, allow_elastic=allow_elastic
        ),
    )
