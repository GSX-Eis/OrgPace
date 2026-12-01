"""Six orthogonal scheduling-graph primitive tools for the Bot assistant."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import date
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, TypeAdapter
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.base import utc_now
from app.domains.bot import schemas as s
from app.domains.capacity import calendar
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import commit_gate, graph_store, outputs, patch_codec, queries
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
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
_TERM_REPLACEMENTS = {
    "worldgraph": "协作排期",
    "graphpatch": "协作方案",
    "relationedge": "协作关联",
    "commitmentedge": "协作安排",
}
_INTERNAL_TERM_RE = re.compile(
    r"(?<![A-Za-z0-9_])(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def _sanitize_note(note: str) -> str:
    return _INTERNAL_TERM_RE.sub(
        lambda m: tr(_TERM_REPLACEMENTS[m.group(1).lower()]),
        note,
    ).strip()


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


class ProposeGraphPatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID
    ops: list[JsonValue] = Field(min_length=1)
    note: str = Field(default="", max_length=1000)
    allow_elastic: StrictBool = False


class SolveScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID
    allow_elastic: StrictBool = False
    max_delay_weeks: int = Field(default=8, strict=True, ge=0, le=26)
    timeout_seconds: float = Field(default=5.0, gt=0.1, le=15.0)


class SubmitPatchForConfirmationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID
    ops: list[JsonValue] = Field(min_length=1)
    note: str = Field(default="", max_length=1000)
    allow_elastic: StrictBool = False
    patch_id: UUID | None = None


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
    (
        "propose_graph_patch",
        "沙盒推演动态拆活、老带新结对建议与确定性约束校验，纯只读不落库。",
        ProposeGraphPatchInput,
    ),
    (
        "solve_schedule",
        "对指定目标的多项工作联合求解脱敏排期建议方案，仅推演不落库，超时或无解如实回报。",
        SolveScheduleInput,
    ),
    (
        "submit_patch_for_confirmation",
        "二次校验协作调整并生成大白话网页确认卡，绝不替员工或经理写入承诺或审批决定。",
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


def _plabel(
    raw: object, p: Principal, vis: cp.VisibilityMode, emps: Mapping[UUID, om.Employee]
) -> str:
    emp = emps.get(pid) if (pid := _uid(raw)) is not None else None
    if _can_view(p, vis, emp) and emp is not None:
        return emp.display_name
    return tr("跨部门协作成员（已脱敏）")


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
                    "协作邀请：{who} 参与「{work}」（已脱敏）",
                    who=tr("跨部门协作成员（已脱敏）"),
                    work=wk,
                )
            )
            return
        who = emp.display_name if emp is not None else tr("跨部门协作成员（已脱敏）")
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
            out.append(tr("跨部门协作调整（已脱敏）"))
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


def _visible_op_eids(
    raw_ops: Sequence[JsonValue],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
) -> set[str]:
    raw_ids: list[object] = []

    def add_rel(r: object) -> None:
        if isinstance(r, Mapping) and r.get("relation_type") == "person_collaboration":
            raw_ids.extend((r.get("source_id"), r.get("target_id")))

    for op in raw_ops:
        if not isinstance(op, Mapping):
            continue
        cm_r = op.get("commitment")
        raw_ids.append(cm_r.get("person_id") if isinstance(cm_r, Mapping) else None)
        raw_ids.append(op.get("person_id"))
        add_rel(op.get("relation"))
        if isinstance(nc := op.get("new_commitments"), list):
            for x in nc:
                raw_ids.append(x.get("person_id") if isinstance(x, Mapping) else None)
        if isinstance(nr := op.get("new_relations"), list):
            for x in nr:
                add_rel(x)
    return {
        str(uid)
        for val in raw_ids
        if (uid := _uid(val)) is not None and _can_view(p, vis, emps.get(uid))
    }


def _preview_payload(
    db: Session,
    p: Principal,
    gid: UUID,
    ops: list[JsonValue],
    note: str,
    el: bool,
    on_read: Callable[[set[str]], None] | None,
) -> tuple[
    queries.PatchPreviewOut,
    list[str],
    queries.GoalDetail,
    tuple[dict[str, JsonValue], ...],
]:
    vis, emps = _vis_and_emps(db, p)
    try:
        preview = queries.preview_goal_patch(
            p,
            db,
            queries.PatchPreviewInput(
                goal_id=gid, ops=ops, note=note, allow_elastic=el
            ),
        )
    except patch_codec.PatchInvalid:
        raise HTTPException(422, tr("协作方案格式有误，请核对后重试")) from None
    goal = queries.get_goal_detail(p, db, gid)
    if on_read is not None:
        eids = {str(vp.employee_id) for vp in preview.feasibility.visible_people}
        eids |= _graph_eids(db, p.org_id, (goal,))
        eids |= _visible_op_eids(ops, p, vis, emps)
        if preview.diff_impact is not None:
            eids.update(
                s
                for c in preview.diff_impact.new_resource_conflict_chains
                if (s := _uid_str(c.person_id))
            )
        on_read(eids)
    raw_maps = [
        cast(Mapping[str, JsonValue], item) for item in ops if isinstance(item, Mapping)
    ]
    redacted_ops, _ = queries._redact_ops(raw_maps, p, vis, emps, False, p.user_id)
    is_withheld = preview.verdict == "withheld" or preview.feasibility.withheld
    wt = {str(w.id): w.title for w in goal.works}
    plain = (
        [tr("部分跨部门明细按隐私策略已扣留，暂不展示个人级调整摘要。")]
        if is_withheld
        else _plain_op_summary(redacted_ops, p, vis, emps, wt)
    )
    return preview, plain, goal, redacted_ops


def _propose_graph_patch(
    db: Session, p: Principal, b: ProposeGraphPatchInput, on_read: Any
) -> JsonValue:
    preview, plain, _, _ = _preview_payload(
        db, p, b.goal_id, b.ops, b.note, b.allow_elastic, on_read
    )
    data = cast(dict[str, JsonValue], preview.model_dump(mode="json"))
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
            cmt = asdict(c) | {"start_date": sd, "end_date": ed}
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


def _submit_patch_for_confirmation(
    db: Session,
    p: Principal,
    b: SubmitPatchForConfirmationInput,
    on_read: Callable[[set[str]], None] | None,
    *,
    cards: list[s.Message] | None = None,
) -> JsonValue:
    preview, plain, goal, redacted_ops = _preview_payload(
        db, p, b.goal_id, b.ops, b.note, b.allow_elastic, on_read
    )
    dec = patch_codec.decode_patch(b.ops)
    if not dec.ops:
        return {
            "error": tr(
                "协作方案未包含任何实际调整，请至少添加一项调整后再生成确认卡。"
            )
        }
    if b.patch_id is not None:
        pt = queries.get_patch_detail(p, db, b.patch_id)
        db_ops = db.exec(
            select(cm.CollabPatch.ops).where(
                cm.CollabPatch.org_id == p.org_id,
                cm.CollabPatch.id == b.patch_id,
            )
        ).one_or_none()
        if (
            pt.goal_id != b.goal_id
            or pt.status != cm.PatchStatus.PENDING
            or pt.hold_expires_at is None
            or commit_gate._utc(pt.hold_expires_at) <= utc_now()
            or db_ops is None
            or patch_codec.decode_patch(db_ops).ops != dec.ops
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
    clean_note = _sanitize_note(dec.note) or _sanitize_note(b.note)
    card_ops: list[JsonValue] = [
        op for op in redacted_ops if op.get("op") != "patch_meta"
    ]
    fields = [s.CardField(label=tr("协作目标"), value=goal.title)]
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
    card_id = uuid4()
    href = f"/collab?goal={b.goal_id}&" + (
        f"patch={b.patch_id}" if b.patch_id is not None else f"draft={card_id}"
    )
    card = s.CapacityCard(
        card_id=card_id,
        kind="collab_patch",
        title=tr("协作方案确认：{title}", title=goal.title),
        content=tr("请前往网页协作工作台核对并确认，AI 不会替你做出任何承诺。"),
        fields=fields,
        arguments={
            "goal_id": str(b.goal_id),
            "ops": card_ops,
            "note": clean_note,
            "allow_elastic": b.allow_elastic,
        },
        status="pending",
        actions=[],
        detail_link=s.CardLink(label=tr("前往网页协作工作台确认"), href=href),
    )
    if b.patch_id is None:
        canonical_ops = cast(
            list[JsonValue],
            patch_codec.encode_patch(
                sc.GraphPatch(ops=dec.ops, note=clean_note),
                allow_elastic=b.allow_elastic,
            ),
        )
        card._collab_draft_payload = {
            "goal_id": str(b.goal_id),
            "ops": canonical_ops,
            "note": clean_note,
            "allow_elastic": b.allow_elastic,
        }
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
    body = COLLAB_INPUT_MODELS[function].model_validate(arguments)
    handler = _HANDLERS[type(body)]
    if isinstance(body, SubmitPatchForConfirmationInput):
        return handler(db, p, body, on_read, cards=cards)
    return handler(db, p, body, on_read)
