"""Planning tree, project derivation, decision doc archiving, and dispatch audit queries."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import islice
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.audit.service import parse_id, record_audit
from app.domains.collab import commit_gate, outputs, queries
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.org import models as om
from app.i18n import tr

_TSTR = Field(min_length=1, max_length=200)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)


class PlanGoalCreateInput(_In):
    kind: cm.PlanGoalKind
    parent_id: UUID | None = None
    quarter: str | None = Field(default=None, max_length=32)
    title: str = _TSTR
    description: str = Field(default="", max_length=4000)
    achieved: StrictBool = False
    sort_order: int = Field(default=0, strict=True, ge=-10000, le=10000)


class PlanGoalUpdateInput(_In):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    quarter: str | None = Field(default=None, max_length=32)
    achieved: StrictBool | None = None
    sort_order: int | None = Field(default=None, strict=True, ge=-10000, le=10000)


class PlanDeriveProjectInput(_In):
    title: str = _TSTR
    description: str = Field(default="", max_length=4000)
    target_start: date
    target_end: date
    priority: int = Field(default=0, strict=True, ge=-1000, le=1000)
    context_department_id: UUID | None = None
    initial_work_title: str | None = Field(default=None, max_length=200)
    auto_execute_enabled: StrictBool = False


class PlanDocCreateInput(_In):
    title: str = _TSTR
    doc_kind: cm.PlanDocKind = cm.PlanDocKind.NOTE
    content: str = Field(default="", max_length=50000)
    source_project_id: UUID | None = None


class _PlanGoalBase(_Out):
    id: UUID
    kind: cm.PlanGoalKind
    parent_id: UUID | None = None
    quarter: str | None = None
    title: str
    description: str = ""
    achieved: bool = False
    sort_order: int = 0
    owner_user_id: UUID | None = None
    owner_name: str | None = None
    linked_project_count: int = 0
    doc_count: int = 0
    progress_percent: int = 0
    created_at: datetime


class PlanGoalNodeOut(_PlanGoalBase):
    children: tuple[PlanGoalNodeOut, ...] = ()


class PlanGoalsTreeOut(_Out):
    items: tuple[PlanGoalNodeOut, ...] = ()
    available_quarters: tuple[str, ...] = ()


class PlanLinkedProjectWorkloadOut(_Out):
    visible_member_count: int = 0
    full_count: int = 0
    blocked_count: int = 0
    free_count: int = 0
    status: Literal["full", "blocked", "free", "idle"] = "idle"
    has_redacted_cross_department: bool = False


class PlanLinkedProjectOut(_Out):
    id: UUID
    title: str
    status: cm.GoalStatus
    owner_user_id: UUID | None = None
    owner_name: str | None = None
    target_start: date
    target_end: date
    auto_execute_enabled: bool = False
    workload_summary: PlanLinkedProjectWorkloadOut


class PlanDocOut(_Out):
    id: UUID
    plan_goal_id: UUID
    title: str
    doc_kind: cm.PlanDocKind
    content: str
    author_user_id: UUID | None = None
    author_name: str | None = None
    source_project_id: UUID | None = None
    source_project_title: str | None = None
    created_at: datetime


class PlanGoalDetailOut(_PlanGoalBase):
    key_results: tuple[PlanGoalNodeOut, ...] = ()
    projects: tuple[PlanLinkedProjectOut, ...] = ()
    docs: tuple[PlanDocOut, ...] = ()
    has_redacted_cross_department: bool = False


class DerivedProjectOut(_Out):
    project: queries.GoalSummary
    initial_work: queries.GoalWorkOut | None = None


class DispatchAuditProjectOut(_Out):
    project_id: UUID | None = None
    title: str


class DispatchAuditPersonOut(_Out):
    employee_id: UUID
    display_name: str
    role: str | None = None


class DispatchAuditOut(_Out):
    id: UUID
    event_action: str
    action: str
    trigger: str
    actor: str
    affected_projects: tuple[DispatchAuditProjectOut, ...] = ()
    affected_people: tuple[DispatchAuditPersonOut, ...] = ()
    has_redacted_cross_department: bool = False
    before: JsonValue = None
    after: JsonValue = None
    timestamp: datetime
    mode: Literal["suggest", "auto"]


class DispatchAuditListOut(_Out):
    items: tuple[DispatchAuditOut, ...] = ()
    count: int = 0


@dataclass(slots=True)
class _PlanCtx:
    goals: list[cm.CollabPlanGoal]
    by_parent: dict[UUID | None, list[cm.CollabPlanGoal]]
    strict: dict[UUID, list[cm.CollabPlanGoal]]
    projs: dict[UUID, list[cm.CollabGoal]]
    works: dict[UUID, list[cm.CollabWork]]
    docs: dict[UUID, list[cm.CollabPlanDoc]]
    progress: dict[UUID, int]


def _require_user(p: Principal) -> UUID:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden(tr("系统账号不可操作规划目标"))
    return p.user_id


def _req_title(raw: str | None, msg: str) -> str:
    if raw is None or not (clean := raw.strip()):
        raise HTTPException(status_code=422, detail=tr(msg))
    return clean


def _get_pg(db: Session, oid: UUID, pid: UUID) -> cm.CollabPlanGoal:
    PG = cm.CollabPlanGoal
    row = db.exec(select(PG).where(PG.org_id == oid, PG.id == pid)).one_or_none()
    if row is None:
        raise commit_gate.CollabNotFound(tr("未找到该规划目标"))
    return row


def _proj_titles(db: Session, oid: UUID, pids: set[UUID]) -> dict[UUID, str]:
    if not pids:
        return {}
    CG = cm.CollabGoal
    q = select(CG.id, CG.title).where(CG.org_id == oid, col(CG.id).in_(list(pids)))
    return dict(db.exec(q).all())


def _direct_pct(
    projs: Sequence[cm.CollabGoal], works_map: Mapping[UUID, Sequence[cm.CollabWork]]
) -> int:
    if not projs:
        return 0
    ws = [w for p in projs for w in works_map.get(p.id, ())]
    if ws:
        done = sum(1 for w in ws if w.status == cm.WorkStatus.DONE)
        return round(100 * done / len(ws))
    done_p = sum(1 for p in projs if p.status == cm.GoalStatus.COMPLETED)
    return round(100 * done_p / len(projs))


def _calc_pct(g: cm.CollabPlanGoal, ctx: _PlanCtx) -> int:
    if (hit := ctx.progress.get(g.id)) is not None:
        return hit
    kids, K = ctx.strict.get(g.id, ()), cm.PlanGoalKind
    if g.kind == K.KEY_RESULT:
        pct = 100 if g.achieved else 0
    elif g.kind == K.OBJECTIVE:
        krs = [k for k in kids if k.kind == K.KEY_RESULT]
        pct = (
            round(100 * sum(1 for k in krs if k.achieved) / len(krs))
            if krs
            else _direct_pct(ctx.projs.get(g.id, ()), ctx.works)
        )
    elif kids:
        pct = round(sum(_calc_pct(k, ctx) for k in kids) / len(kids))
    else:
        pct = _direct_pct(ctx.projs.get(g.id, ()), ctx.works)
    ctx.progress[g.id] = pct
    return pct


def _load_ctx(db: Session, oid: UUID) -> _PlanCtx:
    PG, CG, CW, PD = cm.CollabPlanGoal, cm.CollabGoal, cm.CollabWork, cm.CollabPlanDoc
    gq = select(PG).where(PG.org_id == oid)
    goals = list(
        db.exec(gq.order_by(col(PG.sort_order), col(PG.created_at), col(PG.id))).all()
    )
    by_p: dict[UUID | None, list[cm.CollabPlanGoal]] = defaultdict(list)
    for g in goals:
        by_p[g.parent_id].append(g)
    pq = select(CG).where(CG.org_id == oid, col(CG.plan_goal_id).is_not(None))
    projs: dict[UUID, list[cm.CollabGoal]] = defaultdict(list)
    pids: list[UUID] = []
    for p in db.exec(pq.order_by(col(CG.created_at).desc(), col(CG.id))).all():
        if p.plan_goal_id is not None:
            projs[p.plan_goal_id].append(p)
            pids.append(p.id)
    works: dict[UUID, list[cm.CollabWork]] = defaultdict(list)
    if pids:
        wq = select(CW).where(CW.org_id == oid, col(CW.goal_id).in_(pids))
        for w in db.exec(wq.where(CW.status != cm.WorkStatus.CANCELLED)).all():
            works[w.goal_id].append(w)
    dq = (
        select(PD)
        .where(PD.org_id == oid)
        .order_by(col(PD.created_at).desc(), col(PD.id))
    )
    docs: dict[UUID, list[cm.CollabPlanDoc]] = defaultdict(list)
    for d in db.exec(dq).all():
        docs[d.plan_goal_id].append(d)
    ctx = _PlanCtx(
        goals, by_p, {k: v for k, v in by_p.items() if k}, projs, works, docs, {}
    )
    for g in goals:
        _calc_pct(g, ctx)
    return ctx


def _node_fields(
    g: cm.CollabPlanGoal,
    p: Principal,
    vis: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    ctx: _PlanCtx,
) -> tuple[dict[str, Any], bool]:
    uid, uname, red = queries._vis_u(p, vis, g.owner_user_id, u_map, gp)
    base = PlanGoalNodeOut.model_validate(g).model_dump(exclude={"children"})
    upd = {
        "owner_user_id": uid,
        "owner_name": uname,
        "linked_project_count": len(ctx.projs.get(g.id, ())),
        "doc_count": len(ctx.docs.get(g.id, ())),
        "progress_percent": ctx.progress.get(g.id, 0),
    }
    return base | upd, red


def list_plan_goals(
    principal: Principal,
    session: Session,
    *,
    quarter: str | None = None,
    q: str | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> PlanGoalsTreeOut:
    """Return the org's planning tree with real-time progress, project, and doc counts."""
    vis = queries._setup(principal, session, org_id)
    oid, gp = principal.org_id, is_authorized_global_planner
    ctx = _load_ctx(session, oid)
    _, u_map = queries._people(session, oid)
    quarters = tuple(sorted({g.quarter for g in ctx.goals if g.quarter}, reverse=True))
    qn, qtr = (q.strip().lower() if q else ""), (quarter.strip() if quarter else "")

    def _hit(g: cm.CollabPlanGoal) -> bool:
        if not qn:
            return True
        return (
            qn in g.title.lower()
            or qn in g.description.lower()
            or any(qn in p.title.lower() for p in ctx.projs.get(g.id, ()))
            or any(qn in d.title.lower() for d in ctx.docs.get(g.id, ()))
        )

    def _b(g: cm.CollabPlanGoal, *, matched: bool = False) -> PlanGoalNodeOut | None:
        is_ns = g.kind == cm.PlanGoalKind.NORTH_STAR
        if qtr and (g.quarter not in (None, "", qtr) if is_ns else g.quarter != qtr):
            return None
        hit = matched or _hit(g)
        kids = tuple(
            n for k in ctx.by_parent.get(g.id, ()) if (n := _b(k, matched=hit))
        )
        if qn and not hit and not kids:
            return None
        return PlanGoalNodeOut(
            **_node_fields(g, principal, vis, u_map, gp, ctx)[0], children=kids
        )

    by_id = {g.id: g for g in ctx.goals}
    roots = [g for g in ctx.goals if g.parent_id is None or g.parent_id not in by_id]
    items = tuple(n for r in roots if (n := _b(r)) is not None)
    return PlanGoalsTreeOut(items=items, available_quarters=quarters)


