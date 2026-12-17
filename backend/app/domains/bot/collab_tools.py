"""Six orthogonal scheduling-graph primitive tools for the Bot assistant."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import date, datetime
from typing import Annotated, Any, Literal, Self, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from sqlmodel import Session, col, or_, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.base import utc_now
from app.domains.bot import schemas as s
from app.domains.capability import service as cap_service
from app.domains.capacity import calendar
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import (
    commit_gate,
    graph_store,
    outputs,
    patch_codec,
    queries,
    rt_feedback,
)
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org import models as om
from app.i18n import tr

_WORK_K = {
    "execution": "协同执行",
    "co_design": "联合共创",
    "review_mentoring": "老带新结对指导",
    "verification": "验收核对",
}
_REL_K = {
    "finish_to_start": "前置完成后开始",
    "start_to_start": "同步开始",
    "co_create": "老带新结对共创",
    "mentor_review": "老带新结对建议",
    "handoff": "工作交接协作",
    "parallel": "并行协作",
}
_FB_K = {
    "leave": "请假影响提示",
    "load_change": "负荷调整",
    "work_delay": "延期影响提示",
    "person_offboard": "人员离职调整",
}
_SOFT_K = {
    "unverified_capability_with_mentor": "老带新结对建议：已安排资深协作者带教",
    "unverified_capability_solo": "能力提示：存在待核实或未达到建议等级的能力要求",
    "elastic_quota_used": "负荷调整：需动用弹性空间",
    "forecast_basis_used": "负荷参考：部分周次基于系统预测基线估算",
}
_STATIC_OP = {
    "remove_relation": "解除协作或先后顺序关联",
    "remove_commitment": "取消一项协作参与安排",
}
_sanitize_note = queries.sanitize_collab_display


class InspectPeopleInput(outputs.FeasibilityInput):
    min_evidence_count: int = Field(default=0, strict=True, ge=0, le=1000)


class InspectGraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    patch_id: UUID | None = None
    status: cm.GoalStatus | None = None
    include_patches: StrictBool = True
    pending_for_me: StrictBool = False
    rt_event: str | None = Field(default=None, min_length=1, max_length=64)


def _parse_iso_date(value: object) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if (
        isinstance(value, str)
        and len(value) == 10
        and value[4] == "-"
        and value[7] == "-"
    ):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("YYYY-MM-DD") from exc
    raise ValueError("YYYY-MM-DD")


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]
_NonEmptyStr = Annotated[str, Field(min_length=1)]
_WorkKindLiteral = Literal["execution", "co_design", "review_mentoring", "verification"]
_RelTypeLiteral = Literal["work_dependency", "person_collaboration"]
_RelKindLiteral = Literal[
    "finish_to_start",
    "start_to_start",
    "co_create",
    "mentor_review",
    "handoff",
    "parallel",
]
_FeedbackKindLiteral = Literal["leave", "load_change", "work_delay", "person_offboard"]
_WORK_DEP_KINDS = frozenset({"finish_to_start", "start_to_start"})
_PERSON_COLLAB_KINDS = frozenset({"co_create", "mentor_review", "handoff", "parallel"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CapabilityReqSpec(_Strict):
    key: _NonEmptyStr
    minimum_level: _NonEmptyStr
    required: StrictBool = True


class WorkSpec(_Strict):
    work_id: _NonEmptyStr
    goal_id: _NonEmptyStr
    title: str
    deliverable: str
    window_start: IsoDate
    window_end: IsoDate
    required_capabilities: list[CapabilityReqSpec] = Field(default_factory=list)
    work_kind: _WorkKindLiteral = "execution"
    parent_work_id: str | None = Field(default=None, min_length=1)
    headcount: int = Field(default=1, strict=True, ge=1)
    allocation_percent: int | None = Field(default=None, strict=True, ge=1, le=100)


class RelationSpec(_Strict):
    relation_id: _NonEmptyStr
    relation_type: _RelTypeLiteral
    source_id: _NonEmptyStr
    target_id: _NonEmptyStr
    kind: _RelKindLiteral
    work_id: str | None = Field(default=None, min_length=1)
    work_title: str | None = None
    source_work_title: str | None = None
    target_work_title: str | None = None
    source_person_name: str | None = None
    target_person_name: str | None = None

    @model_validator(mode="after")
    def _check_relation_shape(self) -> RelationSpec:
        if self.relation_type == "work_dependency":
            if self.kind not in _WORK_DEP_KINDS or self.work_id is not None:
                raise ValueError("work_dependency_invalid")
        elif self.kind not in _PERSON_COLLAB_KINDS or not self.work_id:
            raise ValueError("person_collaboration_invalid")
        return self


class CommitmentSpec(_Strict):
    commitment_id: _NonEmptyStr
    person_id: _NonEmptyStr
    work_id: _NonEmptyStr
    allocation_percent: int = Field(strict=True, ge=1)
    start_date: IsoDate
    end_date: IsoDate
    role_in_work: _NonEmptyStr = "execution"
    person_name: str | None = None
    work_title: str | None = None


class AddWorkOp(_Strict):
    op: Literal["add_work"]
    work: WorkSpec


class RemoveWorkOp(_Strict):
    op: Literal["remove_work"]
    work_id: _NonEmptyStr
    work_title: str | None = None


class SplitWorkOp(_Strict):
    op: Literal["split_work"]
    source_work_id: _NonEmptyStr
    new_works: list[WorkSpec] = Field(min_length=1)
    new_relations: list[RelationSpec] = Field(default_factory=list)
    new_commitments: list[CommitmentSpec] = Field(default_factory=list)
    work_title: str | None = None


class MergeWorksOp(_Strict):
    op: Literal["merge_works"]
    source_work_ids: list[_NonEmptyStr] = Field(min_length=2)
    merged_work: WorkSpec
    new_relations: list[RelationSpec] = Field(default_factory=list)
    new_commitments: list[CommitmentSpec] = Field(default_factory=list)
    source_work_titles: list[str] | None = None


class ShiftWorkWindowOp(_Strict):
    op: Literal["shift_work_window"]
    work_id: _NonEmptyStr
    delta_days: int = Field(strict=True)
    shift_commitments: StrictBool = True
    work_title: str | None = None


class AddRelationOp(_Strict):
    op: Literal["add_relation"]
    relation: RelationSpec


class RemoveRelationOp(_Strict):
    op: Literal["remove_relation"]
    relation_id: _NonEmptyStr


class UpsertCommitmentOp(_Strict):
    op: Literal["upsert_commitment"]
    commitment: CommitmentSpec


class RemoveCommitmentOp(_Strict):
    op: Literal["remove_commitment"]
    commitment_id: _NonEmptyStr


_FEEDBACK_REQ: dict[str, tuple[str, ...]] = {
    "leave": ("person_id", "week_start", "capacity_deduction_percent"),
    "load_change": ("person_id", "week_start", "other_percent"),
    "work_delay": ("work_id", "delay_days"),
    "person_offboard": ("person_id",),
}


class InjectRTFeedbackOp(_Strict):
    op: Literal["inject_rt_feedback"]
    kind: _FeedbackKindLiteral
    person_id: str | None = Field(default=None, min_length=1)
    work_id: str | None = Field(default=None, min_length=1)
    week_start: IsoDate | None = None
    capacity_deduction_percent: int | None = Field(default=None, strict=True, ge=0)
    other_percent: int | None = Field(default=None, strict=True, ge=0, le=200)
    delay_days: int | None = Field(default=None, strict=True, ge=0)
    shift_commitments: StrictBool = True
    work_title: str | None = None
    person_name: str | None = None

    @model_validator(mode="after")
    def _check_feedback_fields(self) -> InjectRTFeedbackOp:
        missing = [f for f in _FEEDBACK_REQ[self.kind] if getattr(self, f) is None]
        if missing:
            raise ValueError(f"feedback_missing:{self.kind}:{','.join(missing)}")
        return self


class PatchMetaOp(_Strict):
    op: Literal["patch_meta"]
    note: str | None = None
    allow_elastic: StrictBool | None = None

    @model_validator(mode="after")
    def _check_meta_fields(self) -> PatchMetaOp:
        if self.note is None and self.allow_elastic is None:
            raise ValueError("patch_meta_empty")
        return self


CollabPatchOp = Annotated[
    AddWorkOp
    | RemoveWorkOp
    | SplitWorkOp
    | MergeWorksOp
    | ShiftWorkWindowOp
    | AddRelationOp
    | RemoveRelationOp
    | UpsertCommitmentOp
    | RemoveCommitmentOp
    | InjectRTFeedbackOp
    | PatchMetaOp,
    Field(discriminator="op"),
]


def _check_patch_meta_first(ops: list[CollabPatchOp]) -> list[CollabPatchOp]:
    for idx, op in enumerate(ops):
        if isinstance(op, PatchMetaOp) and idx != 0:
            raise ValueError(f"patch_meta_not_first:{idx}")
    return ops


_OpsList = Annotated[list[CollabPatchOp], AfterValidator(_check_patch_meta_first)]
_RequiredOpsList = Annotated[
    list[CollabPatchOp],
    Field(min_length=1),
    AfterValidator(_check_patch_meta_first),
]

_OP_TAGS = frozenset(patch_codec._OP_NAMES.values()) | {"patch_meta"}
_ALLOWED_OP_LIST = ", ".join(sorted(patch_codec._OP_NAMES.values()))


class AnalyzeOutputInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: Literal["schedule", "workload", "dependency"]
    goal_ids: list[UUID] | None = None
    person_ids: list[UUID] | None = None
    window_start: date | None = None
    window_end: date | None = None
    allow_elastic: StrictBool = False
    sandbox_patch_id: UUID | None = None
    ops: _OpsList | None = None
    delay_work_id: UUID | None = None
    delay_days: int | None = Field(default=None, strict=True, ge=0)


class PatchGroupMemberToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: _RequiredOpsList
    note: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _check_target(self) -> PatchGroupMemberToolInput:
        if (self.goal_id is None) == (self.new_goal is None):
            raise ValueError(tr("必须且只能提供已有计划或新建计划草稿"))
        return self


class _PatchToolInputBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: _OpsList | None = None
    members: list[PatchGroupMemberToolInput] | None = Field(
        default=None, min_length=2, max_length=10
    )
    note: str = Field(default="", max_length=1000)
    allow_elastic: StrictBool = False

    @model_validator(mode="after")
    def _check_mode(self) -> Self:
        if sum(x is not None for x in (self.goal_id, self.new_goal, self.members)) != 1:
            raise ValueError(
                tr("必须且只能提供已有计划、新建计划草稿或一起调整的成员列表")
            )
        if self.members is not None and self.ops is not None:
            raise ValueError(tr("一起调整模式请在各成员内提供 ops"))
        if self.members is None and not self.ops:
            raise ValueError(tr("协作方案未包含任何实际调整"))
        return self


class ProposeGraphPatchInput(_PatchToolInputBase):
    model_config = ConfigDict(extra="forbid", title="CollabPlanProposalInput")


class SolveScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID
    allow_elastic: StrictBool = False
    max_delay_weeks: int = Field(default=8, strict=True, ge=0, le=26)
    timeout_seconds: float = Field(default=5.0, gt=0.1, le=15.0)


class SubmitPatchForConfirmationInput(_PatchToolInputBase):
    patch_id: UUID | None = None

    @model_validator(mode="after")
    def _check_patch_id_scope(self) -> SubmitPatchForConfirmationInput:
        if self.patch_id is not None and self.goal_id is None:
            raise ValueError(tr("仅已有项目计划支持指定 patch_id"))
        return self


_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "inspect_people",
        "按多维能力、经验记录数与指定时间窗周空闲查询候选人，严格受企业可见性与跨部门隐藏规则约束。",
        InspectPeopleInput,
    ),
    (
        "inspect_graph",
        "只读查询项目计划、工作项、协作关联、承诺与待确认提议摘要（可带 goal_id 与 rt_event 读取授权后的预警只读上下文），员工拒绝理由仅本人可见，其他人看到未达成。",
        InspectGraphInput,
    ),
    (
        "analyze_output",
        "按需输出排期 schedule、负荷 workload 或依赖与如果延期会怎样 dependency（仅 dependency 支持只读推演，纯只读）。",
        AnalyzeOutputInput,
    ),
    (
        "propose_graph_patch",
        "预检已有计划、新建计划草稿（new_goal）或跨项目一起调整（members）的动态拆活、老带新结对建议与缺人诊断，纯只读不落库。",
        ProposeGraphPatchInput,
    ),
    (
        "solve_schedule",
        "对指定计划的多项工作联合求解排期建议方案，仅预检不落库，超时或无解如实回报。",
        SolveScheduleInput,
    ),
    (
        "submit_patch_for_confirmation",
        "二次校验单个计划、新建计划草稿（new_goal）或跨项目一起调整（members）方案并生成大白话网页确认卡，绝不替员工或经理写入承诺或审批决定。",
        SubmitPatchForConfirmationInput,
    ),
)
COLLAB_INPUT_MODELS = {k: m for k, _, m in _SPECS}
COLLAB_COORDINATION_FUNCTIONS: dict[str, dict[str, JsonValue]] = {
    k: {"description": d, "parameters": m.model_json_schema()} for k, d, m in _SPECS
}


def _dump[T](val: T, tp: type[T]) -> JsonValue:
    return cast(JsonValue, TypeAdapter(tp).dump_python(val, mode="json"))


def _uid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw)) if raw is not None else None
    except ValueError:
        return None


def _uid_str(v: object) -> str | None:
    return str(u) if (u := _uid(v)) is not None else None


def _vis_and_emps(
    db: Session, p: Principal
) -> tuple[cp.VisibilityMode, dict[UUID, om.Employee]]:
    require_enabled(p, db)
    cs = CapacitySetting
    row = db.exec(select(cs).where(cs.org_id == p.org_id)).one_or_none()
    vm = row.visibility_mode if row else cp.VisibilityMode.DEPARTMENT_SCOPED
    emps = {
        e.id: e
        for e in db.exec(
            select(om.Employee).where(om.Employee.org_id == p.org_id)
        ).all()
    }
    return cp.VisibilityMode(vm), emps


def _can_view(p: Principal, vis: cp.VisibilityMode, emp: om.Employee | None) -> bool:
    return emp is not None and cp.VisibilityPolicy.can_view_person_detail(
        p,
        mode=vis,
        employee_org_id=emp.org_id,
        employee_id=emp.id,
        employee_department_id=emp.department_id,
    )


def _op_raw_pids(ops: Sequence[Any]) -> list[object]:
    raw: list[object] = []

    def rel(r: object) -> None:
        if isinstance(r, Mapping) and r.get("relation_type") == "person_collaboration":
            raw.extend((r.get("source_id"), r.get("target_id")))

    for op in ops:
        if not isinstance(op, Mapping):
            continue
        cm_r = op.get("commitment")
        raw.append(cm_r.get("person_id") if isinstance(cm_r, Mapping) else None)
        raw.append(op.get("person_id"))
        rel(op.get("relation"))
        for x in op.get("new_commitments") or ():
            raw.append(x.get("person_id") if isinstance(x, Mapping) else None)
        for x in op.get("new_relations") or ():
            rel(x)
    return raw


def _graph_eids(
    db: Session, org_id: UUID, gs: Sequence[Any] = (), ps: Sequence[Any] = ()
) -> set[str]:
    raw: list[object] = []
    uids = {g.owner_user_id for g in gs if g.owner_user_id} | {
        pt.proposed_by_user_id for pt in ps if pt.proposed_by_user_id
    }
    for g in gs:
        if isinstance(g, queries.GoalDetail):
            raw.extend(c.employee_id for c in g.commitments)
            for r in g.relations:
                raw.extend((r.source_employee_id, r.target_employee_id))
    for pt in ps:
        raw.extend(a.subject_employee_id for a in pt.approvals)
        uids.update(a.approver_user_id for a in pt.approvals if a.approver_user_id)
        raw.extend(_op_raw_pids(pt.ops))
    if uids:
        q = select(om.OrgMembership.employee_id).where(
            om.OrgMembership.org_id == org_id, col(om.OrgMembership.user_id).in_(uids)
        )
        raw.extend(db.exec(q).all())
    return {s for v in raw if (s := _uid_str(v))}


def _output_eids(res: Any) -> set[str]:
    raw: list[object] = list(getattr(res, "person_names", ()))
    if isinstance(res, outputs.ScheduleOutput):
        raw.extend(p.person_id for gs in res.goals for w in gs.works for p in w.people)
    elif isinstance(res, outputs.WorkloadOutput):
        rs: Sequence[Any] = (
            *res.person_weeks,
            *res.person_summaries,
            *res.visible_idle_people,
        )
        raw.extend(r.person_id for r in rs)
    elif isinstance(res, outputs.DependencyOutput):
        for r in res.person_collaborations:
            raw.extend((r.source_id, r.target_id))
        raw.extend(rc.person_id for rc in res.resource_conflicts)
        if res.diff_impact is not None:
            raw.extend(
                c.person_id for c in res.diff_impact.new_resource_conflict_chains
            )
    return {s for v in raw if (s := _uid_str(v))}


def _inspect_people(
    db: Session, p: Principal, b: InspectPeopleInput, on_r: Any
) -> JsonValue:
    fi = outputs.FeasibilityInput(**b.model_dump(exclude={"min_evidence_count"}))
    res = outputs.evaluate_feasibility(
        p, db, fi, min_evidence_count=b.min_evidence_count
    )
    if on_r is not None:
        on_r({str(vp.employee_id) for vp in res.visible_people})
    return _dump(res, outputs.FeasibilityOutput)


def _patch_dict(patch: queries.PatchOut) -> dict[str, JsonValue]:
    data = cast(dict[str, JsonValue], patch.model_dump(mode="json"))
    if isinstance(apps := data.get("approvals"), list):
        for item in apps:
            if isinstance(item, dict) and item.get("decision") == "not_reached":
                item["decision_label"], item["reason"] = tr("未达成"), None
    return data


_RT_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _resolve_rt_feedback_context(
    db: Session, p: Principal, goal_id: UUID | None, raw_token: str
) -> dict[str, JsonValue]:
    tok, II = raw_token.strip(), InboxItem
    clauses = []
    if p.user_id is not None:
        clauses.append(II.recipient_user_id == p.user_id)
    if p.employee_id is not None:
        clauses.append(II.recipient_employee_id == p.employee_id)
    if goal_id is None or not clauses or not _RT_TOKEN_RE.fullmatch(tok):
        raise commit_gate.CollabNotFound()
    q = select(II).where(
        II.org_id == p.org_id,
        II.kind == InboxKind.CAPACITY,
        II.target_type == rt_feedback.RT_FEEDBACK_TARGET_TYPE,
        II.target_id == goal_id,
        or_(*clauses),
    )
    rows = db.exec(q.order_by(col(II.created_at).desc(), col(II.id).desc())).all()
    for it in rows:
        g = rt_feedback.authorize_rt_feedback_item(db, it, p)
        if it.message.rpartition("rt_event=")[2].strip() == tok and g is not None:
            m0 = it.message.splitlines()[0] if it.message else ""
            me = it.message_en.splitlines()[0] if it.message_en else None
            return {
                "rt_event": tok,
                "goal_id": str(g.id),
                "goal_title": g.title,
                "alert_message": _sanitize_note(m0),
                "alert_message_en": _sanitize_note(me) if me else None,
                "created_at": it.created_at.isoformat(),
                "read_only": True,
            }
    raise commit_gate.CollabNotFound()


def _inspect_graph(
    db: Session, p: Principal, b: InspectGraphInput, on_r: Any
) -> JsonValue:
    rt_ctx: dict[str, JsonValue] | None = None
    if b.rt_event is not None:
        if b.patch_id is not None or b.goal_id is None:
            raise commit_gate.CollabNotFound()
        rt_ctx = _resolve_rt_feedback_context(db, p, b.goal_id, b.rt_event)
    if b.patch_id is not None:
        pt = queries.get_patch_detail(p, db, b.patch_id)
        if b.goal_id is not None and pt.goal_id != b.goal_id:
            raise commit_gate.CollabNotFound()
        if on_r is not None:
            on_r(_graph_eids(db, p.org_id, ps=(pt,)))
        return {"patch": _patch_dict(pt)}
    wp = b.include_patches or b.pending_for_me
    ps = (
        queries.list_patches(p, db, goal_id=b.goal_id, pending_for_me=b.pending_for_me)
        if wp
        else []
    )
    patches = cast(list[JsonValue], [_patch_dict(r) for r in ps])
    if b.goal_id is not None:
        det = queries.get_goal_detail(p, db, b.goal_id)
        if on_r is not None:
            on_r(_graph_eids(db, p.org_id, (det,), ps))
        res: dict[str, JsonValue] = {
            "goal": cast(JsonValue, det.model_dump(mode="json")),
            "patches": patches,
        }
        if rt_ctx is not None:
            res["rt_feedback_context"] = rt_ctx
        return res
    goals = queries.list_goals(p, db, status=b.status)
    if on_r is not None:
        on_r(_graph_eids(db, p.org_id, goals, ps))
    gs_out = cast(list[JsonValue], [g.model_dump(mode="json") for g in goals])
    return {"goals": gs_out, "patches": patches}


def _dump_ops(ops: Sequence[CollabPatchOp]) -> list[JsonValue]:
    return [
        cast(JsonValue, op.model_dump(mode="json", exclude_none=True)) for op in ops
    ]


def _analyze_output(
    db: Session, p: Principal, b: AnalyzeOutputInput, on_r: Any
) -> JsonValue:
    raw_ops = _dump_ops(b.ops) if b.ops is not None else None
    sb = (b.sandbox_patch_id, raw_ops, b.delay_work_id, b.delay_days)
    if b.view != "dependency" and any(v is not None for v in sb):
        return {"error": tr("仅 dependency 视图支持影响推演")}
    kw: dict[str, Any] = {
        f: getattr(b, f)
        for f in (
            "goal_ids",
            "person_ids",
            "window_start",
            "window_end",
            "allow_elastic",
        )
    }
    if b.view == "dependency":
        s_names = ("sandbox_patch_id", "sandbox_ops", "delay_work_id", "delay_days")
        kw |= dict(zip(s_names, sb, strict=True))
    mp: dict[str, tuple[Any, type[Any]]] = {
        "schedule": (outputs.get_schedule_output, outputs.ScheduleOutput),
        "workload": (outputs.get_workload_output, outputs.WorkloadOutput),
        "dependency": (outputs.get_dependency_output, outputs.DependencyOutput),
    }
    fn, out_t = mp[b.view]
    res = fn(p, db, **kw)
    if on_r is not None:
        on_r(_output_eids(res))
    return _dump(res, out_t)


def _plabel(
    raw: object, p: Principal, vis: cp.VisibilityMode, emps: Mapping[UUID, om.Employee]
) -> str:
    emp = emps.get(pid) if (pid := _uid(raw)) is not None else None
    if _can_view(p, vis, emp) and emp is not None:
        return emp.display_name
    return tr("其他部门成员（细节已隐藏）")


def _plain_op_summary(
    raw_ops: Sequence[JsonValue],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    wt: Mapping[str, str],
) -> list[str]:
    out, wt_map, wdef = list[str](), dict(wt), tr("工作项")

    def add_rel(r: Mapping[str, Any]) -> None:
        kind = tr(_REL_K.get(str(r.get("kind", "")), "协作关联"))
        if r.get("relation_type") == "person_collaboration":
            s_l = _plabel(r.get("source_id"), p, vis, emps)
            d_l = _plabel(r.get("target_id"), p, vis, emps)
            out.append(tr("{kind}：{src} 与 {dst}", kind=kind, src=s_l, dst=d_l))
        else:
            out.append(tr("调整工作先后顺序（{kind}）", kind=kind))

    def add_cmt(c: Mapping[str, Any]) -> None:
        pid = _uid(c.get("person_id"))
        emp = emps.get(pid) if pid is not None else None
        wk = wt_map.get(str(c.get("work_id", "")), tr("协作工作"))
        if bool(c.get("person_redacted")) or not _can_view(p, vis, emp):
            out.append(
                tr(
                    "协作邀请：{who} 参与「{work}」（其他部门的细节已隐藏）",
                    who=tr("其他部门成员（细节已隐藏）"),
                    work=wk,
                )
            )
            return
        who = emp.display_name if emp is not None else tr("其他部门成员（细节已隐藏）")
        sd, ed = str(c.get("start_date", "")), str(c.get("end_date", ""))
        out.append(
            tr(
                "协作邀请：{who} 参与「{work}」（{start} 至 {end}，投入 {pct}%）",
                who=who,
                work=wk,
                start=sd,
                end=ed,
                pct=c.get("allocation_percent", 0),
            )
        )

    def add_nested(raw: Mapping[str, Any]) -> None:
        for r in raw.get("new_relations") or ():
            if isinstance(r, Mapping):
                add_rel(r)
        for c in raw.get("new_commitments") or ():
            if isinstance(c, Mapping):
                add_cmt(c)

    for raw in raw_ops:
        if not isinstance(raw, Mapping):
            continue
        if raw.get("redacted") is True:
            out.append(tr("其他部门协作调整（细节已隐藏）"))
            continue
        op = raw.get("op")
        if isinstance(op, str) and op in _STATIC_OP:
            out.append(tr(_STATIC_OP[op]))
        elif op == "add_work" and isinstance(w := raw.get("work"), Mapping):
            k = tr(_WORK_K.get(str(w.get("work_kind", "execution")), "协作工作"))
            title = str(w.get("title", ""))
            if wid := w.get("work_id"):
                wt_map[str(wid)] = title
            out.append(tr("新增{kind}：{title}", kind=k, title=title))
        elif op == "remove_work":
            t = wt_map.get(str(raw.get("work_id", "")), wdef)
            out.append(tr("移除工作项：{title}", title=t))
        elif op == "split_work":
            nw, t = (
                raw.get("new_works"),
                wt_map.get(str(raw.get("source_work_id", "")), wdef),
            )
            cnt = len(nw) if isinstance(nw, list) else 0
            out.append(tr("将「{title}」拆分为 {count} 项协作工作", title=t, count=cnt))
            for item in nw if isinstance(nw, list) else ():
                if isinstance(item, Mapping) and (wid := item.get("work_id")):
                    wt_map[str(wid)] = str(item.get("title", ""))
            add_nested(raw)
        elif op == "merge_works" and isinstance(mw := raw.get("merged_work"), Mapping):
            title = str(mw.get("title", ""))
            if wid := mw.get("work_id"):
                wt_map[str(wid)] = title
            out.append(tr("合并为协作工作：{title}", title=title))
            add_nested(raw)
        elif op == "shift_work_window":
            t = wt_map.get(str(raw.get("work_id", "")), wdef)
            out.append(
                tr(
                    "调整「{title}」时间窗（{days} 天）",
                    title=t,
                    days=raw.get("delta_days", 0),
                )
            )
        elif op == "add_relation" and isinstance(rel := raw.get("relation"), Mapping):
            add_rel(rel)
        elif op == "upsert_commitment" and isinstance(
            c := raw.get("commitment"), Mapping
        ):
            add_cmt(c)
        elif op == "inject_rt_feedback":
            out.append(tr(_FB_K.get(str(raw.get("kind", "")), "实时变动")))
    return out


_OVERLOAD_CODES = frozenset({"over_capacity", "over_regular_cap", "elastic_quota_used"})
_PatchSpec = tuple[UUID | None, commit_gate.NewGoalDraftInput | None, list[JsonValue]]


def _adjacent_capabilities(db: Session, org_id: UUID) -> dict[str, set[str]]:
    try:
        schema = cap_service.get_schema(db, org_id)
    except cap_service.SchemaNotFound:
        return {}
    by_cat: dict[str, list[str]] = {}
    for c in cap_service.list_capabilities(db, org_id, schema.id):
        if c.category:
            by_cat.setdefault(c.category, []).append(c.key)
    return {k: set(ks) - {k} for ks in by_cat.values() if len(ks) > 1 for k in ks}


def _bn_person(emp: om.Employee | None, pid: str) -> dict[str, JsonValue]:
    return {
        "person_id": pid if emp else outputs.REDACTED_PERSON_ID,
        "person_name": emp.display_name if emp else None,
        "person_redacted": emp is None,
    }


def _diagnose_and_redact_bottlenecks(
    db: Session,
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    *,
    is_withheld: bool,
    allow_elastic: bool,
    members: Sequence[_PatchSpec],
) -> tuple[dict[str, JsonValue], set[str]]:
    """Run L0 diagnose_bottlenecks on sandbox graph and strictly redact."""
    ov_out, mc_out, dc_out = list[JsonValue](), list[JsonValue](), list[JsonValue]()
    if is_withheld:
        msg = tr("部分跨部门明细按隐私策略已扣留，暂不展示具体瓶颈人员明细。")
        return {
            "withheld": True,
            "has_redacted_cross_department": True,
            "has_redacted_mentee_candidates": False,
            "has_redacted_displaceable_commitments": False,
            "overloaded_people": ov_out,
            "mentee_candidates": mc_out,
            "displaceable_commitments": dc_out,
            "message": msg,
        }, set()

    is_grp, ngs, patches = len(members) > 1, [], []
    for i, (gid, ng, ops) in enumerate(members):
        salt = commit_gate._draft_goal_salt(is_grp, i)
        eg = gid or commit_gate._draft_goal_uuid(p.org_id, cast(Any, ng), salt=salt)
        if gid is None and ng is not None:
            ngs.append((eg, ng))
        dec = patch_codec.decode_patch(ops)
        dec = commit_gate._rebind_patch_goal(dec, eg) if gid is None else dec
        patches.append((eg, commit_gate._scope_temp_ids(i, dec) if is_grp else dec))

    eff_now = utc_now()
    eff_gids = [eg for eg, _ in patches]
    ew = [(n.target_start, n.target_end) for _, n in ngs]
    formal = graph_store.load_world_graph(
        db, p.org_id, include_pending_holds=False, now=eff_now, extra_goal_windows=ew
    )
    if ngs:
        nodes = tuple(
            sc.GoalNode(str(eg), n.title, n.target_start, n.target_end, n.priority)
            for eg, n in ngs
        )
        formal = replace(formal, goals=(*formal.goals, *nodes))
    after_formal = formal
    for _, dec in patches:
        after_formal = sc.apply_patch(after_formal, dec)
    pending, wg_other, cg = commit_gate._load_pending_snapshot(
        db, p.org_id, eff_gids, eff_now
    )
    g = commit_gate._overlay_pending_holds(
        eff_gids, after_formal, pending, wg_other, cg
    )

    adj, vis_eids = _adjacent_capabilities(db, p.org_id), set[str]()
    seen_ov, seen_mc, seen_dc = (
        dict[Any, dict[str, Any]](),
        dict[Any, dict[str, Any]](),
        dict[Any, dict[str, Any]](),
    )
    red = red_mc = red_dc = False
    ov_n = dict.fromkeys(
        "total_load regular_cap elastic_cap regular_excess_percent hard_excess_percent lower_bound".split()
    )
    dc_n = dict.fromkeys("commitment_id work_id allocation_percent".split()) | {
        "overlap_weeks": []
    }

    def _emp(raw_pid: str) -> om.Employee | None:
        emp = emps.get(pid) if (pid := _uid(raw_pid)) is not None else None
        return emp if _can_view(p, vis, emp) else None

    for eg, _ in patches:
        diag = sc.diagnose_bottlenecks(
            g, str(eg), allow_elastic=allow_elastic, adjacent_capabilities=adj
        )
        raw = cast(dict[str, list[dict[str, Any]]], _dump(diag, sc.BottleneckDiagnosis))
        for it in raw["overloaded_people"]:
            emp = _emp(pid := str(it["person_id"]))
            red = red or emp is None
            k = (pid, it["week_start"]) if emp else (it["week_start"], it["reason"])
            wids = sorted(set(it["work_ids"]))
            if k in seen_ov:
                seen_ov[k]["work_ids"] = sorted({*seen_ov[k]["work_ids"], *wids})
                continue
            it["work_ids"] = wids
            if emp:
                vis_eids.add(str(emp.id))
            else:
                it |= ov_n
            row = it | _bn_person(emp, pid)
            seen_ov[k] = row
            ov_out.append(cast(JsonValue, row))
        for it in raw["mentee_candidates"]:
            if (emp := _emp(pid := str(it["person_id"]))) is None:
                red = red_mc = True
                continue
            mk = (pid, it["required_capability"], it["match_kind"])
            aw_m = {str(w): int(f) for w, f in it["available_weeks"]}
            if mk in seen_mc:
                prev_mc = seen_mc[mk]
                merged_aw = {
                    x["week_start"]: x["free_percent"]
                    for x in prev_mc["available_weeks"]
                } | aw_m
                prev_mc["available_weeks"] = [
                    {"week_start": w, "free_percent": merged_aw[w]}
                    for w in sorted(merged_aw)
                ]
                continue
            vis_eids.add(str(emp.id))
            aw = [{"week_start": w, "free_percent": aw_m[w]} for w in sorted(aw_m)]
            mc_row = it | _bn_person(emp, pid) | {"available_weeks": aw}
            seen_mc[mk] = mc_row
            mc_out.append(cast(JsonValue, mc_row))
        for it in raw["displaceable_commitments"]:
            if "::hold::" in str(it["commitment_id"]):
                continue
            emp = _emp(pid := str(it["person_id"]))
            red, red_dc = red or emp is None, red_dc or emp is None
            dk = it["commitment_id"] if emp else (it["goal_id"], it["goal_priority"])
            if dk in seen_dc:
                if emp:
                    seen_dc[dk]["overlap_weeks"] = sorted(
                        {*seen_dc[dk]["overlap_weeks"], *it["overlap_weeks"]}
                    )
                continue
            if emp:
                vis_eids.add(str(emp.id))
                it["overlap_weeks"] = sorted(set(it["overlap_weeks"]))
            else:
                it |= dc_n
            dc_row = it | _bn_person(emp, pid)
            seen_dc[dk] = dc_row
            dc_out.append(cast(JsonValue, dc_row))

    return {
        "withheld": False,
        "has_redacted_cross_department": red,
        "has_redacted_mentee_candidates": red_mc,
        "has_redacted_displaceable_commitments": red_dc,
        "overloaded_people": ov_out,
        "mentee_candidates": mc_out,
        "displaceable_commitments": dc_out,
    }, vis_eids


def _format_loc(loc: Sequence[int | str]) -> str:
    parts: list[str] = []
    for item in loc:
        if isinstance(item, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{item}]"
            else:
                parts.append(f"[{item}]")
        elif item in _OP_TAGS and parts and parts[-1].endswith("]"):
            parts[-1] = f"{parts[-1]}({item})"
        else:
            parts.append(item)
    return ".".join(parts) or "ops"


def _format_ops_validation_error(exc: ValidationError) -> str:
    errs = exc.errors()
    ordered = [e for e in errs if "ops" in e.get("loc", ())] + [
        e for e in errs if "ops" not in e.get("loc", ())
    ]
    items: list[str] = []
    for err in ordered[:5]:
        loc, etype, ctx = err.get("loc", ()), err.get("type", ""), err.get("ctx") or {}
        if etype == "extra_forbidden" and loc:
            prefix = _format_loc(loc[:-1]) if len(loc) > 1 else "input"
            items.append(f"{prefix}: unexpected extra field(s); use schema fields only")
            continue
        path = _format_loc(loc) if loc else "input"
        raw_err = str(ctx.get("error", ""))
        if etype in ("missing", "union_tag_not_found"):
            target = f"{path}.op" if etype == "union_tag_not_found" else path
            items.append(f"{target}: missing required field")
        elif etype == "union_tag_invalid":
            items.append(f"{path}.op: unsupported op; allowed={_ALLOWED_OP_LIST}")
        elif etype == "literal_error":
            items.append(f"{path}: invalid value; allowed={ctx.get('expected', '')}")
        elif etype == "greater_than_equal":
            items.append(f"{path}: must be >= {ctx.get('ge', 0)}")
        elif etype == "less_than_equal":
            items.append(f"{path}: must be <= {ctx.get('le', 0)}")
        elif etype.startswith("date_") or (
            etype == "value_error" and "YYYY-MM-DD" in raw_err
        ):
            items.append(f"{path}: invalid date format; expected YYYY-MM-DD")
        elif etype == "value_error" and "work_dependency_invalid" in raw_err:
            items.append(
                f"{path}: work_dependency requires kind in finish_to_start/start_to_start and work_id=null"
            )
        elif etype == "value_error" and "person_collaboration_invalid" in raw_err:
            items.append(
                f"{path}: person_collaboration requires kind in co_create/mentor_review/handoff/parallel and non-empty work_id"
            )
        elif etype == "value_error" and "patch_meta_empty" in raw_err:
            items.append(f"{path}: patch_meta requires note or allow_elastic")
        elif etype == "value_error" and raw_err.startswith("patch_meta_not_first:"):
            idx = raw_err.split(":", 1)[1]
            items.append(
                f"{path}[{idx}](patch_meta): patch_meta is only allowed once as the first item ({path}[0])"
            )
        elif etype == "value_error" and raw_err.startswith("feedback_missing:"):
            _, kind, missing = raw_err.split(":", 2)
            items.append(
                f"{path}: kind={kind} requires {', '.join(missing.split(','))}"
            )
        else:
            items.append(f"{path}: invalid field type or value range")
    base = tr("协作方案格式有误，请核对后重试")
    return f"{base}: {'; '.join(items)}" if items else base


def _format_patch_invalid(exc: patch_codec.PatchInvalid) -> str:
    detail = exc.detail.strip() if isinstance(exc.detail, str) else ""
    base = tr("协作方案格式有误，请核对后重试")
    return f"{base}: {_sanitize_note(detail)}" if detail else base


def _run_preview(
    db: Session,
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    b: _PatchToolInputBase,
) -> tuple[
    queries.PatchPreviewOut | queries.PatchGroupPreviewOut,
    list[str],
    list[str],
    list[tuple[dict[str, JsonValue], ...]],
    set[str],
    list[_PatchSpec],
]:
    if b.members is not None:
        member_ops = [_dump_ops(m.ops) for m in b.members]
        spec_list: list[_PatchSpec] = [
            (m.goal_id, m.new_goal, m_ops)
            for m, m_ops in zip(b.members, member_ops, strict=True)
        ]
        pv_in: Any = queries.PatchGroupInput(
            members=[
                queries.PatchGroupMemberInput(
                    **m.model_dump(exclude={"ops"}), ops=m_ops
                )
                for m, m_ops in zip(b.members, member_ops, strict=True)
            ],
            allow_elastic=b.allow_elastic,
        )
        pv_fn: Any = queries.preview_goal_patch_group
    else:
        ops = _dump_ops(b.ops) if b.ops else []
        spec_list = [(b.goal_id, b.new_goal, ops)]
        pv_in = queries.PatchPreviewInput(
            **b.model_dump(exclude={"members", "ops", "patch_id"}), ops=ops
        )
        pv_fn = queries.preview_goal_patch
    try:
        pv: queries.PatchPreviewOut | queries.PatchGroupPreviewOut = pv_fn(p, db, pv_in)
    except patch_codec.PatchInvalid as exc:
        raise HTTPException(422, _format_patch_invalid(exc)) from None

    goals = [queries.get_goal_detail(p, db, g) if g else None for g, _, _ in spec_list]
    eids = {str(vp.employee_id) for vp in pv.feasibility.visible_people}
    ex_goals = [g for g in goals if g is not None]
    if ex_goals:
        eids |= _graph_eids(db, p.org_id, ex_goals)
    for _, _, m_ops in spec_list:
        for v in _op_raw_pids(m_ops):
            if (uid := _uid(v)) is not None and _can_view(p, vis, emps.get(uid)):
                eids.add(str(uid))
    if di := pv.diff_impact:
        eids.update(
            s for c in di.new_resource_conflict_chains if (s := _uid_str(c.person_id))
        )

    wt = {str(w.id): w.title for g in ex_goals for w in g.works}
    is_wh = pv.verdict == "withheld" or pv.feasibility.withheld
    g_titles, r_ms, plain = (
        list[str](),
        list[tuple[dict[str, JsonValue], ...]](),
        list[str](),
    )
    is_grp = len(spec_list) > 1
    for (_, ng, m_ops), g in zip(spec_list, goals, strict=True):
        gt = _sanitize_note(g.title if g else (ng.title if ng else ""))
        g_titles.append(gt)
        rm = [
            cast(Mapping[str, JsonValue], it) for it in m_ops if isinstance(it, Mapping)
        ]
        ro, _ = queries._redact_ops(rm, p, vis, emps, False, p.user_id, wt)
        r_ms.append(ro)
        if not is_wh:
            for ln in _plain_op_summary(ro, p, vis, emps, wt):
                plain.append(_sanitize_note(f"{gt}：{ln}" if is_grp else ln))
    if is_wh:
        plain = [tr("部分跨部门明细按隐私策略已扣留，暂不展示个人级调整摘要。")]
    return pv, plain, g_titles, r_ms, eids, spec_list


def _propose_graph_patch(
    db: Session, p: Principal, b: ProposeGraphPatchInput, on_read: Any
) -> JsonValue:
    vis, emps = _vis_and_emps(db, p)
    pv, plain, _, _, eids, spec_list = _run_preview(db, p, vis, emps, b)
    data = cast(dict[str, JsonValue], pv.model_dump(mode="json"))
    is_wh = pv.verdict == "withheld" or pv.feasibility.withheld
    if is_wh or any(
        f.code in _OVERLOAD_CODES for f in (*pv.hard_findings, *pv.soft_risks)
    ):
        bn_out, bn_eids = _diagnose_and_redact_bottlenecks(
            db,
            p,
            vis,
            emps,
            is_withheld=is_wh,
            allow_elastic=b.allow_elastic,
            members=spec_list,
        )
        eids |= bn_eids
        data["bottlenecks"] = cast(JsonValue, bn_out)
    if on_read is not None:
        on_read(eids)
    data["plain_summary"] = cast(JsonValue, plain)
    return data


def _relevant_cap_keys(
    g: sc.WorldGraph, pnode: sc.PersonNode | None, work: sc.WorkNode | None
) -> set[str]:
    if pnode is None:
        return set()
    if work is None or not work.required_capabilities:
        return {c.key for c in pnode.capabilities if c.status != "unverified"}
    req_only = [r for r in work.required_capabilities if r.required]
    target = req_only if req_only else work.required_capabilities
    return {r.key for r in target if g.person_satisfies_requirement(pnode, r)}


def _solve_resp(gid: UUID, status: str, msg: str, **kw: Any) -> dict[str, JsonValue]:
    base: dict[str, JsonValue] = {
        "goal_id": str(gid),
        "status": status,
        "withheld": False,
        "has_redacted_cross_department": False,
        "filled_work_ids": [],
        "unfilled_work_ids": [],
        "total_delay_weeks": None,
        "schedule_phases": [],
        "work_shifts": [],
        "assignments": [],
        "suggested_ops": [],
        "message": tr(msg),
    }
    return base | kw


def _solve_schedule(
    db: Session, p: Principal, b: SolveScheduleInput, on_read: Any
) -> JsonValue:
    vis, emps = _vis_and_emps(db, p)
    CG, CP, VP = cm.CollabGoal, cp.CandidatePersonInput, cp.VisibilityPolicy
    if not db.exec(
        select(CG).where(CG.org_id == p.org_id, CG.id == b.goal_id)
    ).one_or_none():
        raise commit_gate.CollabNotFound()
    cap_srcs: dict[tuple[UUID, str], set[str]] = {}
    g = graph_store.load_world_graph(
        db,
        p.org_id,
        goal_ids=(b.goal_id,),
        include_pending_holds=True,
        cap_sources_out=cap_srcs,
    )
    try:
        res = sc.CpSatGraphSolver().solve(
            g,
            allow_elastic=b.allow_elastic,
            max_delay_weeks=b.max_delay_weeks,
            current_week=calendar.this_week(db, p.org_id),
            timeout_seconds=b.timeout_seconds,
        )
    except sc.SolverIncompleteError:
        if on_read is not None:
            on_read(set())
        return _solve_resp(
            b.goal_id,
            "incomplete",
            "联合求解超时或未找到满足全部约束的排期方案，未做任何写入。",
            unfilled_work_ids=[w.work_id for w in g.works],
        )
    before = {c.commitment_id for c in g.all_commitments()}
    new_c = [c for c in res.graph.commitments if c.commitment_id not in before]
    wmap = {w.work_id: w for w in g.works}
    awmap = {w.work_id: w for w in res.graph.works}
    filled_set = set(res.filled_work_ids)
    # Project every participant supporting filled works (existing + new) using matched-capability sources only.
    rel_keys: dict[UUID, set[str]] = {}
    for c in res.filled_subgraph().commitments:
        if (eid := _uid(c.person_id)) is not None and eid in emps:
            rel_keys.setdefault(eid, set()).update(
                _relevant_cap_keys(g, g.person(c.person_id), wmap.get(c.work_id))
            )
    cands = [
        CP(
            employee_id=eid,
            employee_org_id=p.org_id,
            employee_department_id=emps[eid].department_id,
            display_name=emps[eid].display_name,
            independent_sources=tuple(
                sorted({s for ck in ks for s in cap_srcs.get((eid, ck), ())})
            ),
        )
        for eid, ks in rel_keys.items()
    ]
    phs = tuple(
        cp.SchedulePhase(
            start_date=w.window_start, end_date=w.window_end, label=w.title
        )
        for w in res.graph.works
        if w.work_id in filled_set
    )
    proj = VP.project_feasibility_for_viewer(
        p,
        org_id=p.org_id,
        mode=vis,
        conclusion="feasible" if not res.unfilled_work_ids else "partial",
        schedule_phases=phs,
        candidates=cands,
    )
    if on_read is not None:
        on_read({str(vp.employee_id) for vp in proj.visible_people})
    if proj.withheld:
        return _solve_resp(
            b.goal_id,
            "withheld",
            "部分跨部门明细按隐私策略已扣留，暂不展示具体求解方案。",
            withheld=True,
            has_redacted_cross_department=proj.has_redacted_cross_department,
        )
    shifts, s_ops = list[JsonValue](), list[dict[str, JsonValue]]()
    for wid, bw in wmap.items():
        if (aw := awmap.get(wid)) is not None and aw.window_start != bw.window_start:
            d = (aw.window_start - bw.window_start).days
            ns, ne = aw.window_start.isoformat(), aw.window_end.isoformat()
            shifts.append(
                {
                    "work_id": wid,
                    "title": bw.title,
                    "delta_days": d,
                    "new_window_start": ns,
                    "new_window_end": ne,
                }
            )
            s_ops.append(
                {
                    "op": "shift_work_window",
                    "work_id": wid,
                    "delta_days": d,
                    "shift_commitments": False,
                }
            )
    assigns: list[JsonValue] = []
    c_ops: list[dict[str, JsonValue]] = []
    seen_red: set[tuple[str, str]] = set()
    for c in new_c:
        emp = emps.get(eid) if (eid := _uid(c.person_id)) is not None else None
        wt = wmap[c.work_id].title if c.work_id in wmap else ""
        ok = _can_view(p, vis, emp) and emp is not None
        if not ok and (c.work_id, c.role_in_work) in seen_red:
            continue
        if not ok:
            # Deduplicate redacted role placeholders and clear timing/percent to prevent headcount/identity leaks.
            seen_red.add((c.work_id, c.role_in_work))
        sd = c.start_date.isoformat() if ok else None
        ed = c.end_date.isoformat() if ok else None
        assigns.append(
            {
                "work_id": c.work_id,
                "work_title": wt,
                "person_id": c.person_id if ok else outputs.REDACTED_PERSON_ID,
                "person_name": emp.display_name if ok and emp else None,
                "person_redacted": not ok,
                "allocation_percent": c.allocation_percent if ok else None,
                "start_date": sd,
                "end_date": ed,
                "role_in_work": c.role_in_work,
            }
        )
        if ok:
            cmt = {k: v for k, v in asdict(c).items() if k != "is_hold"}
            cmt |= {"start_date": sd, "end_date": ed}
            c_ops.append(
                {
                    "op": "upsert_commitment",
                    "commitment": cast(dict[str, JsonValue], cmt),
                }
            )
    sp_out: list[JsonValue] = [
        {
            "start_date": sp.start_date.isoformat(),
            "end_date": sp.end_date.isoformat(),
            "label": sp.label,
        }
        for sp in proj.schedule_phases
    ]
    red = proj.has_redacted_cross_department
    s_out: JsonValue = [] if red else [*s_ops, *c_ops]
    return _solve_resp(
        b.goal_id,
        "solved" if not res.unfilled_work_ids else "partial",
        "已生成排期建议，仅作推演展示，尚未做任何正式安排。",
        has_redacted_cross_department=proj.has_redacted_cross_department,
        filled_work_ids=list(res.filled_work_ids),
        unfilled_work_ids=list(res.unfilled_work_ids),
        total_delay_weeks=res.total_delay_weeks,
        schedule_phases=sp_out,
        work_shifts=shifts,
        assignments=assigns,
        suggested_ops=s_out,
    )


def _target_ref(
    gid: UUID | None, ng: commit_gate.NewGoalDraftInput | None
) -> dict[str, JsonValue]:
    if gid is not None:
        return {"goal_id": str(gid)}
    assert ng is not None
    d = ng.model_dump(mode="json") | {"title": _sanitize_note(ng.title)}
    if ng.description:
        d["description"] = _sanitize_note(ng.description)
    return {"new_goal": cast(dict[str, JsonValue], d)}


def _submit_patch_for_confirmation(
    db: Session,
    p: Principal,
    b: SubmitPatchForConfirmationInput,
    on_read: Callable[[set[str]], None] | None,
    *,
    cards: list[s.Message] | None = None,
) -> JsonValue:
    vis, emps = _vis_and_emps(db, p)
    preview, plain, goal_titles, red_members, eids, spec_list = _run_preview(
        db, p, vis, emps, b
    )
    if on_read is not None:
        on_read(eids)
    m_decs = [patch_codec.decode_patch(ops) for _, _, ops in spec_list]
    if any(not d.ops for d in m_decs):
        return {
            "error": tr(
                "协作方案未包含任何实际调整，请至少添加一项调整后再生成确认卡。"
            )
        }
    if b.patch_id is not None:
        pt, CP = queries.get_patch_detail(p, db, b.patch_id), cm.CollabPatch
        db_ops = db.exec(
            select(CP.ops).where(CP.org_id == p.org_id, CP.id == b.patch_id)
        ).one_or_none()
        bad_hold = (
            pt.hold_expires_at is None
            or commit_gate._utc(pt.hold_expires_at) <= utc_now()
        )
        if (
            pt.goal_id != b.goal_id
            or pt.status != cm.PatchStatus.PENDING
            or bad_hold
            or db_ops is None
            or patch_codec.decode_patch(db_ops).ops != m_decs[0].ops
        ):
            return {"error": tr("指定的协作提议不存在或已不可用，请核对后重试。")}
    if not preview.committable:
        return {
            "error": tr(
                "当前方案包含仅用于沙盒推演的实时变动模拟（如请假、调负荷或离职），无法提交为正式协作安排；请改用可落库的协作调整后重试。"
            ),
            "non_committable_codes": list(preview.non_committable_codes),
        }
    if preview.verdict == "withheld" or preview.feasibility.withheld:
        return {
            "error": tr(
                "部分跨部门明细按隐私策略已扣留，暂无法确认方案是否满足全部约束，请前往网页协作工作台查看或调整后重试。"
            ),
            "hard_findings": [],
            "withheld": True,
        }
    if (
        not preview.is_feasible
        or preview.hard_findings
        or preview.verdict != "feasible"
    ):
        return {
            "error": tr("当前协作方案存在阻塞问题，暂无法生成确认卡，请先调整后重试。"),
            "hard_findings": [f.model_dump(mode="json") for f in preview.hard_findings],
        }

    card_id, is_grp = uuid4(), b.members is not None
    raw_n = [m.note for m in b.members] if b.members is not None else [b.note]
    c_ms, d_ms = list[dict[str, JsonValue]](), list[dict[str, JsonValue]]()
    for (gid, ng, _), dec, r_ops, rn in zip(
        spec_list, m_decs, red_members, raw_n, strict=True
    ):
        mn = _sanitize_note(dec.note) or _sanitize_note(rn)
        t_pub = _target_ref(gid, queries.sanitize_new_goal(ng) if ng else None)
        co = list(
            queries.sanitize_public_ops(
                [op for op in r_ops if op.get("op") != "patch_meta"]
            )
        )
        enc = patch_codec.encode_patch(
            sc.GraphPatch(ops=dec.ops, note=mn), allow_elastic=b.allow_elastic
        )
        c_ms.append({**t_pub, "ops": cast(list[JsonValue], co), "note": mn})
        d_ms.append(
            {**_target_ref(gid, ng), "ops": cast(list[JsonValue], enc), "note": mn}
        )

    clean_note = _sanitize_note(b.note) if is_grp else str(c_ms[0]["note"])
    title_str = _sanitize_note(tr("、").join(goal_titles)) if is_grp else goal_titles[0]
    tgt = f"patch={b.patch_id}" if b.patch_id else f"draft={card_id}"
    href = (
        f"/collab?goal={b.goal_id}&{tgt}" if b.goal_id else f"/collab?draft={card_id}"
    )
    el = b.allow_elastic
    base: dict[str, JsonValue] = {"note": clean_note, "allow_elastic": el}
    m_c, m_d = cast(list[JsonValue], c_ms), cast(list[JsonValue], d_ms)
    card_args = {"members": m_c, **base} if is_grp else {**c_ms[0], "allow_elastic": el}
    dp_s: dict[str, JsonValue] = (
        {**d_ms[0], "allow_elastic": el} if b.patch_id is None else {}
    )
    draft_payload: dict[str, JsonValue] = {"members": m_d, **base} if is_grp else dp_s

    fields = [s.CardField(label=tr("项目计划"), value=title_str)]
    if plain:
        fields.append(s.CardField(label=tr("建议调整"), value=tr("；").join(plain)))
    if clean_note:
        fields.append(s.CardField(label=tr("补充说明"), value=clean_note))
    if preview.soft_risks:
        risks = list(
            dict.fromkeys(
                tr(_SOFT_K.get(r.code, "请留意协作负荷与能力提示"))
                for r in preview.soft_risks
            )
        )
        fields.append(s.CardField(label=tr("风险提示"), value=tr("；").join(risks)))
    card = s.CapacityCard(
        card_id=card_id,
        kind="collab_patch",
        title=tr("协作方案确认：{title}", title=title_str),
        content=tr("请前往网页协作工作台核对并确认，AI 不会替你做出任何承诺。"),
        fields=fields,
        arguments=card_args,
        status="pending",
        actions=[],
        detail_link=s.CardLink(label=tr("前往网页协作工作台确认"), href=href),
    )
    if draft_payload:
        card._collab_draft_payload = draft_payload
    if cards is not None:
        cards.append(card)
    dl = card.detail_link.model_dump(mode="json") if card.detail_link else None
    return {
        "card_id": str(card.card_id),
        "status": "pending",
        "detail_link": dl,
        "summary": cast(JsonValue, plain),
        "message": tr("已生成协作确认卡，请前往网页协作工作台核对并确认。"),
    }


_HANDLERS: dict[type[BaseModel], Callable[..., JsonValue]] = {
    InspectPeopleInput: _inspect_people,
    InspectGraphInput: _inspect_graph,
    AnalyzeOutputInput: _analyze_output,
    ProposeGraphPatchInput: _propose_graph_patch,
    SolveScheduleInput: _solve_schedule,
    SubmitPatchForConfirmationInput: _submit_patch_for_confirmation,
}


def call_collab_function(
    db: Session,
    p: Principal,
    function: str,
    arguments: dict[str, JsonValue],
    *,
    cards: list[s.Message] | None = None,
    on_read: Callable[[set[str]], None] | None = None,
) -> JsonValue:
    """Dispatch one of the 6 collab query/sandbox/solve/confirmation tools."""
    try:
        body = COLLAB_INPUT_MODELS[function].model_validate(arguments)
    except ValidationError as exc:
        if any("ops" in err.get("loc", ()) for err in exc.errors()):
            raise patch_codec.PatchInvalid(_format_ops_validation_error(exc)) from None
        raise
    handler = _HANDLERS[type(body)]
    if isinstance(body, SubmitPatchForConfirmationInput):
        return handler(db, p, body, on_read, cards=cards)
    return handler(db, p, body, on_read)
