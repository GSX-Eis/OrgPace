"""Read-only Goal/Work queries and manual Goal creation with VisibilityPolicy redaction."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.audit.service import record_audit
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import commit_gate
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.org import models as om


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)


class GoalCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    target_start: date
    target_end: date
    priority: int = Field(default=0, strict=True, ge=-1000, le=1000)
    context_department_id: UUID | None = None
    origin: str = Field(default="web", min_length=1, max_length=50)


class GoalWorkOut(_Out):
    id: UUID
    parent_work_id: UUID | None = None
    title: str
    deliverable: str = ""
    required_capabilities: list[dict[str, JsonValue]] = Field(default_factory=list)
    window_start: date
    window_end: date
    work_kind: cm.WorkKind
    headcount: int | None = None
    allocation_percent: int | None = None
    status: cm.WorkStatus


class GoalRelationOut(_Out):
    id: UUID | None = None
    relation_kind: cm.RelationKind
    source_work_id: UUID | None = None
    target_work_id: UUID | None = None
    dependency_kind: cm.DependencyKind | None = None
    work_id: UUID | None = None
    source_employee_id: UUID | None = None
    source_employee_name: str | None = None
    target_employee_id: UUID | None = None
    target_employee_name: str | None = None
    collaboration_kind: cm.CollaborationKind | None = None
    person_redacted: bool = False


class GoalCommitmentOut(_Out):
    id: UUID | None = None
    work_id: UUID
    employee_id: UUID | None = None
    employee_name: str | None = None
    role_in_work: str
    allocation_percent: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: cm.CommitmentStatus
    tracking_state: cm.CommitmentTrackingState
    linked_task_id: UUID | None = None
    person_redacted: bool = False


class GoalSummary(_Out):
    id: UUID
    title: str
    description: str
    target_start: date
    target_end: date
    priority: int
    status: cm.GoalStatus
    owner_user_id: UUID | None = None
    owner_name: str | None = None
    is_owner: bool = False
    origin: str
    context_department_id: UUID | None = None
    revision: int
    created_at: datetime


class GoalDetail(GoalSummary):
    visibility_mode: cp.VisibilityMode
    has_redacted_cross_department: bool = False
    works: tuple[GoalWorkOut, ...] = ()
    relations: tuple[GoalRelationOut, ...] = ()
    commitments: tuple[GoalCommitmentOut, ...] = ()


def _setup(p: Principal, db: Session, oid: UUID | None) -> cp.VisibilityMode:
    if oid is not None and oid != p.org_id:
        raise cp.CollabForbidden("跨租户访问被拒绝")
    require_enabled(p, db)
    q = select(CapacitySetting).where(CapacitySetting.org_id == p.org_id)
    row = db.exec(q).one_or_none()
    if row is None:
        return cp.VisibilityMode.DEPARTMENT_SCOPED
    return cp.VisibilityMode(row.visibility_mode)


def _people(
    db: Session, oid: UUID
) -> tuple[dict[UUID, om.Employee], dict[UUID, om.Employee | None]]:
    E, OM = om.Employee, om.OrgMembership
    emps = {e.id: e for e in db.exec(select(E).where(E.org_id == oid)).all()}
    rows = db.exec(select(OM.user_id, OM.employee_id).where(OM.org_id == oid)).all()
    return emps, {u: emps.get(e) if e else None for u, e in rows}


def _can(p: Principal, m: cp.VisibilityMode, emp: om.Employee | None, gp: bool) -> bool:
    return emp is not None and cp.VisibilityPolicy.can_view_person_detail(
        p,
        mode=m,
        employee_org_id=emp.org_id,
        employee_id=emp.id,
        employee_department_id=emp.department_id,
        is_authorized_global_planner=gp,
    )


def _vis_u(
    p: Principal,
    m: cp.VisibilityMode,
    uid: UUID,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
) -> tuple[UUID | None, str | None, bool]:
    emp = u_map.get(uid)
    priv = m == cp.VisibilityMode.OPEN or p.is_org_admin or gp
    if p.user_id == uid or (uid in u_map and (priv or _can(p, m, emp, gp))):
        return uid, emp.display_name if emp else None, False
    return None, None, True


def _gsum(
    g: cm.CollabGoal,
    p: Principal,
    m: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
) -> tuple[GoalSummary, bool]:
    uid, uname, red = _vis_u(p, m, g.owner_user_id, u_map, gp)
    u: dict[str, Any] = {
        "owner_user_id": uid,
        "owner_name": uname,
        "is_owner": p.user_id == g.owner_user_id,
    }
    return GoalSummary.model_validate(g).model_copy(update=u), red


def _grows(db: Session, m: type[Any], oid: UUID, gid: UUID, *ord_: Any) -> list[Any]:
    q = select(m).where(m.org_id == oid, m.goal_id == gid).order_by(*ord_)
    return list(db.exec(q).all())


def list_goals(
    principal: Principal,
    session: Session,
    *,
    status: cm.GoalStatus | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> list[GoalSummary]:
    """List collaboration goals for the caller's org with VisibilityPolicy redaction."""
    vis = _setup(principal, session, org_id)
    _, u_map = _people(session, principal.org_id)
    CG, gp = cm.CollabGoal, is_authorized_global_planner
    q = select(CG).where(CG.org_id == principal.org_id)
    if status is not None:
        q = q.where(CG.status == status)
    rows = session.exec(q.order_by(col(CG.created_at).desc(), col(CG.id))).all()
    return [_gsum(g, principal, vis, u_map, gp)[0] for g in rows]