def create_plan_goal(
    principal: Principal,
    session: Session,
    body: PlanGoalCreateInput,
    *,
    org_id: UUID | None = None,
) -> PlanGoalNodeOut:
    """Create a North Star, Objective, or Key Result in the caller's org."""
    vis = queries._setup(principal, session, org_id)
    uid, oid = _require_user(principal), principal.org_id
    title = _req_title(body.title, "规划目标标题不能为空")
    par = _get_pg(session, oid, body.parent_id) if body.parent_id else None
    K = cm.PlanGoalKind
    bad_ns = body.kind == K.NORTH_STAR and par is not None
    bad_obj = body.kind == K.OBJECTIVE and par is not None and par.kind != K.NORTH_STAR
    bad_kr = body.kind == K.KEY_RESULT and (par is None or par.kind == K.KEY_RESULT)
    if bad_ns or bad_obj or bad_kr:
        raise HTTPException(status_code=422, detail=tr("规划目标层级关系不合法"))
    qtr = (
        body.quarter.strip() or None
        if body.quarter is not None
        else (par.quarter if par else None)
    )
    row = cm.CollabPlanGoal(
        org_id=oid,
        kind=body.kind,
        parent_id=body.parent_id,
        quarter=qtr,
        title=title,
        description=body.description.strip(),
        sort_order=body.sort_order,
        achieved=bool(body.achieved) if body.kind == K.KEY_RESULT else False,
        owner_user_id=uid,
    )
    session.add(row)
    session.flush()
    _, u_map = queries._people(session, oid)
    vuid, uname, _ = queries._vis_u(principal, vis, row.owner_user_id, u_map, False)
    pct = 100 if (row.kind == K.KEY_RESULT and row.achieved) else 0
    upd = {"owner_user_id": vuid, "owner_name": uname, "progress_percent": pct}
    return PlanGoalNodeOut.model_validate(row).model_copy(update=upd)


