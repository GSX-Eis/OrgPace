"""Read-only Goal/Work queries and manual Goal creation with VisibilityPolicy redaction."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, cast
from uuid import UUID

import pydantic
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool
from sqlmodel import Session, col, select

from app.authz.policies import manages_department
from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import commit_gate, feedback, outputs, patch_codec
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.org import models as om
from app.i18n import tr
from app.models import User

_RED = outputs.REDACTED_PERSON_ID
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
_PUB_TXT_K = frozenset(
    {
        "title",
        "deliverable",
        "description",
        "work_title",
        "source_work_title",
        "target_work_title",
        "source_work_titles",
        "note",
    }
)


def sanitize_collab_display(text: str) -> str:
    """Strip internal graph-theory terms from user-facing display copy."""
    return _INTERNAL_TERM_RE.sub(
        lambda m: tr(_TERM_REPLACEMENTS[m.group(1).lower()]),
        text,
    ).strip()


def sanitize_public_value(v: JsonValue, *, key: str | None = None) -> JsonValue:
    """Sanitize display text fields recursively without altering IDs or ops."""
    if isinstance(v, str):
        return sanitize_collab_display(v) if key in _PUB_TXT_K else v
    if isinstance(v, list):
        return [sanitize_public_value(x, key=key) for x in v]
    if isinstance(v, Mapping):
        return {str(k): sanitize_public_value(val, key=str(k)) for k, val in v.items()}
    return v


def sanitize_public_ops(
    ops: Sequence[Mapping[str, JsonValue]],
) -> tuple[dict[str, JsonValue], ...]:
    """Return copies of public ops with user-visible display strings sanitized."""
    return tuple(
        {str(k): sanitize_public_value(val, key=str(k)) for k, val in op.items()}
        for op in ops
    )


def sanitize_new_goal(
    ng: commit_gate.NewGoalDraftInput,
) -> commit_gate.NewGoalDraftInput:
    """Return a copy of NewGoalDraftInput with user-visible text sanitized."""
    return ng.model_copy(
        update={
            "title": sanitize_collab_display(ng.title),
            "description": sanitize_collab_display(ng.description),
        }
    )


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


class PatchPreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
    allow_elastic: StrictBool = False
    exclude_patch_id: UUID | None = None

    @pydantic.model_validator(mode="after")
    def _check_goal_target(self) -> PatchPreviewInput:
        if (self.goal_id is None) == (self.new_goal is None):
            raise ValueError(tr("必须且只能提供已有目标或新建目标草稿"))
        return self


class PatchGroupMemberInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
    kind: cm.PatchKind = cm.PatchKind.PROPOSE

    @pydantic.model_validator(mode="after")
    def _check_goal_target(self) -> PatchGroupMemberInput:
        if (self.goal_id is None) == (self.new_goal is None):
            raise ValueError(tr("必须且只能提供已有目标或新建目标草稿"))
        return self


class PatchGroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members: list[PatchGroupMemberInput] = Field(min_length=2, max_length=10)
    allow_elastic: StrictBool = False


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
    role_in_work: str | None = None
    allocation_percent: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: cm.CommitmentStatus | None = None
    tracking_state: cm.CommitmentTrackingState | None = None
    linked_task_id: UUID | None = None
    person_redacted: bool = False
    can_complete: bool = False
    can_submit_feedback: bool = False
    has_feedback: bool = False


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
    plan_goal_id: UUID | None = None
    plan_goal_title: str | None = None
    plan_goal_quarter: str | None = None
    auto_execute_enabled: bool = False


class CollaboratorCandidateOut(_Out):
    id: UUID
    display_name: str
    department_id: UUID | None = None
    department_name: str | None = None
    user_id: UUID | None = None


class GoalDetail(GoalSummary):
    visibility_mode: cp.VisibilityMode
    has_redacted_cross_department: bool = False
    works: tuple[GoalWorkOut, ...] = ()
    relations: tuple[GoalRelationOut, ...] = ()
    commitments: tuple[GoalCommitmentOut, ...] = ()


class PatchApprovalOut(_Out):
    id: UUID | None = None
    approval_role: cm.ApprovalRole
    subject_employee_id: UUID | None = None
    subject_employee_name: str | None = None
    approver_user_id: UUID | None = None
    decision: str
    reason: str | None = None
    is_redacted: bool = False
    via: str | None = None
    created_at: datetime | None = None


class PatchGroupMemberSummary(_Out):
    patch_id: UUID
    goal_id: UUID | None = None
    goal_title: str = ""
    status: cm.PatchStatus
    fail_reason: str | None = None


class PatchOut(_Out):
    id: UUID
    goal_id: UUID | None = None
    goal_title: str = ""
    new_goal: commit_gate.NewGoalDraftInput | None = None
    patch_group_id: UUID | None = None
    group_members: tuple[PatchGroupMemberSummary, ...] = ()
    kind: cm.PatchKind
    status: cm.PatchStatus
    fail_reason: str | None = None
    ops: tuple[dict[str, JsonValue], ...] = ()
    allow_elastic: bool = False
    proposed_by_user_id: UUID | None = None
    proposed_by_name: str | None = None
    hold_expires_at: datetime | None = None
    committed_at: datetime | None = None
    base_revision: int
    created_at: datetime
    approvals: tuple[PatchApprovalOut, ...] = ()
    my_pending_roles: tuple[cm.ApprovalRole, ...] = ()
    visibility_mode: cp.VisibilityMode = cp.VisibilityMode.DEPARTMENT_SCOPED
    has_redacted_cross_department: bool = False


class PatchPreviewOut(_Out):
    goal_id: UUID
    new_goal: commit_gate.NewGoalDraftInput | None = None
    verdict: str
    is_feasible: bool
    hard_findings: tuple[commit_gate.PreviewFinding, ...] = ()
    soft_risks: tuple[commit_gate.PreviewFinding, ...] = ()
    feasibility: outputs.FeasibilityOutput
    expected_approvals: tuple[commit_gate.PreviewApproval, ...] = ()
    can_direct_commit: bool
    graph_fingerprint: str
    committable: bool = True
    non_committable_codes: tuple[str, ...] = ()
    diff_impact: outputs.ImpactDiffOut | None = None
    has_redacted_cross_department: bool = False


class PatchGroupMemberPreviewOut(_Out):
    goal_id: UUID
    new_goal: commit_gate.NewGoalDraftInput | None = None
    expected_approvals: tuple[commit_gate.PreviewApproval, ...] = ()
    can_direct_commit: bool


class PatchGroupPreviewOut(_Out):
    verdict: str
    is_feasible: bool
    hard_findings: tuple[commit_gate.PreviewFinding, ...] = ()
    soft_risks: tuple[commit_gate.PreviewFinding, ...] = ()
    feasibility: outputs.FeasibilityOutput
    can_direct_commit: bool
    graph_fingerprint: str
    committable: bool = True
    non_committable_codes: tuple[str, ...] = ()
    diff_impact: outputs.ImpactDiffOut | None = None
    has_redacted_cross_department: bool = False
    members: tuple[PatchGroupMemberPreviewOut, ...] = ()


class PatchGroupOut(_Out):
    patch_group_id: UUID
    status: cm.PatchStatus
    patches: tuple[PatchOut, ...]


class DraftCardMemberOut(_Out):
    goal_id: UUID | None = None
    goal_title: str
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: tuple[dict[str, JsonValue], ...] = ()
    note: str = ""


class DraftCardOut(_Out):
    card_id: UUID
    goal_id: UUID | None = None
    goal_title: str
    new_goal: commit_gate.NewGoalDraftInput | None = None
    title: str
    ops: tuple[dict[str, JsonValue], ...] = ()
    note: str = ""
    allow_elastic: bool = False
    summary_lines: tuple[str, ...] = ()
    submittable: bool = True
    is_group: bool = False
    members: tuple[DraftCardMemberOut, ...] = ()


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


def _plan_meta(
    db: Session, oid: UUID, goals: Sequence[cm.CollabGoal]
) -> tuple[dict[UUID, str], dict[UUID, str | None]]:
    pids = {g.plan_goal_id for g in goals if g.plan_goal_id is not None}
    if not pids:
        return {}, {}
    PG = cm.CollabPlanGoal
    q = select(PG.id, PG.title, PG.quarter).where(
        PG.org_id == oid, col(PG.id).in_(list(pids))
    )
    titles: dict[UUID, str] = {}
    quarters: dict[UUID, str | None] = {}
    for pid, title, quarter in db.exec(q).all():
        titles[pid] = title
        quarters[pid] = quarter
    return titles, quarters


def _gsum(
    g: cm.CollabGoal,
    p: Principal,
    m: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    plan_titles: Mapping[UUID, str] | None = None,
    plan_quarters: Mapping[UUID, str | None] | None = None,
) -> tuple[GoalSummary, bool]:
    uid, uname, red = _vis_u(p, m, g.owner_user_id, u_map, gp)
    u: dict[str, Any] = {
        "owner_user_id": uid,
        "owner_name": uname,
        "is_owner": p.user_id == g.owner_user_id,
        "plan_goal_title": (
            plan_titles.get(g.plan_goal_id)
            if g.plan_goal_id is not None and plan_titles is not None
            else None
        ),
        "plan_goal_quarter": (
            plan_quarters.get(g.plan_goal_id)
            if g.plan_goal_id is not None and plan_quarters is not None
            else None
        ),
    }
    return GoalSummary.model_validate(g).model_copy(update=u), red


def _is_feedback_mgr(p: Principal, emp: om.Employee) -> bool:
    return (
        p.actor_type == ActorKind.USER
        and p.user_id is not None
        and p.employee_id != emp.id
        and (p.is_org_admin or manages_department(p, emp.department_id))
    )


def commitment_out(
    p: Principal, db: Session, c: cm.CollabCommitment, emp: om.Employee
) -> GoalCommitmentOut:
    """Serialize a CollabCommitment with manager action flags for the caller."""
    im, st, act = _is_feedback_mgr(p, emp), c.status, om.EmploymentStatus.ACTIVE
    done = st == cm.CommitmentStatus.DONE
    hfb = im and done and bool(feedback.has_commitment_feedback(db, p.org_id, [c.id]))
    cfb = im and done and emp.employment_status == act and not hfb
    upd: dict[str, Any] = {"employee_name": emp.display_name, "has_feedback": hfb}
    upd |= {"can_complete": im and st == cm.CommitmentStatus.ACTIVE}
    return GoalCommitmentOut.model_validate(c).model_copy(
        update=upd | {"can_submit_feedback": cfb}
    )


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
    pt, pq = _plan_meta(session, principal.org_id, rows)
    return [_gsum(g, principal, vis, u_map, gp, pt, pq)[0] for g in rows]


def list_collaborator_candidates(
    principal: Principal,
    session: Session,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> list[CollaboratorCandidateOut]:
    """List active collaborator invite candidates obeying VisibilityPolicy."""
    vis = _setup(principal, session, org_id)
    E, D, OM, gp = (
        om.Employee,
        om.Department,
        om.OrgMembership,
        is_authorized_global_planner,
    )
    active_users_q = (
        select(OM.employee_id, OM.user_id)
        .join(User, col(User.id) == OM.user_id)
        .where(
            OM.org_id == principal.org_id,
            col(OM.employee_id).is_not(None),
            User.is_active,
        )
    )
    emp_users = {
        eid: uid for eid, uid in session.exec(active_users_q).all() if eid is not None
    }
    q = (
        select(E.id, E.display_name, E.department_id, D.name)
        .outerjoin(
            D, (col(D.org_id) == col(E.org_id)) & (col(D.id) == col(E.department_id))
        )
        .where(
            E.org_id == principal.org_id,
            E.employment_status == om.EmploymentStatus.ACTIVE,
        )
        .order_by(col(E.display_name), col(E.id))
    )
    return [
        CollaboratorCandidateOut(
            id=eid,
            display_name=name,
            department_id=did,
            department_name=dname,
            user_id=emp_users.get(eid),
        )
        for eid, name, did, dname in session.exec(q).all()
        if cp.VisibilityPolicy.can_view_person_detail(
            principal,
            mode=vis,
            employee_org_id=principal.org_id,
            employee_id=eid,
            employee_department_id=did,
            is_authorized_global_planner=gp,
        )
    ]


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
    pt, pq = _plan_meta(session, oid, [goal])
    summary, red = _gsum(goal, principal, vis, u_map, gp, pt, pq)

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

    vis_map: dict[UUID, tuple[om.Employee, bool]] = {}
    for c in cmts:
        emp = emps.get(c.employee_id)
        if _can(principal, vis, emp, gp) and emp is not None:
            vis_map[c.id] = (emp, _is_feedback_mgr(principal, emp))
    elig = [
        c.id
        for c in cmts
        if (entry := vis_map.get(c.id)) is not None
        and entry[1]
        and c.status == cm.CommitmentStatus.DONE
    ]
    recorded_fb = (
        feedback.has_commitment_feedback(session, oid, elig) if elig else set()
    )

    cmts_out, seen_c = [], set()
    for c in cmts:
        if (entry := vis_map.get(c.id)) is not None:
            emp, is_mgr = entry
            is_done = c.status == cm.CommitmentStatus.DONE
            has_fb = (c.id in recorded_fb) if (is_mgr and is_done) else False
            can_fb = (
                is_mgr
                and is_done
                and emp.employment_status == om.EmploymentStatus.ACTIVE
                and not has_fb
            )
            upd: dict[str, Any] = {
                "employee_name": emp.display_name,
                "can_complete": is_mgr and c.status == cm.CommitmentStatus.ACTIVE,
                "can_submit_feedback": can_fb,
                "has_feedback": has_fb,
            }
            cmts_out.append(GoalCommitmentOut.model_validate(c).model_copy(update=upd))
            continue
        red = True
        if c.work_id not in seen_c:
            seen_c.add(c.work_id)
            cmts_out.append(GoalCommitmentOut(work_id=c.work_id, person_redacted=True))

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


_SAFE_OPS = frozenset(
    "add_work remove_work shift_work_window remove_relation remove_commitment".split()
)


def _work_titles(db: Session, oid: UUID, gids: Collection[UUID]) -> dict[str, str]:
    if not gids:
        return {}
    CW = cm.CollabWork
    q = select(CW.id, CW.title).where(CW.org_id == oid, col(CW.goal_id).in_(list(gids)))
    return {str(wid): title for wid, title in db.exec(q).all()}


_COMM_FIELDS = frozenset(
    {
        "commitment_id",
        "person_id",
        "work_id",
        "allocation_percent",
        "start_date",
        "end_date",
        "role_in_work",
        "work_title",
    }
)
_WORK_DEP_FIELDS = frozenset(
    {
        "relation_id",
        "relation_type",
        "source_id",
        "target_id",
        "kind",
        "work_id",
        "work_title",
        "source_work_title",
        "target_work_title",
    }
)


def _redact_ops(
    raw_ops: Sequence[Mapping[str, JsonValue]],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    prop_uid: UUID | None = None,
    work_titles: Mapping[str, str] | None = None,
) -> tuple[tuple[dict[str, JsonValue], ...], bool]:
    priv = vis == cp.VisibilityMode.OPEN or p.is_org_admin or gp
    red, sc_s, sr_s, sf_s = False, set[str](), set[Any](), set[tuple[str, str]]()
    wt = work_titles or {}

    def _ve(v: object) -> om.Employee | None:
        eid = commit_gate._opt_uuid(v) if isinstance(v, str) else None
        e = emps.get(eid) if eid is not None else None
        return e if e is not None and _can(p, vis, e, gp) else None

    def _wt(d: dict[str, Any], wid: object, fk: str = "work_title") -> None:
        if isinstance(wid, str) and (t := wt.get(wid)):
            d[fk] = t

    def _mc(raw: object, sw: set[str]) -> tuple[Any, bool]:
        nonlocal red
        if not isinstance(raw, Mapping):
            return raw, True
        if (e := _ve(raw.get("person_id"))) is not None:
            d = {str(k): v for k, v in raw.items() if k in _COMM_FIELDS}
            d["person_name"] = e.display_name
            _wt(d, d.get("work_id"))
            return d, True
        red, wid = True, raw.get("work_id")
        if (wk := str(wid or "")) in sw:
            return None, False
        sw.add(wk)
        d = {"work_id": wid, "person_id": _RED, "person_redacted": True}
        _wt(d, wid)
        return d, True

    def _mr(raw: object, sr: set[Any]) -> tuple[Any, bool]:
        nonlocal red
        if not isinstance(raw, Mapping):
            return raw, True
        rt = raw.get("relation_type")
        if rt == "work_dependency":
            d = {str(k): v for k, v in raw.items() if k in _WORK_DEP_FIELDS}
            _wt(d, d.get("source_id"), "source_work_title")
            _wt(d, d.get("target_id"), "target_work_title")
            return d, True
        if rt != "person_collaboration":
            return raw, True
        se, te = _ve(raw.get("source_id")), _ve(raw.get("target_id"))
        if se and te:
            s, t = raw.get("source_id"), raw.get("target_id")
        else:
            red, g = True, raw.get
            s, t = (g("source_id") if se else _RED), (g("target_id") if te else _RED)
            rk = (str(g("work_id") or ""), str(s), str(t), str(g("kind") or ""))
            if rk in sr:
                return None, False
            sr.add(rk)
        d = {str(k): raw[k] for k in ("relation_type", "work_id", "kind") if k in raw}
        if se and te and "relation_id" in raw:
            d["relation_id"] = raw["relation_id"]
        d["source_id"], d["target_id"] = s, t
        if not (se and te):
            d["person_redacted"] = True
        _wt(d, d.get("work_id"))
        for e, fn_ in ((se, "source_person_name"), (te, "target_person_name")):
            if e:
                d[fn_] = e.display_name
        return d, True

    out: list[dict[str, JsonValue]] = []
    smap: dict[Any, tuple[str, Any, set[Any]]] = {
        "upsert_commitment": ("commitment", _mc, sc_s),
        "add_relation": ("relation", _mr, sr_s),
    }
    for item in raw_ops:
        op, k = dict(item), item.get("op")
        if k in smap:
            fk, fn, ss = smap[k]
            v, kp = fn(op.get(fk), ss)
            if not kp:
                continue
            op[fk] = cast(JsonValue, v)
        elif k in {"split_work", "merge_works"}:
            if k == "split_work":
                _wt(op, op.get("source_work_id"))
            elif isinstance(sw := op.get("source_work_ids"), list) and wt:
                if ts := [wt[w] for w in sw if isinstance(w, str) and w in wt]:
                    op["source_work_titles"] = cast(JsonValue, ts)
            for fk, fn in (("new_commitments", _mc), ("new_relations", _mr)):
                if isinstance(arr := op.get(fk), list):
                    sn: set[Any] = set()
                    kept = [v for x in arr for v, kp in [fn(x, sn)] if kp]
                    op[fk] = cast(JsonValue, kept)
        elif k in {"remove_work", "shift_work_window"}:
            _wt(op, op.get("work_id"))
        elif k == "inject_rt_feedback":
            wid = op.get("work_id")
            if (pid := op.get("person_id")) is not None:
                if (emp := _ve(pid)) is None:
                    red = True
                    if (fkk := (str(op.get("kind") or ""), str(wid or ""))) in sf_s:
                        continue
                    sf_s.add(fkk)
                    wk = {} if wid is None else {"work_id": wid}
                    op = {"op": k, "kind": op.get("kind"), "person_id": _RED, **wk}
                    op["person_redacted"] = True
                else:
                    op["person_name"] = emp.display_name
            else:
                op.pop("person_name", None)
            _wt(op, wid)
        elif k == "patch_meta" and not priv and p.user_id != prop_uid:
            el = item.get("allow_elastic")
            em: dict[str, JsonValue] = {"allow_elastic": el} if type(el) is bool else {}
            red = red or ("note" in item)
            nr: dict[str, JsonValue] = {"note_redacted": True} if "note" in item else {}
            op = {"op": "patch_meta", **nr, **em}
        elif not priv and k != "patch_meta" and k not in _SAFE_OPS:
            red, op = True, {"op": str(k), "redacted": True}
        out.append(op)
    return tuple(out), red


def _pending_roles_for(
    p: Principal,
    db: Session,
    patch: cm.CollabPatch,
    goal: cm.CollabGoal | None,
    apps: Sequence[cm.CollabPatchApproval],
    now: datetime,
    *,
    group_idx: int | None = None,
) -> tuple[cm.ApprovalRole, ...]:
    if (
        patch.status != cm.PatchStatus.PENDING
        or p.actor_type != ActorKind.USER
        or p.user_id is None
        or patch.proposed_by_user_id == p.user_id
    ):
        return ()
    if patch.hold_expires_at and commit_gate._utc(patch.hold_expires_at) <= now:
        return ()
    if any(a.decision == cm.ApprovalDecision.REJECTED for a in apps):
        return ()
    oid, uid = p.org_id, patch.proposed_by_user_id
    try:
        dec = patch_codec.decode_patch(patch.ops)
        patch_codec.validate_patch_scope(goal.id if goal is not None else None, dec)
        _, plan, _, done, _ = commit_gate._approval_state(
            db, oid, goal, patch, dec, now, group_idx=group_idx
        )
    except (
        patch_codec.PatchInvalid,
        sc.PatchError,
        ValueError,
        cp.CollabForbidden,
        commit_gate.PatchConflict,
    ):
        return ()
    roles: set[cm.ApprovalRole] = set()
    for req in plan.required_approvals:
        if commit_gate._rk(req) in done:
            continue
        try:
            cp.ApprovalPolicy.verify_approver(
                db, p, req, org_id=oid, proposed_by_user_id=uid
            )
        except cp.CollabForbidden:
            continue
        roles.add(cm.ApprovalRole(req.approval_role.value))
    sc_role = cm.ApprovalRole.SELF_CONSENT
    return tuple(sorted(roles, key=lambda r: (r != sc_role, r.value)))


def _project_approval_decision(
    a: cm.CollabPatchApproval,
    p: Principal,
    vis: cp.VisibilityMode,
    *,
    is_group: bool,
) -> cp.RedactedApprovalDecision:
    VP, SC = cp.VisibilityPolicy, cm.ApprovalRole.SELF_CONSENT
    sid = a.subject_employee_id
    if is_group and a.decision == cm.ApprovalDecision.REJECTED:
        is_rej = p.user_id == a.approver_user_id or (
            a.approval_role == SC and sid is not None and p.employee_id == sid
        )
        return (
            cp.RedactedApprovalDecision(decision=a.decision.value, reason=a.reason)
            if is_rej
            else cp.RedactedApprovalDecision(decision="not_reached", is_redacted=True)
        )
    if a.approval_role == SC and sid is None and a.decision == "rejected":
        return cp.RedactedApprovalDecision(decision="not_reached", is_redacted=True)
    return VP.redact_rejection_for_viewer(
        p,
        subject_employee_id=sid or UUID(int=0),
        approval_role=a.approval_role.value,
        decision=a.decision.value,
        reason=a.reason,
        org_id=p.org_id,
        mode=vis,
    )


def _neutral_fail_reason(patch: cm.CollabPatch, r_rej: bool, v_rej: bool) -> str | None:
    keep = not (r_rej and not v_rej and patch.fail_reason not in (None, "expired"))
    return patch.fail_reason if keep else "not_reached"


def _serialize_patch(
    patch: cm.CollabPatch,
    g_title: str,
    apps: Sequence[cm.CollabPatchApproval],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    my_pending_roles: tuple[cm.ApprovalRole, ...] = (),
    work_titles: Mapping[str, str] | None = None,
    new_goal: commit_gate.NewGoalDraftInput | None = None,
    group_members: tuple[PatchGroupMemberSummary, ...] = (),
) -> PatchOut:
    pu = patch.proposed_by_user_id
    p_uid, p_name, p_red = _vis_u(p, vis, pu, u_map, gp)
    ops_out, ops_red = _redact_ops(patch.ops, p, vis, emps, gp, pu, work_titles)
    red, out, r_rej, v_rej = p_red or ops_red, [], False, False
    seen_ra: set[tuple[cm.ApprovalRole, str, bool]] = set()
    is_group = patch.patch_group_id is not None
    for a in apps:
        semp = emps.get(sid) if (sid := a.subject_employee_id) is not None else None
        sok = sid is None or _can(p, vis, semp, gp)
        auid, _, ured = _vis_u(p, vis, a.approver_user_id, u_map, gp)
        red = red or (not sok) or ured
        rad = _project_approval_decision(a, p, vis, is_group=is_group)
        r_rej = r_rej or rad.is_redacted
        v_rej = v_rej or (not rad.is_redacted and rad.decision == "rejected")
        ak: dict[str, Any] = {"approval_role": a.approval_role, "reason": rad.reason}
        ak |= {"decision": rad.decision, "is_redacted": rad.is_redacted}
        if rad.is_redacted or not sok or auid is None:
            if (ak_k := (a.approval_role, rad.decision, rad.is_redacted)) in seen_ra:
                continue
            seen_ra.add(ak_k)
        else:
            ak |= {"id": a.id, "via": a.via, "approver_user_id": auid}
            ak["subject_employee_id"] = sid
            ak["subject_employee_name"] = semp.display_name if semp else None
        out.append(PatchApprovalOut(**ak))
    fr = _neutral_fail_reason(patch, r_rej, v_rej)
    upd: dict[str, Any] = {
        "goal_title": g_title,
        "new_goal": new_goal,
        "fail_reason": fr,
        "ops": ops_out,
        "allow_elastic": patch_codec.extract_allow_elastic(patch.ops),
    }
    upd |= {"proposed_by_user_id": p_uid, "proposed_by_name": p_name}
    upd |= {"approvals": tuple(out), "my_pending_roles": my_pending_roles}
    upd |= {"group_members": group_members}
    upd |= {"visibility_mode": vis, "has_redacted_cross_department": red}
    return PatchOut.model_validate(patch).model_copy(update=upd)


def _query_patches(
    p: Principal,
    db: Session,
    *,
    gid: UUID | None = None,
    pid: UUID | None = None,
    group_id: UUID | None = None,
    st: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
    gp: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> list[PatchOut]:
    vis, PS = _setup(p, db, org_id), cm.PatchStatus
    bad_p = p.actor_type != ActorKind.USER or p.user_id is None
    if pending_for_me and (bad_p or st not in (None, PS.PENDING)):
        return []
    CP, CPA, CG, oid = cm.CollabPatch, cm.CollabPatchApproval, cm.CollabGoal, p.org_id
    q, est = select(CP).where(CP.org_id == oid), PS.PENDING if pending_for_me else st
    for fld, val in (
        (CP.id, pid),
        (CP.goal_id, gid),
        (CP.patch_group_id, group_id),
        (CP.status, est),
    ):
        if val is not None:
            q = q.where(fld == val)
    if not (rows := db.exec(q.order_by(col(CP.created_at).desc(), col(CP.id))).all()):
        return []
    grp_ids = sorted({r.patch_group_id for r in rows if r.patch_group_id is not None})
    grp_rows = (
        list(
            db.exec(
                select(CP)
                .where(CP.org_id == oid, col(CP.patch_group_id).in_(grp_ids))
                .order_by(col(CP.created_at), col(CP.id))
            ).all()
        )
        if grp_ids
        else []
    )
    pids = sorted({*(r.id for r in rows), *(mr.id for mr in grp_rows)})
    gids = sorted({r.goal_id for r in (*rows, *grp_rows) if r.goal_id})
    gq = select(CG).where(CG.org_id == oid, col(CG.id).in_(gids))
    goals = {g.id: g for g in db.exec(gq).all()} if gids else {}
    amap: dict[UUID, list[cm.CollabPatchApproval]] = defaultdict(list)
    aq = select(CPA).where(CPA.org_id == oid, col(CPA.patch_id).in_(pids))
    for a in db.exec(aq.order_by(col(CPA.created_at), col(CPA.id))).all():
        amap[a.patch_id].append(a)
    emps, u_map = _people(db, oid)
    work_titles = _work_titles(db, oid, gids)
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    out, NG = list[PatchOut](), commit_gate.NewGoalDraftInput

    def _holder(
        row: cm.CollabPatch,
    ) -> tuple[Any, commit_gate.NewGoalDraftInput | None]:
        ng = (
            NG.model_validate(row.new_goal_payload)
            if not row.goal_id and row.new_goal_payload
            else None
        )
        return ((goals.get(row.goal_id) if row.goal_id is not None else None) or ng), ng

    grp_red = {}
    for gid in grp_ids:
        rads = [
            _project_approval_decision(a, p, vis, is_group=True)
            for mr in grp_rows
            if mr.patch_group_id == gid
            for a in amap.get(mr.id, ())
        ]
        grp_red[gid] = (
            any(x.is_redacted for x in rads),
            any(not x.is_redacted and x.decision == "rejected" for x in rads),
        )
    grp_sums: dict[UUID, list[PatchGroupMemberSummary]] = defaultdict(list)
    grp_idx: dict[UUID, int] = {}
    grp_pos: dict[UUID, int] = defaultdict(int)
    for mr in grp_rows:
        mh, _ = _holder(mr)
        if (gid := mr.patch_group_id) is not None:
            grp_idx[mr.id] = grp_pos[gid]
            grp_pos[gid] += 1
            if mh is not None:
                r_rej_g, v_rej_g = grp_red[gid]
                grp_sums[gid].append(
                    PatchGroupMemberSummary(
                        patch_id=mr.id,
                        goal_id=mr.goal_id,
                        goal_title=mh.title,
                        status=mr.status,
                        fail_reason=_neutral_fail_reason(mr, r_rej_g, v_rej_g),
                    )
                )
    for r in rows:
        holder, ng = _holder(r)
        if holder is None:
            continue
        goal = goals.get(r.goal_id) if r.goal_id is not None else None
        pa = amap.get(r.id, ())
        roles = _pending_roles_for(
            p, db, r, goal, pa, eff_now, group_idx=grp_idx.get(r.id)
        )
        if not (pending_for_me and not roles):
            gms = (
                tuple(grp_sums.get(r.patch_group_id, ()))
                if r.patch_group_id is not None
                else ()
            )
            out.append(
                _serialize_patch(
                    r,
                    holder.title,
                    pa,
                    p,
                    vis,
                    emps,
                    u_map,
                    gp,
                    roles,
                    work_titles,
                    ng,
                    gms,
                )
            )
    return out


def list_patches(
    principal: Principal,
    session: Session,
    *,
    goal_id: UUID | None = None,
    patch_group_id: UUID | None = None,
    status: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> list[PatchOut]:
    """List collaboration patches with rejection redaction and pending_for_me filter."""
    kw: dict[str, Any] = {
        "gid": goal_id,
        "group_id": patch_group_id,
        "st": status,
        "now": now,
        "org_id": org_id,
    }
    kw |= {"pending_for_me": pending_for_me, "gp": is_authorized_global_planner}
    return _query_patches(principal, session, **kw)


def get_patch_detail(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> PatchOut:
    """Fetch a single collaboration patch with redacted approvals and ops."""
    gp = is_authorized_global_planner
    rows = _query_patches(principal, session, pid=patch_id, gp=gp, org_id=org_id)
    if not rows:
        raise commit_gate.CollabNotFound()
    return rows[0]


def get_patch_group_detail(
    principal: Principal,
    session: Session,
    patch_group_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> PatchGroupOut:
    """Fetch all member patches belonging to a linked patch group."""
    rows = _query_patches(
        principal,
        session,
        group_id=patch_group_id,
        gp=is_authorized_global_planner,
        org_id=org_id,
    )
    if not rows:
        raise commit_gate.CollabNotFound(tr("未找到该协作联动提议组"))
    ordered = tuple(sorted(rows, key=lambda r: (r.created_at, r.id)))
    st = (
        cm.PatchStatus.PENDING
        if any(r.status == cm.PatchStatus.PENDING for r in ordered)
        else ordered[0].status
    )
    return PatchGroupOut(patch_group_id=patch_group_id, status=st, patches=ordered)


def _agg_findings(
    fs: Sequence[commit_gate.PreviewFinding], priv: bool
) -> tuple[commit_gate.PreviewFinding, ...]:
    if priv:
        return tuple(fs)
    out, seen = list[commit_gate.PreviewFinding](), set[tuple[Any, ...]]()
    for f in fs:
        if f.person_id is None and f.message == f.code:
            if (k := (f.code, f.severity, f.work_id, f.goal_id)) in seen:
                continue
            seen.add(k)
            f = f.model_copy(update={"week_start": None, "details": {}})
        out.append(f)
    return tuple(out)


def _validate_exclude_patch(
    db: Session,
    oid: UUID,
    gid: UUID | None,
    new_goal: commit_gate.NewGoalDraftInput | None,
    excl: UUID,
    dec: sc.GraphPatch,
    eff_now: datetime,
) -> None:
    ep = db.exec(
        select(cm.CollabPatch).where(
            cm.CollabPatch.org_id == oid, cm.CollabPatch.id == excl
        )
    ).one_or_none()
    ok = False
    if (
        ep is not None
        and ep.goal_id == gid
        and ep.status == cm.PatchStatus.PENDING
        and ep.hold_expires_at is not None
        and commit_gate._utc(ep.hold_expires_at) > eff_now
    ):
        try:
            ep_dec, cg = patch_codec.decode_patch(ep.ops), commit_gate
            if gid is not None:
                ok = ep_dec.ops == dec.ops
            elif new_goal is not None and ep.new_goal_payload is not None:
                eg = cg._draft_goal_uuid(oid, new_goal, salt=cg._draft_goal_salt(False))
                ok = (
                    cg.NewGoalDraftInput.model_validate(ep.new_goal_payload) == new_goal
                )
                ok = (
                    ok
                    and cg._rebind_patch_goal(ep_dec, eg).ops
                    == cg._rebind_patch_goal(dec, eg).ops
                )
        except patch_codec.PatchInvalid, pydantic.ValidationError:
            ok = False
    if not ok:
        raise HTTPException(
            status_code=422,
            detail={
                "message": tr("指定的待排除协作提议不存在或与当前预览不一致"),
                "codes": ["invalid_exclude_patch_id"],
            },
        )


def preview_goal_patch(
    principal: Principal,
    session: Session,
    body: PatchPreviewInput,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> PatchPreviewOut:
    """Pure read-only sandbox preview combining CommitGate validation and diff_impact."""
    vis, gp = _setup(principal, session, org_id), is_authorized_global_planner
    dec = patch_codec.decode_patch(body.ops)
    if body.note and not dec.note:
        dec = sc.GraphPatch(ops=dec.ops, note=body.note)
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    oid, ex_id = principal.org_id, body.exclude_patch_id
    if ex_id is not None:
        _validate_exclude_patch(
            session, oid, body.goal_id, body.new_goal, ex_id, dec, eff_now
        )
    kw_p: dict[str, Any] = {
        "new_goal": body.new_goal,
        "allow_elastic": body.allow_elastic,
        "now": eff_now,
    }
    kw_p |= {"is_authorized_global_planner": gp, "exclude_patch_id": ex_id}
    try:
        pv, raw_diff = commit_gate.preview_patch_with_impact(
            principal, session, body.goal_id, dec, **kw_p
        )
    except commit_gate.PatchValidationFailed as exc:
        det = {"message": "沙盒变更无法应用，请核对后重试", "codes": list(exc.codes)}
        raise HTTPException(status_code=422, detail=det) from exc
    pf, di, dep_red = pv.feasibility, None, False
    if raw_diff is not None:
        emps, _ = _people(session, principal.org_id)
        dg = (
            {pv.goal_id: (principal.user_id, body.new_goal.context_department_id)}
            if body.new_goal is not None
            else None
        )
        di, dep_red = outputs._redact_diff(
            raw_diff,
            principal,
            vis,
            emps,
            gp,
            {},
            db=session,
            draft_goals=dg,
            extra_rels=_patch_rels(dec) or None,
        )
    priv = vis == cp.VisibilityMode.OPEN or principal.is_org_admin or gp
    data = pv.model_dump() | {"diff_impact": di, "new_goal": body.new_goal}
    data["hard_findings"] = _agg_findings(pv.hard_findings, priv)
    data["soft_risks"] = _agg_findings(pv.soft_risks, priv)
    data["has_redacted_cross_department"] = pf.has_redacted_cross_department or dep_red
    return PatchPreviewOut(**data)


def _patch_rels(patch: sc.GraphPatch) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for op in patch.ops:
        rs = (
            (op.relation,)
            if isinstance(op, sc.AddRelation)
            else op.new_relations
            if isinstance(op, (sc.SplitWork, sc.MergeWorks))
            else ()
        )
        for r in rs:
            if r.relation_type == "work_dependency":
                out[r.relation_id] = (r.source_id, r.target_id)
    return out


def decode_group_member_spec(
    m: PatchGroupMemberInput,
) -> commit_gate.PatchGroupMemberSpec:
    dec = patch_codec.decode_patch(m.ops)
    if m.note and not dec.note:
        dec = sc.GraphPatch(ops=dec.ops, note=m.note)
    return commit_gate.PatchGroupMemberSpec(
        patch=dec, goal_id=m.goal_id, new_goal=m.new_goal, kind=m.kind
    )


def preview_goal_patch_group(
    principal: Principal,
    session: Session,
    body: PatchGroupInput,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> PatchGroupPreviewOut:
    """Pure read-only sandbox preview for a linked multi-goal patch group."""
    vis, gp = _setup(principal, session, org_id), is_authorized_global_planner
    specs = [decode_group_member_spec(m) for m in body.members]
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    try:
        pv, raw_diff = commit_gate.preview_patch_group_with_impact(
            principal,
            session,
            specs,
            allow_elastic=body.allow_elastic,
            is_authorized_global_planner=gp,
            now=eff_now,
        )
    except commit_gate.PatchValidationFailed as exc:
        det = {"message": "沙盒变更无法应用，请核对后重试", "codes": list(exc.codes)}
        raise HTTPException(status_code=422, detail=det) from exc
    pf, di, dep_red = pv.feasibility, None, False
    if raw_diff is not None:
        emps, _ = _people(session, principal.org_id)
        dg = {
            m.goal_id: (principal.user_id, m.new_goal.context_department_id)
            for m in pv.members
            if m.new_goal is not None and m.goal_id is not None
        }
        er = {
            k: v
            for idx, sp in enumerate(specs)
            for k, v in _patch_rels(
                commit_gate._scope_temp_ids(idx, sp.patch)
                if len(specs) > 1
                else sp.patch
            ).items()
        }
        di, dep_red = outputs._redact_diff(
            raw_diff,
            principal,
            vis,
            emps,
            gp,
            {},
            db=session,
            draft_goals=dg or None,
            extra_rels=er or None,
        )
    priv = vis == cp.VisibilityMode.OPEN or principal.is_org_admin or gp
    data = pv.model_dump() | {"diff_impact": di}
    data["hard_findings"] = _agg_findings(pv.hard_findings, priv)
    data["soft_risks"] = _agg_findings(pv.soft_risks, priv)
    data["has_redacted_cross_department"] = pf.has_redacted_cross_department or dep_red
    return PatchGroupPreviewOut(**data)


def require_draft_card_access(
    p: Principal, db: Session, *, org_id: UUID | None = None
) -> cp.VisibilityMode:
    """Validate draft-card caller eligibility (read-only)."""
    vis = _setup(p, db, org_id)
    if p.actor_type != ActorKind.USER or p.employee_id is None:
        raise commit_gate.CollabNotFound("未找到该协作草稿卡")
    return vis


def _parse_draft_target(
    p: Principal, db: Session, src: Mapping[str, Any]
) -> tuple[cm.CollabGoal | None, commit_gate.NewGoalDraftInput | None]:
    miss = commit_gate.CollabNotFound("未找到该协作草稿卡")
    ag, raw_ng = src.get("goal_id"), src.get("new_goal")
    if (ag is None) == (raw_ng is None):
        raise patch_codec.PatchInvalid(tr("必须且只能提供已有目标或新建目标草稿"))
    if ag is not None:
        gid, CG = commit_gate._opt_uuid(str(ag)), cm.CollabGoal
        gq = select(CG).where(CG.org_id == p.org_id, CG.id == gid)
        if gid is None or (goal := db.exec(gq).one_or_none()) is None:
            raise miss
        return goal, None
    try:
        ng = commit_gate.NewGoalDraftInput.model_validate(raw_ng)
    except pydantic.ValidationError as exc:
        raise patch_codec.PatchInvalid("Invalid new_goal draft payload") from exc
    if (did := ng.context_department_id) and not commit_gate._has_dept(
        db, p.org_id, did
    ):
        raise miss
    return None, ng


def _decode_draft_ops(
    goal: cm.CollabGoal | None, src: Mapping[str, Any]
) -> tuple[list[JsonValue], str]:
    raw_ops = src.get("ops")
    ops = list(raw_ops) if isinstance(raw_ops, list) else []
    dec = patch_codec.decode_patch(ops)
    if not dec.ops:
        raise patch_codec.PatchInvalid("Patch ops must not be empty")
    patch_codec.validate_patch_scope(goal.id if goal is not None else None, dec)
    note = rn if isinstance(rn := src.get("note"), str) else dec.note
    return ops, note


def resolve_draft_card_payload(
    p: Principal,
    db: Session,
    card: Mapping[str, Any],
    draft_payload: Mapping[str, Any] | None = None,
) -> tuple[
    UUID | None, commit_gate.NewGoalDraftInput | None, list[JsonValue], str, bool
]:
    """Extract canonical draft payload from server storage (or unredacted fallback)."""
    single, group = resolve_draft_card_request(p, db, card, draft_payload)
    if group is not None or single is None:
        raise patch_codec.PatchInvalid(
            tr("必须且只能提供已有目标、新建目标草稿或联动提议成员列表")
        )
    return single


def resolve_draft_card_request(
    p: Principal,
    db: Session,
    card: Mapping[str, Any],
    draft_payload: Mapping[str, Any] | None = None,
) -> tuple[
    tuple[UUID | None, commit_gate.NewGoalDraftInput | None, list[JsonValue], str, bool]
    | None,
    PatchGroupInput | None,
]:
    """Resolve either a single-goal draft card or a linked patch_group draft card."""
    src = draft_payload if draft_payload is not None else card.get("arguments")
    if not isinstance(src, Mapping):
        raise commit_gate.CollabNotFound("未找到该协作草稿卡")
    raw_ms, rel = src.get("members"), src.get("allow_elastic")
    if raw_ms is None:
        goal, ng = _parse_draft_target(p, db, src)
        ops, note = _decode_draft_ops(goal, src)
        el = rel if type(rel) is bool else patch_codec.extract_allow_elastic(ops)
        return (goal.id if goal is not None else None, ng, ops, note, el), None
    if src.get("goal_id") is not None or src.get("new_goal") is not None:
        raise patch_codec.PatchInvalid(
            tr("必须且只能提供已有目标、新建目标草稿或联动提议成员列表")
        )
    if not isinstance(raw_ms, list) or not (2 <= len(raw_ms) <= 10):
        raise patch_codec.PatchInvalid(tr("联动提议组至少需要 2 个成员补丁"))
    seen_gids, members = set[UUID](), list[PatchGroupMemberInput]()
    for rm in raw_ms:
        if not isinstance(rm, Mapping):
            raise patch_codec.PatchInvalid("Invalid patch group member payload")
        mg, mng = _parse_draft_target(p, db, rm)
        if mg is not None:
            if mg.id in seen_gids:
                raise patch_codec.PatchInvalid(
                    tr("联动提议组内不能重复包含同一协作目标")
                )
            seen_gids.add(mg.id)
        m_ops, m_note = _decode_draft_ops(mg, rm)
        gid = mg.id if mg is not None else None
        members.append(
            PatchGroupMemberInput(goal_id=gid, new_goal=mng, ops=m_ops, note=m_note)
        )
    any_el = any(patch_codec.extract_allow_elastic(m.ops) for m in members)
    return None, PatchGroupInput(
        members=members, allow_elastic=rel if type(rel) is bool else any_el
    )


def _card_summary_lines(card: Mapping[str, Any], args: Mapping[str, Any]) -> list[str]:
    rl = args.get("summary_lines")
    if isinstance(rl, list):
        return [s.strip() for s in rl if isinstance(s, str) and s.strip()]
    ls: list[str] = []
    for f in fs if isinstance(fs := card.get("fields"), list) else ():
        if isinstance(f, Mapping) and isinstance(lb := f.get("label"), str):
            if isinstance(v := f.get("value"), str) and v.strip():
                ls.append(f"{lb}：{v.strip()}")
    if not ls and isinstance(c := card.get("content"), str) and c.strip():
        ls.append(c.strip())
    return ls


def _decode_note(raw: Sequence[Mapping[str, Any]]) -> str:
    try:
        return patch_codec.decode_patch(raw).note if raw else ""
    except patch_codec.PatchInvalid:
        return ""


def get_draft_card(
    p: Principal,
    db: Session,
    cid: UUID,
    card: Mapping[str, Any],
    vis: cp.VisibilityMode,
    *,
    draft_payload: Mapping[str, Any] | None = None,
) -> DraftCardOut:
    """Project an authorized Bot collab_patch draft card with redaction (zero writes)."""
    oid, args = p.org_id, card.get("arguments")
    miss = commit_gate.CollabNotFound("未找到该协作草稿卡")
    if not isinstance(args, Mapping):
        raise miss
    try:
        resolve_draft_card_request(p, db, card, draft_payload)
        submittable = True
    except patch_codec.PatchInvalid, commit_gate.CollabNotFound:
        submittable = False

    is_grp = (raw_ms := args.get("members")) is not None
    if is_grp and (
        args.get("goal_id")
        or args.get("new_goal")
        or not isinstance(raw_ms, list)
        or not (2 <= len(raw_ms) <= 10)
    ):
        raise miss
    entries = raw_ms if is_grp and isinstance(raw_ms, list) else (args,)
    parsed: list[
        tuple[
            Mapping[str, Any],
            cm.CollabGoal | None,
            commit_gate.NewGoalDraftInput | None,
        ]
    ] = []
    for rm in entries:
        if not isinstance(rm, Mapping):
            raise miss
        try:
            parsed.append((rm, *_parse_draft_target(p, db, rm)))
        except patch_codec.PatchInvalid as exc:
            raise miss from exc

    gids = tuple(mg.id for _, mg, _ in parsed if mg is not None)
    wts, emps = _work_titles(db, oid, gids) if gids else {}, _people(db, oid)[0]
    m_outs, any_el = list[DraftCardMemberOut](), False
    for rm, mg, mng in parsed:
        mxs = rv if isinstance(rv := rm.get("ops"), list) else ()
        mraw = [dict(x) for x in mxs if isinstance(x, Mapping)]
        m_ops, _ = _redact_ops(mraw, p, vis, emps, False, p.user_id, wts)
        any_el = any_el or patch_codec.extract_allow_elastic(mraw)
        mt = sanitize_collab_display(
            mg.title if mg is not None else (mng.title if mng is not None else "")
        )
        mrn = rm.get("note")
        m_outs.append(
            DraftCardMemberOut(
                goal_id=mg.id if mg else None,
                goal_title=mt,
                new_goal=sanitize_new_goal(mng) if mng is not None else None,
                ops=sanitize_public_ops(m_ops),
                note=sanitize_collab_display(
                    mrn if isinstance(mrn, str) else _decode_note(mraw)
                ),
            )
        )

    ls, rn, rel, ct = (
        [sanitize_collab_display(s) for s in _card_summary_lines(card, args)],
        args.get("note"),
        args.get("allow_elastic"),
        card.get("title"),
    )
    el = rel if type(rel) is bool else any_el
    m0 = m_outs[0]
    g_title = sanitize_collab_display(
        tr("、").join(m.goal_title for m in m_outs if m.goal_title)
        if is_grp
        else m0.goal_title
    )
    t_out = sanitize_collab_display(ct) if isinstance(ct, str) and ct else g_title
    n_out = (
        sanitize_collab_display(rn)
        if (is_grp and isinstance(rn, str))
        else ("" if is_grp else m0.note)
    )
    return DraftCardOut(
        card_id=cid,
        goal_id=None if is_grp else m0.goal_id,
        goal_title=g_title,
        new_goal=None if is_grp else m0.new_goal,
        title=t_out,
        ops=() if is_grp else m0.ops,
        note=n_out,
        summary_lines=tuple(ls),
        allow_elastic=el,
        submittable=submittable,
        is_group=is_grp,
        members=tuple(m_outs) if is_grp else (),
    )


def work_dep_edges(
    work_id: UUID, rels: Sequence[cm.CollabRelation]
) -> list[tuple[UUID, cm.DependencyKind]]:
    """Collect incoming finish_to_start / start_to_start dependency edges for work_id."""
    return [
        (r.source_work_id, r.dependency_kind)
        for r in rels
        if r.relation_kind == cm.RelationKind.WORK_DEPENDENCY
        and r.target_work_id == work_id
        and r.source_work_id is not None
        and r.dependency_kind
        in (cm.DependencyKind.FINISH_TO_START, cm.DependencyKind.START_TO_START)
    ]


def predecessors_satisfied(
    work_id: UUID,
    rels: Sequence[cm.CollabRelation],
    work_status_map: Mapping[UUID, cm.WorkStatus],
) -> bool:
    """Return True iff work_id has >= 1 dependency predecessor and every predecessor satisfies its edge kind."""
    edges = work_dep_edges(work_id, rels)
    if not edges:
        return False
    for src_id, dep_kind in edges:
        st = work_status_map.get(src_id)
        if dep_kind == cm.DependencyKind.FINISH_TO_START:
            if st != cm.WorkStatus.DONE:
                return False
        elif dep_kind == cm.DependencyKind.START_TO_START:
            if st not in (cm.WorkStatus.IN_PROGRESS, cm.WorkStatus.DONE):
                return False
        else:
            return False
    return True


@dataclass(frozen=True, slots=True)
class ProjectMemberLoad:
    employee_id: UUID
    display_name: str
    status: Literal["full", "blocked", "free"]
    load_percent: int


@dataclass(frozen=True, slots=True)
class ProjectWorkloadStats:
    dots: tuple[ProjectMemberLoad, ...]
    full_count: int
    blocked_count: int
    free_count: int
    status: Literal["full", "blocked", "free", "idle"]
    has_redacted_cross_department: bool


def _member_load_status(
    eid: UUID,
    emp: om.Employee,
    cs: Sequence[cm.CollabCommitment],
    blk_wids: set[UUID],
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad] | None,
) -> ProjectMemberLoad:
    is_blk = any(
        c.tracking_state == cm.CommitmentTrackingState.OVERDUE or c.work_id in blk_wids
        for c in cs
    )
    is_full, pk = False, 0
    if by_pw is None:
        week_loads: dict[date, int] = defaultdict(int)
        for c in cs:
            for ws in sc.iter_weeks(c.start_date, c.end_date):
                week_loads[ws] += c.allocation_percent
        pk = max(week_loads.values(), default=0)
        is_full = pk >= sc.DEFAULT_WORK_ALLOCATION_PERCENT
    else:
        for c in cs:
            for ws in sc.iter_weeks(c.start_date, c.end_date):
                pwl = by_pw.get((str(eid), ws))
                if pwl is None or pwl.is_insufficient_data:
                    is_blk = True
                    pk = max(pk, c.allocation_percent)
                else:
                    pk = max(pk, pwl.total_load_percent)
                    if (
                        pwl.is_overloaded
                        or pwl.total_load_percent >= pwl.regular_cap_percent
                        or pwl.free_regular_percent <= 0
                    ):
                        is_full = True
    st: Literal["full", "blocked", "free"] = (
        "blocked" if is_blk else "full" if is_full else "free"
    )
    return ProjectMemberLoad(eid, emp.display_name, st, pk)


def compute_project_workload(
    principal: Principal,
    vis: cp.VisibilityMode,
    gp: bool,
    works: Sequence[cm.CollabWork],
    rels: Sequence[cm.CollabRelation],
    cmts: Sequence[cm.CollabCommitment],
    emps: Mapping[UUID, om.Employee],
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad] | None,
    today: date,
) -> ProjectWorkloadStats:
    """Compute unified per-project member loads and primary status using WorldGraph capacities."""
    term_work = (cm.WorkStatus.DONE, cm.WorkStatus.CANCELLED)
    w_status = {w.id: w.status for w in works}
    blk_wids = {
        w.id
        for w in works
        if (w.status not in term_work and w.window_end < today)
        or (
            w.status == cm.WorkStatus.OPEN
            and bool(work_dep_edges(w.id, rels))
            and not predecessors_satisfied(w.id, rels, w_status)
        )
    }
    red, e_cmts = False, defaultdict(list)
    for c in cmts:
        if not _can(principal, vis, emps.get(c.employee_id), gp):
            red = True
            continue
        e_cmts[c.employee_id].append(c)
    dots = tuple(
        _member_load_status(eid, emps[eid], e_cmts[eid], blk_wids, by_pw)
        for eid in sorted(e_cmts, key=str)
    )
    n = len(dots)
    bn = sum(1 for d in dots if d.status == "blocked")
    fn = sum(1 for d in dots if d.status == "full")
    frn = n - bn - fn
    status: Literal["full", "blocked", "free", "idle"] = (
        "blocked"
        if (bn > 0 or (n == 0 and bool(blk_wids)))
        else "full"
        if (n > 0 and fn >= frn and fn > 0)
        else "free"
        if n > 0
        else "idle"
    )
    return ProjectWorkloadStats(dots, fn, bn, frn, status, red)
