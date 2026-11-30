"""Six orthogonal scheduling-graph primitive tools for the Bot assistant."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, TypeAdapter
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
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


class ProposeGraphPatchInput(_Base):
    goal_id: UUID
    ops: list[JsonValue] = Field(min_length=1)
    note: str = Field(default="", max_length=1000)
    allow_elastic: StrictBool = False


class SolveScheduleInput(_Base):
    goal_id: UUID
    allow_elastic: StrictBool = False
    max_delay_weeks: int = Field(default=8, strict=True, ge=0, le=26)
    timeout_seconds: float = Field(default=5.0, gt=0.1, le=15.0)


class SubmitPatchForConfirmationInput(_Base):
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
        return UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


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
    if emp is None:
        return False
    vp = cp.VisibilityPolicy
    return vp.can_view_person_detail(
        p,
        mode=vis,
        employee_org_id=emp.org_id,
        employee_id=emp.id,
        employee_department_id=emp.department_id,
    )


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
                item["decision_label"], item["reason"] = tr("未达成"), None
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


def _plabel(
    raw: object, p: Principal, vis: cp.VisibilityMode, emps: Mapping[UUID, om.Employee]
) -> str:
    emp = emps.get(pid) if (pid := _uid(raw)) is not None else None
    return (
        emp.display_name
        if _can_view(p, vis, emp) and emp
        else tr("跨部门协作成员（已脱敏）")
    )


def _plain_op_summary(
    raw_ops: Sequence[JsonValue],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    wt: Mapping[str, str],
) -> list[str]:
    out: list[str] = []
    wdef = tr("工作项")
    for raw in raw_ops:
        if not isinstance(raw, Mapping):
            continue
        op = raw.get("op")
        if isinstance(op, str) and op in _STATIC_OP:
            out.append(tr(_STATIC_OP[op]))
        elif op == "add_work" and isinstance(w := raw.get("work"), Mapping):
            k = tr(_WORK_K.get(str(w.get("work_kind", "execution")), "协作工作"))
            out.append(tr("新增{kind}：{title}", kind=k, title=str(w.get("title", ""))))
        elif op == "remove_work":
            out.append(
                tr(
                    "移除工作项：{title}",
                    title=wt.get(str(raw.get("work_id", "")), wdef),
                )
            )
        elif op == "split_work":
            nw = raw.get("new_works")
            t, cnt = (
                wt.get(str(raw.get("source_work_id", "")), wdef),
                len(nw) if isinstance(nw, list) else 0,
            )
            out.append(tr("将「{title}」拆分为 {count} 项协作工作", title=t, count=cnt))
        elif op == "merge_works" and isinstance(mw := raw.get("merged_work"), Mapping):
            out.append(tr("合并为协作工作：{title}", title=str(mw.get("title", ""))))
        elif op == "shift_work_window":
            t, d = wt.get(str(raw.get("work_id", "")), wdef), raw.get("delta_days", 0)
            out.append(tr("调整「{title}」时间窗（{days} 天）", title=t, days=d))
        elif op == "add_relation" and isinstance(rel := raw.get("relation"), Mapping):
            kind = tr(_REL_K.get(str(rel.get("kind", "")), "协作关联"))
            if rel.get("relation_type") == "person_collaboration":
                s_l, d_l = (
                    _plabel(rel.get("source_id"), p, vis, emps),
                    _plabel(rel.get("target_id"), p, vis, emps),
                )
                out.append(tr("{kind}：{src} 与 {dst}", kind=kind, src=s_l, dst=d_l))
            else:
                out.append(tr("调整工作先后顺序（{kind}）", kind=kind))
        elif op == "upsert_commitment" and isinstance(
            c := raw.get("commitment"), Mapping
        ):
            who, wk = (
                _plabel(c.get("person_id"), p, vis, emps),
                wt.get(str(c.get("work_id", "")), tr("协作工作")),
            )
            sd, ed, pct = (
                str(c.get("start_date", "")),
                str(c.get("end_date", "")),
                c.get("allocation_percent", 0),
            )
            out.append(
                tr(
                    "协作邀请：{who} 参与「{work}」（{start} 至 {end}，投入 {pct}%）",
                    who=who,
                    work=wk,
                    start=sd,
                    end=ed,
                    pct=pct,
                )
            )
        elif op == "inject_rt_feedback":
            out.append(tr(_FB_K.get(str(raw.get("kind", "")), "实时变动")))
    return out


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
    cp.VisibilityMode,
    dict[UUID, om.Employee],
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
        on_read({str(vp.employee_id) for vp in preview.feasibility.visible_people})
    return (
        preview,
        _plain_op_summary(ops, p, vis, emps, {str(w.id): w.title for w in goal.works}),
        goal,
        vis,
        emps,
    )


def _propose_graph_patch(
    db: Session,
    p: Principal,
    b: ProposeGraphPatchInput,
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    preview, plain, _, _, _ = _preview_payload(
        db, p, b.goal_id, b.ops, b.note, b.allow_elastic, on_read
    )
    data = cast(dict[str, JsonValue], preview.model_dump(mode="json"))
    data["plain_summary"] = cast(JsonValue, plain)
    return data


def _solve_schedule(
    db: Session,
    p: Principal,
    b: SolveScheduleInput,
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    vis, emps = _vis_and_emps(db, p)
    if not db.exec(
        select(cm.CollabGoal).where(
            cm.CollabGoal.org_id == p.org_id, cm.CollabGoal.id == b.goal_id
        )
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
        return {
            "goal_id": str(b.goal_id),
            "status": "incomplete",
            "message": tr("联合求解超时或未找到满足全部约束的排期方案，未做任何写入。"),
            "filled_work_ids": [],
            "unfilled_work_ids": [w.work_id for w in g.works],
        }
    before = {c.commitment_id for c in g.all_commitments()}
    new_c = [c for c in res.graph.commitments if c.commitment_id not in before]
    cands = []
    for c in new_c:
        if (eid := _uid(c.person_id)) is not None and (
            emp := emps.get(eid)
        ) is not None:
            srcs = tuple(
                sorted({sk for (e, _), ss in cap_srcs.items() if e == eid for sk in ss})
            )
            cands.append(
                cp.CandidatePersonInput(
                    employee_id=eid,
                    employee_org_id=p.org_id,
                    employee_department_id=emp.department_id,
                    display_name=emp.display_name,
                    independent_sources=srcs,
                )
            )
    phs = tuple(
        cp.SchedulePhase(
            start_date=w.window_start, end_date=w.window_end, label=w.title
        )
        for w in res.graph.works
        if w.work_id in set(res.filled_work_ids)
    )
    conc = "feasible" if not res.unfilled_work_ids else "partial"
    proj = cp.VisibilityPolicy.project_feasibility_for_viewer(
        p,
        org_id=p.org_id,
        mode=vis,
        conclusion=conc,
        schedule_phases=phs,
        candidates=cands,
    )
    if on_read is not None:
        on_read({str(vp.employee_id) for vp in proj.visible_people})
    wmap, awmap = (
        {w.work_id: w for w in g.works},
        {w.work_id: w for w in res.graph.works},
    )
    shifts: list[JsonValue] = []
    s_ops: list[dict[str, JsonValue]] = []
    for wid, bw in wmap.items():
        if (aw := awmap.get(wid)) is not None and aw.window_start != bw.window_start:
            d, sd, ed = (
                (aw.window_start - bw.window_start).days,
                aw.window_start.isoformat(),
                aw.window_end.isoformat(),
            )
            shifts.append(
                {
                    "work_id": wid,
                    "title": bw.title,
                    "delta_days": d,
                    "new_window_start": sd,
                    "new_window_end": ed,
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
    for c in new_c if not proj.withheld else ():
        emp = emps.get(eid) if (eid := _uid(c.person_id)) is not None else None
        ok = _can_view(p, vis, emp) and emp is not None
        sd, ed = c.start_date.isoformat(), c.end_date.isoformat()
        cd: dict[str, JsonValue] = {
            "commitment_id": c.commitment_id,
            "person_id": c.person_id,
            "work_id": c.work_id,
            "allocation_percent": c.allocation_percent,
            "start_date": sd,
            "end_date": ed,
            "role_in_work": c.role_in_work,
        }
        wt = wmap[c.work_id].title if c.work_id in wmap else ""
        pid_o = c.person_id if ok else outputs.REDACTED_PERSON_ID
        pnm_o = emp.display_name if ok and emp else None
        pct_o = c.allocation_percent if ok else None
        assigns.append(
            {
                "work_id": c.work_id,
                "work_title": wt,
                "person_id": pid_o,
                "person_name": pnm_o,
                "person_redacted": not ok,
                "allocation_percent": pct_o,
                "start_date": sd,
                "end_date": ed,
                "role_in_work": c.role_in_work,
            }
        )
        if ok:
            c_ops.append({"op": "upsert_commitment", "commitment": cd})
    st = (
        "withheld"
        if proj.withheld
        else ("solved" if not res.unfilled_work_ids else "partial")
    )
    sp_out: list[JsonValue] = [
        {
            "start_date": sp.start_date.isoformat(),
            "end_date": sp.end_date.isoformat(),
            "label": sp.label,
        }
        for sp in proj.schedule_phases
    ]
    s_out = (
        [*s_ops, *c_ops]
        if not proj.withheld and not proj.has_redacted_cross_department
        else []
    )
    return {
        "goal_id": str(b.goal_id),
        "status": st,
        "withheld": proj.withheld,
        "has_redacted_cross_department": proj.has_redacted_cross_department,
        "filled_work_ids": list(res.filled_work_ids),
        "unfilled_work_ids": list(res.unfilled_work_ids),
        "total_delay_weeks": res.total_delay_weeks,
        "schedule_phases": sp_out,
        "work_shifts": shifts,
        "assignments": assigns,
        "suggested_ops": cast(JsonValue, s_out),
        "message": tr("已生成排期建议，仅作推演展示，尚未做任何正式安排。"),
    }


def _submit_patch_for_confirmation(
    db: Session,
    p: Principal,
    cards: list[s.Message],
    b: SubmitPatchForConfirmationInput,
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    preview, plain, goal, vis, emps = _preview_payload(
        db, p, b.goal_id, b.ops, b.note, b.allow_elastic, on_read
    )
    if preview.hard_findings or preview.verdict == "infeasible":
        return {
            "error": tr("当前协作方案存在阻塞问题，暂无法生成确认卡，请先调整后重试。"),
            "hard_findings": [f.model_dump(mode="json") for f in preview.hard_findings],
        }
    raw_maps = [
        cast(Mapping[str, JsonValue], item)
        for item in b.ops
        if isinstance(item, Mapping)
    ]
    redacted_ops, _ = queries._redact_ops(raw_maps, p, vis, emps, False, p.user_id)
    fields = [s.CardField(label=tr("协作目标"), value=goal.title)]
    if plain:
        fields.append(s.CardField(label=tr("建议调整"), value=tr("；").join(plain)))
    if b.note.strip():
        fields.append(s.CardField(label=tr("补充说明"), value=b.note.strip()))
    if preview.soft_risks:
        risks = list(
            dict.fromkeys(
                tr(_SOFT_K.get(r.code, "请留意协作负荷与能力提示"))
                for r in preview.soft_risks
            )
        )
        fields.append(s.CardField(label=tr("风险提示"), value=tr("；").join(risks)))
    if preview.verdict == "withheld":
        fields.append(
            s.CardField(
                label=tr("说明"),
                value=tr(
                    "部分跨部门明细已按隐私策略脱敏，请在网页端查看完整确认状态。"
                ),
            )
        )
    href = f"/collab?goal={b.goal_id}" + (
        f"&patch={b.patch_id}" if b.patch_id is not None else ""
    )
    card = s.CapacityCard(
        kind="collab_patch",
        title=tr("协作方案确认：{title}", title=goal.title),
        content=tr("请前往网页协作工作台核对并确认，AI 不会替你做出任何承诺。"),
        fields=fields,
        arguments={"goal_id": str(b.goal_id), "ops": list(redacted_ops)},
        status="pending",
        actions=[],
        detail_link=s.CardLink(label=tr("前往网页协作工作台确认"), href=href),
    )
    cards.append(card)
    dl = card.detail_link.model_dump(mode="json") if card.detail_link else None
    return {
        "card_id": str(card.card_id),
        "status": "pending",
        "detail_link": dl,
        "summary": cast(JsonValue, plain),
        "message": tr("已生成协作确认卡，请前往网页协作工作台核对并确认。"),
    }


def call_collab_function(
    db: Session,
    p: Principal,
    cards: list[s.Message],
    function: str,
    arguments: dict[str, JsonValue],
    *,
    on_read: Callable[[set[str]], None] | None = None,
) -> JsonValue:
    """Dispatch one of the 6 orthogonal collab tools with strict read-only & policy checks."""
    body = COLLAB_INPUT_MODELS[function].model_validate(arguments)
    if isinstance(body, SubmitPatchForConfirmationInput):
        return _submit_patch_for_confirmation(db, p, cards, body, on_read)
    hs: dict[type[BaseModel], Callable[..., JsonValue]] = {
        InspectPeopleInput: _inspect_people,
        InspectGraphInput: _inspect_graph,
        AnalyzeOutputInput: _analyze_output,
        ProposeGraphPatchInput: _propose_graph_patch,
        SolveScheduleInput: _solve_schedule,
    }
    return hs[type(body)](db, p, body, on_read)