def update_plan_goal(
    principal: Principal,
    session: Session,
    plan_goal_id: UUID,
    body: PlanGoalUpdateInput,
    *,
    org_id: UUID | None = None,
) -> PlanGoalNodeOut:
    """Update a planning goal's metadata or Key Result achieved state."""
    vis = queries._setup(principal, session, org_id)
    _require_user(principal)
    oid = principal.org_id
    row, fields = _get_pg(session, oid, plan_goal_id), body.model_fields_set
    if "title" in fields:
        row.title = _req_title(body.title, "规划目标标题不能为空")
    if "description" in fields and body.description is not None:
        row.description = body.description.strip()
    if "quarter" in fields:
        row.quarter = body.quarter.strip() or None if body.quarter is not None else None
    if "achieved" in fields and body.achieved is not None:
        row.achieved = bool(body.achieved)
    if "sort_order" in fields and body.sort_order is not None:
        row.sort_order = body.sort_order
    session.add(row)
    session.flush()
    ctx = _load_ctx(session, oid)
    _, u_map = queries._people(session, oid)
    return PlanGoalNodeOut(**_node_fields(row, principal, vis, u_map, False, ctx)[0])


def _proj_workload(
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    works: Sequence[cm.CollabWork],
    cmts: Sequence[cm.CollabCommitment],
) -> PlanLinkedProjectWorkloadOut:
    today = date.today()
    overdue = {
        w.id for w in works if w.status != cm.WorkStatus.DONE and w.window_end < today
    }
    load: dict[UUID, int] = defaultdict(int)
    blk_emps: set[UUID] = set()
    red = False
    for c in cmts:
        emp = emps.get(c.employee_id)
        if not queries._can(p, vis, emp, gp) or emp is None:
            red = True
            continue
        load[emp.id] += c.allocation_percent
        if (
            c.tracking_state == cm.CommitmentTrackingState.OVERDUE
            or c.work_id in overdue
        ):
            blk_emps.add(emp.id)
    fc = sum(1 for eid, pct in load.items() if eid not in blk_emps and pct >= 80)
    frc = sum(1 for eid, pct in load.items() if eid not in blk_emps and pct < 80)
    bc = len(blk_emps)
    status: Literal["full", "blocked", "free", "idle"] = (
        "blocked"
        if (bc > 0 or (not load and overdue))
        else "full"
        if (load and fc >= frc and fc > 0)
        else "free"
        if load
        else "idle"
    )
    return PlanLinkedProjectWorkloadOut(
        visible_member_count=len(load),
        full_count=fc,
        blocked_count=bc,
        free_count=frc,
        status=status,
        has_redacted_cross_department=red,
    )


