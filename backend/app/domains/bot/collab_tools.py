"""Three read-only scheduling-graph query and analysis tools for the Bot assistant."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, TypeAdapter
from sqlmodel import Session

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.collab import commit_gate, outputs, queries
from app.domains.collab import models as cm
from app.i18n import tr


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InspectPeopleInput(_Base):
    window_start: date
    window_end: date
    required_capabilities: list[outputs.CapabilityRequirementIn] = Field(
        default_factory=list, max_length=10
    )
    min_evidence_count: int = Field(default=0, strict=True, ge=0, le=1000)
    headcount: int = Field(default=1, strict=True, ge=1, le=50)
    allocation_percent: int = Field(
        default=sc.DEFAULT_WORK_ALLOCATION_PERCENT, strict=True, ge=1, le=100
    )
    allow_elastic: StrictBool = False


class InspectGraphInput(_Base):
    goal_id: UUID | None = None
    patch_id: UUID | None = None
    status: cm.GoalStatus | None = None
    include_patches: StrictBool = True
    pending_for_me: StrictBool = False


class AnalyzeOutputInput(_Base):
    view: Literal["schedule", "workload", "dependency"]
    goal_ids: list[UUID] | None = None
    person_ids: list[UUID] | None = None
    window_start: date | None = None
    window_end: date | None = None
    allow_elastic: StrictBool = False
    sandbox_patch_id: UUID | None = None
    ops: list[JsonValue] | None = None
    delay_work_id: UUID | None = None
    delay_days: int | None = Field(default=None, strict=True, ge=0)


_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "inspect_people",
        "按多维能力、经验记录数与指定时间窗周空闲查询候选人，严格受企业可见性与隐私脱敏策略约束。",
        InspectPeopleInput,
    ),
    (
        "inspect_graph",
        "只读查询协作目标、工作项、协作关联、承诺与待确认提议摘要，员工拒绝理由对非本人脱敏为未达成。",
        InspectGraphInput,
    ),
    (
        "analyze_output",
        "按需输出排期 schedule、负荷 workload 或依赖与级联影响 dependency（仅 dependency 支持沙盒 ops 或 delay_work_id 推演，纯只读）。",
        AnalyzeOutputInput,
    ),
)

COLLAB_INPUT_MODELS: dict[str, type[BaseModel]] = {k: m for k, _, m in _SPECS}
COLLAB_COORDINATION_FUNCTIONS: dict[str, dict[str, JsonValue]] = {
    k: {"description": d, "parameters": m.model_json_schema()} for k, d, m in _SPECS
}


def _dump[T](val: T, tp: type[T]) -> JsonValue:
    return cast(JsonValue, TypeAdapter(tp).dump_python(val, mode="json"))


def _inspect_people(
    db: Session,
    p: Principal,
    b: InspectPeopleInput,
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    fi = outputs.FeasibilityInput(**b.model_dump(exclude={"min_evidence_count"}))
    res = outputs.evaluate_feasibility(
        p, db, fi, min_evidence_count=b.min_evidence_count
    )
    if on_read is not None:
        on_read({str(vp.employee_id) for vp in res.visible_people})
    return _dump(res, outputs.FeasibilityOutput)


def _patch_dict(patch: queries.PatchOut) -> dict[str, JsonValue]:
    data = cast(dict[str, JsonValue], patch.model_dump(mode="json"))
    if isinstance(apps := data.get("approvals"), list):
        for item in apps:
            if isinstance(item, dict) and item.get("decision") == "not_reached":
                item["decision_label"] = tr("未达成")
                item["reason"] = None
    return data


def _peids(ps: Sequence[queries.PatchOut]) -> set[str]:
    return {
        str(a.subject_employee_id)
        for pt in ps
        for a in pt.approvals
        if a.subject_employee_id
    }


def _inspect_graph(
    db: Session,
    p: Principal,
    b: InspectGraphInput,
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    if b.patch_id is not None:
        pt = queries.get_patch_detail(p, db, b.patch_id)
        if b.goal_id is not None and pt.goal_id != b.goal_id:
            raise commit_gate.CollabNotFound()
        if on_read is not None:
            on_read(_peids((pt,)))
        return {"patch": _patch_dict(pt)}
    wp = b.include_patches or b.pending_for_me
    ps = (
        queries.list_patches(p, db, goal_id=b.goal_id, pending_for_me=b.pending_for_me)
        if wp
        else []
    )
    if b.goal_id is not None:
        det = queries.get_goal_detail(p, db, b.goal_id)
        eids = _peids(ps) | {
            str(c.employee_id) for c in det.commitments if c.employee_id
        }
        eids.update(
            str(x)
            for r in det.relations
            for x in (r.source_employee_id, r.target_employee_id)
            if x
        )
        if on_read is not None:
            on_read(eids)
        return {
            "goal": cast(JsonValue, det.model_dump(mode="json")),
            "patches": [_patch_dict(r) for r in ps],
        }
    goals = queries.list_goals(p, db, status=b.status)
    if on_read is not None:
        on_read(_peids(ps))
    return {
        "goals": [cast(JsonValue, g.model_dump(mode="json")) for g in goals],
        "patches": [_patch_dict(r) for r in ps],
    }


def _analyze_output(
    db: Session,
    p: Principal,
    b: AnalyzeOutputInput,
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    sb = (b.sandbox_patch_id, b.ops, b.delay_work_id, b.delay_days)
    if b.view != "dependency" and any(v is not None for v in sb):
        return {"error": tr("仅 dependency 视图支持影响推演")}
    kw: dict[str, Any] = {
        "goal_ids": b.goal_ids,
        "person_ids": b.person_ids,
        "window_start": b.window_start,
        "window_end": b.window_end,
        "allow_elastic": b.allow_elastic,
    }
    if b.view == "schedule":
        res: Any = outputs.get_schedule_output(p, db, **kw)
        out_t: type[Any] = outputs.ScheduleOutput
    elif b.view == "workload":
        res, out_t = outputs.get_workload_output(p, db, **kw), outputs.WorkloadOutput
    else:
        res = outputs.get_dependency_output(
            p,
            db,
            **kw,
            sandbox_patch_id=b.sandbox_patch_id,
            sandbox_ops=b.ops,
            delay_work_id=b.delay_work_id,
            delay_days=b.delay_days,
        )
        out_t = outputs.DependencyOutput
    if on_read is not None:
        on_read(set(res.person_names))
    return _dump(res, out_t)


_HANDLERS: dict[type[BaseModel], Callable[..., JsonValue]] = {
    InspectPeopleInput: _inspect_people,
    InspectGraphInput: _inspect_graph,
    AnalyzeOutputInput: _analyze_output,
}


def call_collab_function(
    db: Session,
    p: Principal,
    function: str,
    arguments: dict[str, JsonValue],
    *,
    on_read: Callable[[set[str]], None] | None = None,
) -> JsonValue:
    """Dispatch one of the 3 read-only collab query/analysis tools."""
    body = COLLAB_INPUT_MODELS[function].model_validate(arguments)
    return _HANDLERS[type(body)](db, p, body, on_read)
