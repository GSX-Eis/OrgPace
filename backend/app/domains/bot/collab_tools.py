"""Three read-only scheduling-graph query and analysis tools for the Bot assistant."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, TypeAdapter
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.collab import commit_gate, outputs, queries
from app.domains.collab import models as cm
from app.domains.org.models import OrgMembership
from app.i18n import tr


class InspectPeopleInput(outputs.FeasibilityInput):
    min_evidence_count: int = Field(default=0, strict=True, ge=0, le=1000)


class InspectGraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    patch_id: UUID | None = None
    status: cm.GoalStatus | None = None
    include_patches: StrictBool = True
    pending_for_me: StrictBool = False


class AnalyzeOutputInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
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
COLLAB_INPUT_MODELS = {k: m for k, _, m in _SPECS}
COLLAB_COORDINATION_FUNCTIONS: dict[str, dict[str, JsonValue]] = {
    k: {"description": d, "parameters": m.model_json_schema()} for k, d, m in _SPECS
}


def _dump[T](val: T, tp: type[T]) -> JsonValue:
    return cast(JsonValue, TypeAdapter(tp).dump_python(val, mode="json"))


def _uid_str(v: object) -> str | None:
    try:
        return str(UUID(str(v))) if v is not None else None
    except ValueError:
        return None


def _graph_eids(
    db: Session, org_id: UUID, gs: Sequence[Any] = (), ps: Sequence[Any] = ()
) -> set[str]:
    raw: list[object] = []
    uids = {g.owner_user_id for g in gs if g.owner_user_id} | {
        pt.proposed_by_user_id for pt in ps if pt.proposed_by_user_id
    }

    def rel(r: object) -> None:
        if isinstance(r, Mapping) and r.get("relation_type") == "person_collaboration":
            raw.extend((r.get("source_id"), r.get("target_id")))

    for g in gs:
        if isinstance(g, queries.GoalDetail):
            raw.extend(c.employee_id for c in g.commitments)
            for r in g.relations:
                raw.extend((r.source_employee_id, r.target_employee_id))
    for pt in ps:
        raw.extend(a.subject_employee_id for a in pt.approvals)
        uids.update(a.approver_user_id for a in pt.approvals if a.approver_user_id)
        for op in pt.ops:
            cm_r = op.get("commitment")
            raw.append(cm_r.get("person_id") if isinstance(cm_r, Mapping) else None)
            raw.append(op.get("person_id"))
            rel(op.get("relation"))
            for x in op.get("new_commitments") or ():
                raw.append(x.get("person_id") if isinstance(x, Mapping) else None)
            for x in op.get("new_relations") or ():
                rel(x)
    if uids:
        q = select(OrgMembership.employee_id).where(
            OrgMembership.org_id == org_id, col(OrgMembership.user_id).in_(uids)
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


def _inspect_graph(
    db: Session, p: Principal, b: InspectGraphInput, on_r: Any
) -> JsonValue:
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
        return {
            "goal": cast(JsonValue, det.model_dump(mode="json")),
            "patches": patches,
        }
    goals = queries.list_goals(p, db, status=b.status)
    if on_r is not None:
        on_r(_graph_eids(db, p.org_id, goals, ps))
    gs_out = cast(list[JsonValue], [g.model_dump(mode="json") for g in goals])
    return {"goals": gs_out, "patches": patches}


def _analyze_output(
    db: Session, p: Principal, b: AnalyzeOutputInput, on_r: Any
) -> JsonValue:
    sb = (b.sandbox_patch_id, b.ops, b.delay_work_id, b.delay_days)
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