def get_goal_detail(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> GoalDetail:
    """Fetch a collaboration goal with redacted works, relations, and commitments."""
    vis = _setup(principal, session, org_id)
    gp, oid = is_authorized_global_planner, principal.org_id
    CG, CW, CR, CC = (
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabRelation,
        cm.CollabCommitment,
    )
    gq = select(CG).where(CG.org_id == oid, CG.id == goal_id)
    if (goal := session.exec(gq).one_or_none()) is None:
        raise commit_gate.CollabNotFound()
    emps, u_map = _people(session, oid)
    works = _grows(session, CW, oid, goal_id, col(CW.window_start), col(CW.id))
    rels = _grows(session, CR, oid, goal_id, col(CR.id))
    cmts = _grows(session, CC, oid, goal_id, col(CC.start_date), col(CC.id))
    summary, red = _gsum(goal, principal, vis, u_map, gp)

    rels_out, seen_r = [], set()
    for r in rels:
        if r.relation_kind == cm.RelationKind.WORK_DEPENDENCY:
            rels_out.append(GoalRelationOut.model_validate(r))
            continue
        se = emps.get(r.source_employee_id) if r.source_employee_id else None
        te = emps.get(r.target_employee_id) if r.target_employee_id else None
        sok, tok = _can(principal, vis, se, gp), _can(principal, vis, te, gp)
        if sok and tok and se and te:
            nm = {"source_employee_name": se.display_name}
            nm["target_employee_name"] = te.display_name
            rels_out.append(GoalRelationOut.model_validate(r).model_copy(update=nm))
            continue
        red = True
        sv, tv = se.id if sok and se else None, te.id if tok and te else None
        if (rk := (r.work_id, sv, tv, r.collaboration_kind)) not in seen_r:
            seen_r.add(rk)
            d: dict[str, Any] = {"relation_kind": r.relation_kind, "work_id": r.work_id}
            d |= {"source_employee_id": sv, "target_employee_id": tv}
            d["source_employee_name"] = se.display_name if sv and se else None
            d["target_employee_name"] = te.display_name if tv and te else None
            d |= {"collaboration_kind": r.collaboration_kind, "person_redacted": True}
            rels_out.append(GoalRelationOut(**d))

    cmts_out, seen_c = [], set()
    for c in cmts:
        emp = emps.get(c.employee_id)
        if _can(principal, vis, emp, gp) and emp is not None:
            upd = {"employee_name": emp.display_name}
            cmts_out.append(GoalCommitmentOut.model_validate(c).model_copy(update=upd))
            continue
        red = True
        if (ck := (c.work_id, c.role_in_work, c.status)) not in seen_c:
            seen_c.add(ck)
            cd: dict[str, Any] = {"work_id": c.work_id, "role_in_work": c.role_in_work}
            cd |= {"status": c.status, "tracking_state": c.tracking_state}
            cmts_out.append(GoalCommitmentOut(**cd, person_redacted=True))

    gd: dict[str, Any] = {**summary.model_dump(), "visibility_mode": vis}
    gd |= {"has_redacted_cross_department": red}
    gd["works"] = tuple(GoalWorkOut.model_validate(w) for w in works)
    gd["relations"], gd["commitments"] = tuple(rels_out), tuple(cmts_out)
    return GoalDetail(**gd)


def create_goal(
    principal: Principal,
    session: Session,
    body: GoalCreateInput,
    *,
    org_id: UUID | None = None,
) -> GoalSummary:
    """Create a manual CollabGoal (context_department_id may be None) and audit it."""
    vis = _setup(principal, session, org_id)
    if principal.actor_type != ActorKind.USER or principal.user_id is None:
        raise cp.CollabForbidden("系统账号不可创建协作目标")
    if not (title := body.title.strip()):
        raise HTTPException(status_code=422, detail="协作目标标题不能为空")
    if body.target_end < body.target_start:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    oid, D, did = principal.org_id, om.Department, body.context_department_id
    if did is not None:
        dq = select(D).where(D.org_id == oid, D.id == did)
        if not session.exec(dq).one_or_none():
            raise HTTPException(status_code=404, detail="未找到该部门")
    gk: dict[str, Any] = {"org_id": oid, "title": title, "priority": body.priority}
    gk |= {"description": body.description, "target_start": body.target_start}
    gk |= {"target_end": body.target_end, "status": cm.GoalStatus.DRAFT}
    gk |= {"owner_user_id": principal.user_id, "context_department_id": did}
    gk |= {"origin": body.origin.strip() or "web", "revision": 1}
    goal = cm.CollabGoal(**gk)
    session.add(goal)
    session.flush()
    det: dict[str, JsonValue] = {"title": goal.title, "origin": goal.origin}
    det["target_start"] = goal.target_start.isoformat()
    det["target_end"] = goal.target_end.isoformat()
    det["context_department_id"] = str(did) if did else None
    record_audit(
        session,
        org_id=oid,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="collab.goal_created",
        target_type="collab_goal",
        target_id=str(goal.id),
        details=det,
    )
    _, u_map = _people(session, oid)
    return _gsum(goal, principal, vis, u_map, False)[0]
