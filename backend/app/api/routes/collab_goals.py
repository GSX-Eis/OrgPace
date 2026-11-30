"""Read-only Goal/Work query and manual Goal creation routes."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlmodel import col, select

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.core.secrets import SecretUnavailable
from app.domains.bot import store as bot_store
from app.domains.bot.models import BotSession
from app.domains.collab import commit_gate, queries
from app.domains.collab import models as cm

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


def _extract_card(pl: object, cid: str) -> Mapping[str, Any] | None:
    if not isinstance(pl, Mapping):
        return None
    raw, key = pl.get("messages"), ("capacity_card", "collab_patch", cid)
    for m in reversed(raw if isinstance(raw, list) else [pl]):
        if (
            isinstance(m, Mapping)
            and (m.get("type"), m.get("kind"), m.get("card_id")) == key
        ):
            return m
    return None


@router.get("/draft-cards/{card_id}")
def get_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.DraftCardOut:
    vis = queries.require_draft_card_access(principal, session)
    BS, oid, eid = BotSession, principal.org_id, principal.employee_id
    od = (col(BS.last_activity_at).desc(), col(BS.id).desc())
    q = select(BS.id).where(BS.org_id == oid, BS.employee_id == eid).order_by(*od)
    best: tuple[datetime, UUID, Mapping[str, Any]] | None = None
    for sid in session.exec(q).all():
        try:
            msgs = bot_store.list_messages(session, principal, sid)
        except bot_store.BotSessionNotFound, SecretUnavailable, ValueError:
            continue
        except HTTPException as exc:
            if exc.status_code in {403, 404}:
                raise commit_gate.CollabNotFound("未找到该协作草稿卡") from exc
            raise
        for m in reversed(msgs):
            if m.role == "assistant" and (c := _extract_card(m.payload, str(card_id))):
                if best is None or (m.created_at, m.id) > best[:2]:
                    best = (m.created_at, m.id, c)
                break
    if best is None:
        raise commit_gate.CollabNotFound("未找到该协作草稿卡")
    return queries.get_draft_card(principal, session, card_id, best[2], vis)