def _doc_out(
    doc: cm.CollabPlanDoc,
    p: Principal,
    vis: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    pt: Mapping[UUID, str],
) -> tuple[PlanDocOut, bool]:
    aid, aname, dred = queries._vis_u(p, vis, doc.author_user_id, u_map, gp)
    st = pt.get(doc.source_project_id) if doc.source_project_id else None
    upd = {"author_user_id": aid, "author_name": aname, "source_project_title": st}
    return PlanDocOut.model_validate(doc).model_copy(update=upd), dred


def get_plan_goal_detail(
    principal: Principal,
    session: Session,
    plan_goal_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> PlanGoalDetailOut:
    """Return a planning goal's details, KRs, linked projects with redacted load, and docs."""
    vis = queries._setup(principal, session, org_id)
    oid, gp = principal.org_id, is_authorized_global_planner
    goal, ctx = _get_pg(session, oid, plan_goal_id), _load_ctx(session, oid)
    emps, u_map = queries._people(session, oid)
    nf, redacted = _node_fields(goal, principal, vis, u_map, gp, ctx)
    krs = tuple(
        PlanGoalNodeOut(**_node_fields(k, principal, vis, u_map, gp, ctx)[0])
        for k in ctx.strict.get(goal.id, ())
    )
    linked = ctx.projs.get(goal.id, ())
    cmts_by_g: dict[UUID, list[cm.CollabCommitment]] = defaultdict(list)
    if linked:
        CC, pids = cm.CollabCommitment, [p.id for p in linked]
        cq = select(CC).where(
            CC.org_id == oid,
            col(CC.goal_id).in_(pids),
            CC.status == cm.CommitmentStatus.ACTIVE,
        )
        for c in session.exec(cq).all():
            cmts_by_g[c.goal_id].append(c)
    projects_out: list[PlanLinkedProjectOut] = []
    for p in linked:
        puid, pname, pred = queries._vis_u(principal, vis, p.owner_user_id, u_map, gp)
        wsum = _proj_workload(
            principal, vis, emps, gp, ctx.works.get(p.id, ()), cmts_by_g.get(p.id, ())
        )
        redacted = redacted or pred or wsum.has_redacted_cross_department
        upd = {"owner_user_id": puid, "owner_name": pname, "workload_summary": wsum}
        projects_out.append(PlanLinkedProjectOut.model_validate(p.model_dump() | upd))
    raw_docs = ctx.docs.get(goal.id, ())
    pt = _proj_titles(
        session, oid, {d.source_project_id for d in raw_docs if d.source_project_id}
    )
    doc_pairs = [_doc_out(d, principal, vis, u_map, gp, pt) for d in raw_docs]
    docs_out = tuple(pair[0] for pair in doc_pairs)
    redacted = redacted or any(pair[1] for pair in doc_pairs)
    return PlanGoalDetailOut(
        **nf,
        key_results=krs,
        projects=tuple(projects_out),
        docs=docs_out,
        has_redacted_cross_department=redacted,
    )


def _plan_audit(
    db: Session,
    p: Principal,
    uid: UUID,
    act: str,
    tt: str,
    tid: UUID,
    det: dict[str, JsonValue],
) -> None:
    record_audit(
        db,
        org_id=p.org_id,
        actor_type=p.actor_type,
        actor_id=str(uid),
        action=act,
        target_type=tt,
        target_id=str(tid),
        details=det,
    )


def derive_project_from_plan_goal(
    principal: Principal,
    session: Session,
    plan_goal_id: UUID,
    body: PlanDeriveProjectInput,
    *,
    org_id: UUID | None = None,
) -> DerivedProjectOut:
    """Derive a CollabGoal bound to a CollabPlanGoal (and optional initial CollabWork)."""
    vis = queries._setup(principal, session, org_id)
    uid, oid = _require_user(principal), principal.org_id
    title = _req_title(body.title, "协作目标标题不能为空")
    if body.target_end < body.target_start:
        raise HTTPException(status_code=422, detail=tr("结束日期不能早于开始日期"))
    pg = _get_pg(session, oid, plan_goal_id)
    if (did := body.context_department_id) is not None:
        if not session.exec(
            select(om.Department.id).where(
                om.Department.org_id == oid, om.Department.id == did
            )
        ).one_or_none():
            raise HTTPException(status_code=404, detail=tr("未找到该部门"))
    gk: dict[str, Any] = {"org_id": oid, "title": title, "priority": body.priority}
    gk |= {"description": body.description.strip(), "target_start": body.target_start}
    gk |= {"target_end": body.target_end, "status": cm.GoalStatus.ACTIVE}
    gk |= {"owner_user_id": uid, "context_department_id": did, "plan_goal_id": pg.id}
    gk["auto_execute_enabled"] = bool(body.auto_execute_enabled)
    goal = cm.CollabGoal(**gk)
    session.add(goal)
    session.flush()
    work = None
    if body.initial_work_title and (wt := body.initial_work_title.strip()):
        wk: dict[str, Any] = {"org_id": oid, "goal_id": goal.id, "title": wt}
        wk |= {"window_start": goal.target_start, "window_end": goal.target_end}
        wk |= {"work_kind": cm.WorkKind.EXECUTION, "status": cm.WorkStatus.OPEN}
        work = cm.CollabWork(**wk)
        session.add(work)
        session.flush()
    det: dict[str, JsonValue] = {
        "plan_goal_id": str(pg.id),
        "plan_goal_title": pg.title,
        "project_id": str(goal.id),
        "project_title": goal.title,
        "initial_work_id": str(work.id) if work else None,
        "target_start": goal.target_start.isoformat(),
        "target_end": goal.target_end.isoformat(),
    }
    _plan_audit(
        session,
        principal,
        uid,
        "collab.plan_project_derived",
        "collab_plan_goal",
        pg.id,
        det,
    )
    _, u_map = queries._people(session, oid)
    gs = queries._gsum(goal, principal, vis, u_map, False, {pg.id: pg.title})[0]
    iw = queries.GoalWorkOut.model_validate(work) if work else None
    return DerivedProjectOut(project=gs, initial_work=iw)


def create_plan_doc(
    principal: Principal,
    session: Session,
    plan_goal_id: UUID,
    body: PlanDocCreateInput,
    *,
    org_id: UUID | None = None,
) -> PlanDocOut:
    """Create a planning document or archive a decision from a collab project."""
    vis = queries._setup(principal, session, org_id)
    uid, oid = _require_user(principal), principal.org_id
    title = _req_title(body.title, "文档标题不能为空")
    pg = _get_pg(session, oid, plan_goal_id)
    src_title: str | None = None
    if (spid := body.source_project_id) is not None:
        CG = cm.CollabGoal
        proj = session.exec(
            select(CG).where(CG.org_id == oid, CG.id == spid)
        ).one_or_none()
        if proj is None:
            raise commit_gate.CollabNotFound(tr("未找到该协作项目"))
        src_title = proj.title
    dk: dict[str, Any] = {"org_id": oid, "plan_goal_id": pg.id, "title": title}
    dk |= {"doc_kind": body.doc_kind, "content": body.content}
    dk |= {"author_user_id": uid, "source_project_id": spid}
    doc = cm.CollabPlanDoc(**dk)
    session.add(doc)
    session.flush()
    det: dict[str, JsonValue] = {
        "plan_goal_id": str(pg.id),
        "title": doc.title,
        "doc_kind": doc.doc_kind.value,
        "source_project_id": str(spid) if spid else None,
    }
    _plan_audit(
        session,
        principal,
        uid,
        "collab.plan_doc_archived",
        "collab_plan_doc",
        doc.id,
        det,
    )
    _, u_map = queries._people(session, oid)
    pt = {spid: src_title} if (spid and src_title) else {}
    return _doc_out(doc, principal, vis, u_map, False, pt)[0]


def _extract_proj_refs(event: AuditEvent) -> list[tuple[UUID | None, str | None]]:
    refs: list[tuple[UUID | None, str | None]] = []
    if isinstance(raw := event.details.get("affected_projects"), list):
        for item in raw:
            if isinstance(item, str):
                refs.append((parse_id(item), None))
            elif isinstance(item, Mapping):
                ttl = item.get("title")
                pid = parse_id(item.get("project_id") or item.get("id"))
                refs.append((pid, str(ttl) if isinstance(ttl, str) else None))
    if not refs and (pid := parse_id(event.details.get("project_id"))) is not None:
        ttl = event.details.get("project_title")
        refs.append((pid, str(ttl) if isinstance(ttl, str) else None))
    if not refs and event.target_type == "collab_goal":
        if (pid := parse_id(event.target_id)) is not None:
            refs.append((pid, None))
    return refs


_ID_KEYS = frozenset(
    {"employee_id", "person_id", "source_employee_id", "target_employee_id"}
)
_NAME_KEYS = frozenset({"employee_name", "person_name", "display_name"})


def _redact_val(
    val: JsonValue,
    hidden_ids: Mapping[str, om.Employee],
    hidden_names: Sequence[str],
    placeholder: str,
) -> tuple[JsonValue, bool]:
    red = False
    if isinstance(val, str):
        out = val
        for hid in hidden_ids:
            if hid in out:
                out, red = out.replace(hid, outputs.REDACTED_PERSON_ID), True
        for nm in hidden_names:
            if nm and nm in out:
                out, red = out.replace(nm, placeholder), True
        return out, red
    if isinstance(val, list):
        pairs = [_redact_val(x, hidden_ids, hidden_names, placeholder) for x in val]
        return [p[0] for p in pairs], any(p[1] for p in pairs)
    if isinstance(val, Mapping):
        row_hid = any(
            isinstance(val.get(k), str) and str(val[k]) in hidden_ids for k in _ID_KEYS
        )
        d: dict[str, JsonValue] = {}
        for k, v in val.items():
            ks = str(k)
            if ks in _ID_KEYS and isinstance(v, str) and v in hidden_ids:
                d[ks], red = outputs.REDACTED_PERSON_ID, True
            elif ks in _NAME_KEYS and (
                row_hid or (isinstance(v, str) and v in hidden_names)
            ):
                d[ks], red = placeholder, True
            else:
                rv, rr = _redact_val(v, hidden_ids, hidden_names, placeholder)
                red = red or rr
                d[ks] = rv
        return d, red
    return val, False


def _parse_ts(raw: object, fallback: datetime) -> datetime:
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return fallback
    return fallback


def _resolve_audit_people(
    raw_people: object,
    principal: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
) -> tuple[list[DispatchAuditPersonOut], list[str], bool]:
    out: list[DispatchAuditPersonOut] = []
    hidden_names: list[str] = []
    red = False
    if not isinstance(raw_people, list):
        return out, hidden_names, red
    for entry in raw_people:
        m = entry if isinstance(entry, Mapping) else {}
        eid = parse_id(
            entry if isinstance(entry, str) else (m.get("employee_id") or m.get("id"))
        )
        role = m["role"] if isinstance(m.get("role"), str) else None
        raw_nm = m.get("display_name") or m.get("name")
        emp = emps.get(eid) if eid is not None else None
        if emp is not None and queries._can(principal, vis, emp, gp):
            out.append(
                DispatchAuditPersonOut(
                    employee_id=emp.id, display_name=emp.display_name, role=role
                )
            )
            continue
        red = True
        if emp and emp.display_name:
            hidden_names.append(emp.display_name)
        if isinstance(raw_nm, str) and raw_nm:
            hidden_names.append(raw_nm)
    return out, hidden_names, red


def _audit_item(
    e: AuditEvent,
    principal: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    pt: Mapping[UUID, str],
    hid_emps: Mapping[str, om.Employee],
    placeholder: str,
) -> DispatchAuditOut:
    det = e.details
    is_auto = det.get("mode") == "auto" or e.actor_type == ActorKind.AGENT
    mode_val: Literal["suggest", "auto"] = "auto" if is_auto else "suggest"
    ap_out: list[DispatchAuditProjectOut] = []
    seen_p: set[tuple[UUID | None, str]] = set()
    for pid, rtitle in _extract_proj_refs(e):
        t = (pt.get(pid) if pid else None) or rtitle or (str(pid) if pid else "")
        if t and (pid, t) not in seen_p:
            seen_p.add((pid, t))
            ap_out.append(DispatchAuditProjectOut(project_id=pid, title=t))
    people_out, h_names, red = _resolve_audit_people(
        det.get("affected_people"), principal, vis, emps, gp
    )
    raw_actor = det.get("actor")
    if is_auto or raw_actor == "agent-auto":
        actor_str = "agent-auto"
    elif e.actor_type == ActorKind.USER and (auid := parse_id(e.actor_id)):
        _, uname, a_red = queries._vis_u(principal, vis, auid, u_map, gp)
        if a_red:
            red, actor_str = True, placeholder
            if (emp := u_map.get(auid)) and emp.display_name:
                h_names.append(emp.display_name)
            if isinstance(raw_actor, str):
                h_names.append(raw_actor)
        else:
            actor_str = uname or (str(raw_actor) if isinstance(raw_actor, str) else "")
    else:
        actor_str = str(raw_actor) if isinstance(raw_actor, str) else ""
    ns = sorted({nm for nm in h_names if nm}, key=len, reverse=True)
    keys = (("before", None), ("after", None), ("action", e.action), ("trigger", ""))
    rv = [_redact_val(det.get(k) or fb, hid_emps, ns, placeholder) for k, fb in keys]
    (bv, _), (av, _), (actv, _), (trgv, _) = rv
    out_d: dict[str, Any] = {
        "id": e.id,
        "event_action": e.action,
        "action": str(actv),
        "trigger": str(trgv),
        "actor": actor_str,
        "before": bv,
        "after": av,
        "affected_projects": tuple(ap_out),
        "affected_people": tuple(people_out),
        "has_redacted_cross_department": red or any(f for _, f in rv),
        "mode": mode_val,
        "timestamp": _parse_ts(det.get("timestamp"), e.created_at),
    }
    return DispatchAuditOut(**out_d)


def list_dispatch_audits(
    principal: Principal,
    session: Session,
    *,
    project_id: UUID | None = None,
    limit: int = 50,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> DispatchAuditListOut:
    """List structured dispatch audit events with VisibilityPolicy person redaction."""
    vis = queries._setup(principal, session, org_id)
    oid, gp = principal.org_id, is_authorized_global_planner
    emps, u_map = queries._people(session, oid)
    placeholder = tr("跨部门协作成员（已脱敏）")
    stmt = (
        select(AuditEvent)
        .where(
            AuditEvent.org_id == oid,
            col(AuditEvent.action).startswith("collab.dispatch_", autoescape=True),
        )
        .order_by(col(AuditEvent.created_at).desc(), col(AuditEvent.id).desc())
    )
    if project_id is None:
        events = list(session.exec(stmt.limit(limit)).all())
    else:
        gen = (
            ev
            for ev in session.exec(stmt)
            if any(p == project_id for p, _ in _extract_proj_refs(ev))
        )
        events = list(islice(gen, limit))
    pt = _proj_titles(
        session, oid, {pid for e in events for pid, _ in _extract_proj_refs(e) if pid}
    )
    hid_emps = {
        str(k): v for k, v in emps.items() if not queries._can(principal, vis, v, gp)
    }
    items = tuple(
        _audit_item(e, principal, vis, emps, u_map, gp, pt, hid_emps, placeholder)
        for e in events
    )
    return DispatchAuditListOut(items=items, count=len(items))
