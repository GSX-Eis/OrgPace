"""CommitGate patch write, completion feedback, and collab policy settings routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

import pydantic
from fastapi import APIRouter, Header, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
)
from sqlmodel import col, select

from app.api.deps import SessionDep
from app.api.routes.collab_goals import resolve_collab_draft_card
from app.authz.deps import OrgPrincipalDep
from app.domains import scheduling_core as sc
from app.domains.bot import plan_tools
from app.domains.bot import schemas as bot_schemas
from app.domains.bot import store as bot_store
from app.domains.change_request.assignment_feedback import FeedbackInput
from app.domains.collab import (
    commit_gate,
    dispatch_engine,
    feedback,
    patch_codec,
    queries,
)
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.collab import settings as collab_settings
from app.i18n import tr

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


class PatchProposeInput(BaseModel):
    """Input payload for proposing or direct-committing a GraphPatch."""

    model_config = ConfigDict(extra="forbid")

    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
    kind: cm.PatchKind = cm.PatchKind.PROPOSE
    allow_elastic: StrictBool = False

    @pydantic.model_validator(mode="after")
    def _check_goal_target(self) -> PatchProposeInput:
        if (self.goal_id is None) == (self.new_goal is None):
            raise ValueError(tr("必须且只能提供已有计划或新建计划草稿"))
        return self


class PatchDecideInput(BaseModel):
    """Input payload for approving or rejecting a pending GraphPatch."""

    model_config = ConfigDict(extra="forbid")

    decision: cm.ApprovalDecision
    reason: str | None = Field(default=None, max_length=500)
    allow_elastic: StrictBool = False
    self_workload_percent: int | None = Field(default=None, strict=True, ge=0, le=100)

    @pydantic.field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @pydantic.model_validator(mode="after")
    def _require_reject_reason(self) -> PatchDecideInput:
        if self.decision == cm.ApprovalDecision.REJECTED and not self.reason:
            raise ValueError(tr("拒绝必须填写原因"))
        return self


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
    out = queries.get_patch_detail(
        principal, session, patch_row.id, include_alternatives=False
    )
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
            new_goal=body.new_goal,
            allow_elastic=body.allow_elastic,
            kind=body.kind,
        )

    return _run_patch_mutation(principal, session, _act)


@router.post("/patch-groups", status_code=201)
def propose_collab_patch_group(
    principal: OrgPrincipalDep, session: SessionDep, body: queries.PatchGroupInput
) -> queries.PatchGroupOut:
    collab_settings.require_enabled(principal, session)
    specs = [queries.decode_group_member_spec(m) for m in body.members]
    try:
        prs = commit_gate.propose_patch_group(
            principal, session, specs, allow_elastic=body.allow_elastic
        )
    except commit_gate.PatchFailed:
        session.commit()
        raise
    assert prs and prs[0].patch_group_id is not None
    out = queries.get_patch_group_detail(principal, session, prs[0].patch_group_id)
    session.commit()
    return out


def _assert_draft_preview_ok(
    pv: queries.PatchPreviewOut | queries.PatchGroupPreviewOut,
) -> None:
    if pv.verdict == "withheld" or pv.feasibility.withheld:
        msg = tr(
            "部分跨部门明细按隐私策略已扣留，暂无法确认方案是否满足全部约束，请前往网页协作工作台查看或调整后重试。"
        )
        raise commit_gate.PatchValidationFailed(msg, codes=("draft_preview_withheld",))
    if (
        not pv.committable
        or not pv.is_feasible
        or pv.hard_findings
        or pv.verdict != "feasible"
    ):
        raise commit_gate.PatchValidationFailed(
            tr("当前协作方案存在阻塞问题，暂无法生成确认卡，请先调整后重试。"),
            codes=tuple(pv.non_committable_codes) or ("draft_preview_blocked",),
        )


@router.post("/draft-cards/{card_id}/submit", status_code=201)
def submit_collab_draft_card(
    principal: OrgPrincipalDep, session: SessionDep, card_id: UUID
) -> queries.PatchOut | queries.PatchGroupOut:
    collab_settings.require_enabled(principal, session)
    _, card, draft_pl = resolve_collab_draft_card(principal, session, card_id)
    queries.draft_card_lock(session, principal.org_id, card_id)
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
        oid = principal.org_id
        fgid = uuid5(NAMESPACE_URL, f"orgpace-draft-card-group:{oid}:{card_id}")
        CG = cm.CollabPatch
        q = select(CG).where(CG.org_id == oid, CG.patch_group_id == fgid)
        if existing := list(
            session.exec(q.order_by(col(CG.id)).with_for_update()).all()
        ):
            ok_st = (cm.PatchStatus.PENDING, cm.PatchStatus.COMMITTED)
            if all(r.status in ok_st for r in existing):
                return queries.get_patch_group_detail(principal, session, fgid)
            raise commit_gate.PatchConflict(
                "Draft card patch group has already been finalized"
            )
        pv = queries.preview_goal_patch_group(principal, session, group_in)
        _assert_draft_preview_ok(pv)
        specs = [queries.decode_group_member_spec(m) for m in group_in.members]
        try:
            commit_gate.propose_patch_group(
                principal,
                session,
                specs,
                allow_elastic=group_in.allow_elastic,
                patch_group_id=fgid,
            )
        except commit_gate.PatchFailed:
            session.commit()
            raise
        out = queries.get_patch_group_detail(principal, session, fgid)
        session.commit()
        return out

    assert single is not None
    gid, ng, ops, note, allow_elastic = single

    def _act() -> cm.CollabPatch:
        fixed_pid: UUID | None = None
        if ng is not None:
            oid, cg = principal.org_id, commit_gate
            fixed_pid = cg._draft_card_patch_uuid(oid, card_id)
            if (
                ex := cg._lock_opt(session, cm.CollabPatch, oid, fixed_pid)
            ) is not None:
                if ex.status in (cm.PatchStatus.PENDING, cm.PatchStatus.COMMITTED):
                    return ex
                raise cg.PatchConflict("Draft card patch has already been finalized")
        pv_in = queries.PatchPreviewInput(
            goal_id=gid, new_goal=ng, ops=ops, note=note, allow_elastic=allow_elastic
        )
        _assert_draft_preview_ok(queries.preview_goal_patch(principal, session, pv_in))
        dec = patch_codec.decode_patch(ops)
        if note and not dec.note:
            dec = sc.GraphPatch(ops=dec.ops, note=note)
        return commit_gate.propose_patch(
            principal,
            session,
            gid,
            dec,
            new_goal=ng,
            allow_elastic=allow_elastic,
            kind=cm.PatchKind.PROPOSE,
            patch_id=fixed_pid,
        )

    return _run_patch_mutation(principal, session, _act)


@router.post("/goals/{goal_id}/publish")
def publish_collab_goal(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    body: queries.PublishPlanInput,
) -> queries.PublishPlanOut:
    collab_settings.require_enabled(principal, session)
    res = queries.publish_goal(principal, session, goal_id, body)
    session.commit()
    return res


@router.post("/patches/{patch_id}/decide")
def decide_collab_patch(
    principal: OrgPrincipalDep,
    session: SessionDep,
    patch_id: UUID,
    body: PatchDecideInput,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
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
            self_workload_percent=body.self_workload_percent,
            idempotency_key=idempotency_key,
        ),
    )


@router.post("/patches/{patch_id}/adjust-request")
def request_collab_patch_adjust(
    principal: OrgPrincipalDep,
    session: SessionDep,
    patch_id: UUID,
    body: queries.PatchAdjustRequestInput,
) -> queries.PatchOut:
    collab_settings.require_enabled(principal, session)
    res = queries.request_patch_adjust(principal, session, patch_id, body)
    session.commit()
    return res


@router.post("/patches/{patch_id}/withdraw")
def withdraw_collab_patch(
    principal: OrgPrincipalDep, session: SessionDep, patch_id: UUID
) -> queries.PatchOut:
    return _run_patch_mutation(
        principal,
        session,
        lambda: commit_gate.withdraw_patch(principal, session, patch_id),
    )


@router.post("/works/{work_id}/complete")
def complete_collab_work(
    principal: OrgPrincipalDep, session: SessionDep, work_id: UUID
) -> queries.GoalWorkOut:
    res = dispatch_engine.complete_work(principal, session, work_id)
    session.commit()
    return res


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


class PlanAiApplyInput(BaseModel):
    """Web-only confirmation or cancellation for an AI plan diff/compare card."""

    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    card_id: UUID
    action: Literal["confirm", "cancel"] = "confirm"
    option_key: Literal["fastest", "balanced", "mentoring"] | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=1)
    allow_elastic: StrictBool = False


class PlanAiApplyOut(BaseModel):
    status: Literal["confirmed", "cancelled"]
    goal: queries.GoalDetail | None = None
    highlighted_work_ids: list[UUID] = Field(default_factory=list)


class StuckActionPreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    work_id: UUID
    action: Literal["delay_next_stage", "add_person", "shift_week"]
    exclude_candidate_ids: list[UUID] = Field(default_factory=list)


@router.post("/goals/{goal_id}/stuck-actions/preview")
def preview_stuck_action(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    body: StuckActionPreviewInput,
) -> bot_schemas.PlanChangeCard:
    collab_settings.require_enabled(principal, session)
    detail = queries.require_goal_plan_access(principal, session, goal_id)
    if not detail.can_manage:
        raise cp.CollabForbidden("仅项目负责人或管辖经理可处理进行中卡住项")
    bot_sess = bot_store.get_session(session, principal, body.session_id, lock=True)
    card = plan_tools.preview_stuck_action(
        session,
        principal,
        bot_sess,
        goal_id,
        body.work_id,
        body.action,
        exclude_candidate_ids=body.exclude_candidate_ids,
    )
    session.commit()
    return card


@router.post("/goals/{goal_id}/ai-changes/apply")
def apply_plan_ai_changes(
    principal: OrgPrincipalDep,
    session: SessionDep,
    goal_id: UUID,
    body: PlanAiApplyInput,
) -> PlanAiApplyOut:
    collab_settings.require_enabled(principal, session)
    detail = queries.require_goal_plan_access(principal, session, goal_id)
    bot_sess, raw_pl = bot_store.resolve_plan_patch_card(
        session, principal, body.session_id, body.card_id, goal_id=goal_id
    )
    if body.action == "cancel":
        bot_store.append_message(
            session,
            bot_sess,
            "assistant",
            {"messages": [], "cancelled_card_id": str(body.card_id)},
        )
        session.commit()
        return PlanAiApplyOut(status="cancelled")
    if isinstance(raw_active := raw_pl.get("active_ops"), dict):
        if not detail.can_manage:
            raise cp.CollabForbidden("仅项目负责人或管辖经理可修改进行中计划")
        pl_rev = raw_pl.get("expected_revision")
        if (
            body.expected_revision is not None
            and isinstance(pl_rev, int)
            and body.expected_revision != pl_rev
        ):
            raise HTTPException(409, tr("计划已被更新，请让 AI 重新生成修改确认卡"))
        exp_rev = pl_rev if isinstance(pl_rev, int) else body.expected_revision
        commit_gate.apply_active_plan_changes(
            principal,
            session,
            goal_id,
            raw_active,
            expected_revision=exp_rev,
            allow_elastic=body.allow_elastic,
        )
        updated = queries.get_goal_detail(principal, session, goal_id, plan_scope=True)
    else:
        if isinstance(raw_patch := raw_pl.get("patch"), dict):
            patch_dict = dict(raw_patch)
        elif isinstance(raw_opts := raw_pl.get("options"), dict):
            if body.option_key is None or not isinstance(
                sel := raw_opts.get(body.option_key), dict
            ):
                raise HTTPException(422, tr("请选择有效的排法方案后再确认"))
            patch_dict = dict(sel)
        else:
            raise HTTPException(404, tr("未找到可应用的计划修改数据"))
        patch_in = queries.GoalPatchInput.model_validate(patch_dict)
        if (
            body.expected_revision is not None
            and patch_in.expected_revision is not None
            and body.expected_revision != patch_in.expected_revision
        ):
            raise HTTPException(409, tr("计划已被更新，请让 AI 重新生成修改确认卡"))
        updated = queries.update_goal(principal, session, goal_id, patch_in)
    confirm_payload: dict[str, JsonValue] = {
        "messages": [],
        "confirmed_card_id": str(body.card_id),
    }
    if body.option_key is not None:
        confirm_payload["confirmed_option_key"] = body.option_key
    bot_store.append_message(session, bot_sess, "assistant", confirm_payload)
    session.commit()
    raw_hl = raw_pl.get("highlighted_work_ids")
    hl_ids = [UUID(str(x)) for x in raw_hl] if isinstance(raw_hl, list) else []
    return PlanAiApplyOut(status="confirmed", goal=updated, highlighted_work_ids=hl_ids)
