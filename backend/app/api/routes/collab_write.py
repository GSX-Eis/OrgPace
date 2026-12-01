"""CommitGate patch write, completion feedback, and collab policy settings routes."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    field_validator,
)

from app.api.deps import SessionDep
from app.api.routes.collab_goals import resolve_collab_draft_card
from app.authz.deps import OrgPrincipalDep
from app.domains import scheduling_core as sc
from app.domains.change_request.assignment_feedback import FeedbackInput
from app.domains.collab import commit_gate, feedback, patch_codec, queries
from app.domains.collab import models as cm
from app.domains.collab import settings as collab_settings

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


class PatchProposeInput(BaseModel):
    """Input payload for proposing or direct-committing a GraphPatch."""

    model_config = ConfigDict(extra="forbid")

    goal_id: UUID
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
    kind: cm.PatchKind = cm.PatchKind.PROPOSE
    allow_elastic: StrictBool = False


class PatchDecideInput(BaseModel):
    """Input payload for approving or rejecting a pending GraphPatch."""

    model_config = ConfigDict(extra="forbid")

    decision: cm.ApprovalDecision
    reason: str | None = Field(default=None, max_length=500)
    allow_elastic: StrictBool = False

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class CommitmentTaskLinkInput(BaseModel):
    """Input payload for linking or unlinking a Task on a commitment."""

    model_config = ConfigDict(extra="forbid")
    task_id: UUID | None = None


def _run_patch_mutation(
    principal: OrgPrincipalDep,
    session: SessionDep,
    action: Callable[[], cm.CollabPatch],
) -> queries.PatchOut:
    collab_settings.require_enabled(principal, session)
    try:
        patch_row = action()
    except commit_gate.PatchFailed:
        # Persist FAILED status and audit record before returning HTTP 409.
        session.commit()
        raise
    out = queries.get_patch_detail(principal, session, patch_row.id)
    session.commit()
    return out


@router.post("/patches", status_code=201)
def propose_collab_patch(
    principal: OrgPrincipalDep, session: SessionDep, body: PatchProposeInput
) -> queries.PatchOut:
    def _act() -> cm.CollabPatch:
        dec = patch_codec.decode_patch(body.ops)
        if body.note and not dec.note:
            dec = sc.GraphPatch(ops=dec.ops, note=body.note)
        return commit_gate.propose_patch(
            principal,
            session,
            body.goal_id,
            dec,
            allow_elastic=body.allow_elastic,
            kind=body.kind,
        )

    return _run_patch_mutation(principal, session, _act)


@router.post("/draft-cards/{card_id}/submit", status_code=201)
def submit_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.PatchOut:
    _, card, draft_pl = resolve_collab_draft_card(principal, session, card_id)
    gid, ops, note, allow_elastic = queries.resolve_draft_card_payload(
        principal, session, card, draft_pl
    )

    def _act() -> cm.CollabPatch:
        dec = patch_codec.decode_patch(ops)
        if note and not dec.note:
            dec = sc.GraphPatch(ops=dec.ops, note=note)
        return commit_gate.propose_patch(
            principal,
            session,
            gid,
            dec,
            allow_elastic=allow_elastic,
            kind=cm.PatchKind.PROPOSE,
        )

    return _run_patch_mutation(principal, session, _act)


@router.post("/patches/{patch_id}/decide")
def decide_collab_patch(
    principal: OrgPrincipalDep,
    session: SessionDep,
    patch_id: UUID,
    body: PatchDecideInput,
) -> queries.PatchOut:
    return _run_patch_mutation(
        principal,
        session,
        lambda: commit_gate.decide_patch(
            principal,
            session,
            patch_id,
            decision=body.decision,
            reason=body.reason,
            allow_elastic=body.allow_elastic,
        ),
    )


@router.post("/patches/{patch_id}/withdraw")
def withdraw_collab_patch(
    principal: OrgPrincipalDep, session: SessionDep, patch_id: UUID
) -> queries.PatchOut:
    return _run_patch_mutation(
        principal,
        session,
        lambda: commit_gate.withdraw_patch(principal, session, patch_id),
    )


@router.post("/commitments/{commitment_id}/complete")
def complete_collab_commitment(
    principal: OrgPrincipalDep, session: SessionDep, commitment_id: UUID
) -> queries.GoalCommitmentOut:
    collab_settings.require_enabled(principal, session)
    c, emp = feedback.complete_commitment(principal, session, commitment_id)
    out = queries.commitment_out(principal, session, c, emp)
    session.commit()
    return out


@router.put("/commitments/{commitment_id}/task")
def link_collab_commitment_task(
    principal: OrgPrincipalDep,
    session: SessionDep,
    commitment_id: UUID,
    body: CommitmentTaskLinkInput,
) -> queries.GoalCommitmentOut:
    collab_settings.require_enabled(principal, session)
    c, emp = feedback.link_commitment_task(
        principal, session, commitment_id, body.task_id
    )
    out = queries.commitment_out(principal, session, c, emp)
    session.commit()
    return out


@router.post("/commitments/{commitment_id}/feedback", status_code=201)
def create_commitment_feedback(
    principal: OrgPrincipalDep,
    session: SessionDep,
    commitment_id: UUID,
    body: FeedbackInput,
) -> UUID:
    collab_settings.require_enabled(principal, session)
    request_id = feedback.submit_commitment_feedback(
        principal, session, commitment_id, body
    )
    session.commit()
    return request_id


@router.get("/settings")
def get_collab_settings(
    principal: OrgPrincipalDep, session: SessionDep
) -> collab_settings.CollabSettingsOut:
    return collab_settings.read_collab_settings(principal, session)


@router.put("/settings")
def put_collab_settings(
    principal: OrgPrincipalDep,
    session: SessionDep,
    body: collab_settings.CollabSettingsInput,
) -> collab_settings.CollabSettingsOut:
    result = collab_settings.save_collab_settings(principal, session, body)
    session.commit()
    return result
