"""Read-only Goal/Work queries and manual Goal creation with VisibilityPolicy redaction."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, cast
from uuid import UUID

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
from app.domains.collab import commit_gate, feedback, graph_store, outputs, patch_codec
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.org import models as om
from app.domains.org.service import managed_scope

_RED = outputs.REDACTED_PERSON_ID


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
    goal_id: UUID
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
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


class PatchOut(_Out):
    id: UUID
    goal_id: UUID
    goal_title: str = ""
    kind: cm.PatchKind
    status: cm.PatchStatus
    fail_reason: str | None = None
    ops: tuple[dict[str, JsonValue], ...] = ()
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
    verdict: str
    is_feasible: bool
    hard_findings: tuple[commit_gate.PreviewFinding, ...] = ()
    soft_risks: tuple[commit_gate.PreviewFinding, ...] = ()
    feasibility: outputs.FeasibilityOutput
    expected_approvals: tuple[commit_gate.PreviewApproval, ...] = ()
    can_direct_commit: bool
    graph_fingerprint: str
    diff_impact: outputs.ImpactDiffOut | None = None
    has_redacted_cross_department: bool = False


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


def _is_feedback_mgr(p: Principal, emp: om.Employee) -> bool:
    return (
        p.actor_type == ActorKind.USER
        and p.user_id is not None
        and p.employee_id != emp.id
        and (p.is_org_admin or manages_department(p, emp.department_id))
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


def _redact_ops(
    raw_ops: Sequence[Mapping[str, JsonValue]],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    prop_uid: UUID | None = None,
) -> tuple[tuple[dict[str, JsonValue], ...], bool]:
    priv = vis == cp.VisibilityMode.OPEN or p.is_org_admin or gp
    red, sc_s, sr_s, sf_s = False, set[str](), set[Any](), set[tuple[str, str]]()

    def _ok(v: object) -> bool:
        eid = commit_gate._opt_uuid(v) if isinstance(v, str) else None
        return eid is not None and _can(p, vis, emps.get(eid), gp)

    def _mc(raw: object, sw: set[str]) -> tuple[Any, bool]:
        nonlocal red
        if not isinstance(raw, Mapping) or _ok(raw.get("person_id")):
            return (dict(raw) if isinstance(raw, Mapping) else raw), True
        red, wid = True, raw.get("work_id")
        if (wk := str(wid or "")) in sw:
            return None, False
        sw.add(wk)
        return {"work_id": wid, "person_id": _RED, "person_redacted": True}, True

    def _mr(raw: object, sr: set[Any]) -> tuple[Any, bool]:
        nonlocal red
        rt = raw.get("relation_type") if isinstance(raw, Mapping) else None
        if not isinstance(raw, Mapping) or rt != "person_collaboration":
            return raw, True
        sok, tok = _ok(raw.get("source_id")), _ok(raw.get("target_id"))
        if sok and tok:
            return dict(raw), True
        s = raw.get("source_id") if sok else _RED
        red, t = True, raw.get("target_id") if tok else _RED
        rk = (str(raw.get("work_id") or ""), str(s), str(t), str(raw.get("kind") or ""))
        if rk in sr:
            return None, False
        sr.add(rk)
        base = {str(k): v for k, v in raw.items() if k != "relation_id"}
        return {**base, "source_id": s, "target_id": t, "person_redacted": True}, True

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
            for fk, fn in (("new_commitments", _mc), ("new_relations", _mr)):
                if isinstance(arr := op.get(fk), list):
                    sn: set[Any] = set()
                    kept = [v for x in arr for v, kp in [fn(x, sn)] if kp]
                    op[fk] = cast(JsonValue, kept)
        elif k == "inject_rt_feedback":
            if (pid := op.get("person_id")) is not None and not _ok(pid):
                red, wid = True, item.get("work_id")
                if (fkk := (str(op.get("kind") or ""), str(wid or ""))) in sf_s:
                    continue
                sf_s.add(fkk)
                wk = {} if wid is None else {"work_id": wid}
                op = {"op": k, "kind": op.get("kind"), "person_id": _RED, **wk}
                op["person_redacted"] = True
        elif k == "patch_meta" and not priv and p.user_id != prop_uid:
            red, op = True, {"op": "patch_meta", "note_redacted": True}
        elif not priv and k != "patch_meta" and k not in _SAFE_OPS:
            red, op = True, {"op": str(k), "redacted": True}
        out.append(op)
    return tuple(out), red


def _proposer(
    db: Session, oid: UUID, uid: UUID, u_map: Mapping[UUID, om.Employee | None]
) -> Principal:
    OM, RG, U = om.OrgMembership, om.RoleGrant, ActorKind.USER
    mem = db.exec(select(OM).where(OM.org_id == oid, OM.user_id == uid)).one_or_none()
    if mem is None:
        emp = u_map.get(uid)
        return Principal(U, oid, uid, emp.id if emp else None, False, frozenset())
    gs = db.exec(select(RG).where(RG.org_id == oid, RG.membership_id == mem.id)).all()
    mids = frozenset(
        d for g in gs if g.role == "dept_manager" and (d := g.department_id)
    )
    adm = any(g.role == om.Role.ORG_ADMIN for g in gs)
    return Principal(U, oid, uid, mem.employee_id, adm, managed_scope(db, oid, mids))


def _pending_roles_for(
    p: Principal,
    db: Session,
    patch: cm.CollabPatch,
    goal: cm.CollabGoal,
    apps: Sequence[cm.CollabPatchApproval],
    mode: cp.ApprovalMode,
    pc: dict[UUID, Principal],
    u_map: Mapping[UUID, om.Employee | None],
    now: datetime,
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
    prop = pc.get(uid) or pc.setdefault(uid, _proposer(db, oid, uid, u_map))
    try:
        dec = patch_codec.decode_patch(patch.ops)
        gk: dict[str, Any] = {"goal_ids": (patch.goal_id,), "now": now}
        gk |= {"include_pending_holds": True, "exclude_patch_id": patch.id}
        g = graph_store.load_world_graph(db, oid, **gk)
        ak: dict[str, Any] = {"org_id": oid, "mode": mode, "proposer": prop}
        ak |= {"patch": dec, "graph": g, "goal_owner_user_id": goal.owner_user_id}
        gw = (goal.target_start, goal.target_end)
        plan = cp.ApprovalPolicy.resolve_required_approvals(db, **ak, goal_window=gw)
    except patch_codec.PatchInvalid, sc.PatchError, ValueError, cp.CollabForbidden:
        return ()
    done = {(a.approval_role.value, a.subject_employee_id) for a in apps}
    roles: set[cm.ApprovalRole] = set()
    for req in plan.required_approvals:
        if (req.approval_role.value, req.subject_employee_id) in done:
            continue
        try:
            vk = {"org_id": oid, "proposed_by_user_id": uid}
            cp.ApprovalPolicy.verify_approver(db, p, req, **vk)
        except cp.CollabForbidden:
            continue
        roles.add(cm.ApprovalRole(req.approval_role.value))
    sc_role = cm.ApprovalRole.SELF_CONSENT
    return tuple(sorted(roles, key=lambda r: (r != sc_role, r.value)))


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
) -> PatchOut:
    pu = patch.proposed_by_user_id
    p_uid, p_name, p_red = _vis_u(p, vis, pu, u_map, gp)
    ops_out, ops_red = _redact_ops(patch.ops, p, vis, emps, gp, pu)
    red, out, r_rej, v_rej = p_red or ops_red, [], False, False
    seen_ra: set[tuple[cm.ApprovalRole, str, bool]] = set()
    VP, SC = cp.VisibilityPolicy, cm.ApprovalRole.SELF_CONSENT
    for a in apps:
        semp = emps.get(sid) if (sid := a.subject_employee_id) is not None else None
        sok = sid is None or _can(p, vis, semp, gp)
        auid, _, ured = _vis_u(p, vis, a.approver_user_id, u_map, gp)
        red = red or (not sok) or ured
        if a.approval_role == SC and sid is None and a.decision == "rejected":
            rad = cp.RedactedApprovalDecision(decision="not_reached", is_redacted=True)
        else:
            rk: dict[str, Any] = {"subject_employee_id": sid or UUID(int=0)}
            rk |= {"approval_role": a.approval_role.value, "decision": a.decision.value}
            rk |= {"reason": a.reason, "org_id": p.org_id, "mode": vis}
            rad = VP.redact_rejection_for_viewer(p, **rk)
        r_rej = r_rej or rad.is_redacted
        v_rej = v_rej or (not rad.is_redacted and rad.decision == "rejected")
        ak: dict[str, Any] = {"approval_role": a.approval_role, "reason": rad.reason}
        ak |= {"decision": rad.decision, "is_redacted": rad.is_redacted}
        if sid is not None and not sok and auid is None:
            if (ak_k := (a.approval_role, rad.decision, rad.is_redacted)) in seen_ra:
                continue
            seen_ra.add(ak_k)
        else:
            ak |= {"id": a.id, "via": a.via, "approver_user_id": auid}
            ak["subject_employee_id"] = sid if sok else None
            ak["subject_employee_name"] = semp.display_name if sok and semp else None
        out.append(PatchApprovalOut(**ak))
    keep = not (r_rej and not v_rej and patch.fail_reason not in (None, "expired"))
    fr = patch.fail_reason if keep else "not_reached"
    upd: dict[str, Any] = {"goal_title": g_title, "fail_reason": fr, "ops": ops_out}
    upd |= {"proposed_by_user_id": p_uid, "proposed_by_name": p_name}
    upd |= {"approvals": tuple(out), "my_pending_roles": my_pending_roles}
    upd |= {"visibility_mode": vis, "has_redacted_cross_department": red}
    return PatchOut.model_validate(patch).model_copy(update=upd)


def _query_patches(
    p: Principal,
    db: Session,
    *,
    gid: UUID | None = None,
    pid: UUID | None = None,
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
    for fld, val in ((CP.id, pid), (CP.goal_id, gid), (CP.status, est)):
        if val is not None:
            q = q.where(fld == val)
    if not (rows := db.exec(q.order_by(col(CP.created_at).desc(), col(CP.id))).all()):
        return []
    pids, gids = [r.id for r in rows], sorted({r.goal_id for r in rows})
    gq = select(CG).where(CG.org_id == oid, col(CG.id).in_(gids))
    goals = {g.id: g for g in db.exec(gq).all()}
    amap: dict[UUID, list[cm.CollabPatchApproval]] = defaultdict(list)
    aq = select(CPA).where(CPA.org_id == oid, col(CPA.patch_id).in_(pids))
    for a in db.exec(aq.order_by(col(CPA.created_at), col(CPA.id))).all():
        amap[a.patch_id].append(a)
    emps, u_map = _people(db, oid)
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    has_pending = any(r.status == PS.PENDING for r in rows)
    am = commit_gate._load_modes(db, oid)[1] if (not bad_p and has_pending) else None
    pc, out = dict[UUID, Principal](), list[PatchOut]()
    for r in rows:
        if (goal := goals.get(r.goal_id)) is not None:
            pa = amap.get(r.id, ())
            roles = (
                _pending_roles_for(p, db, r, goal, pa, am, pc, u_map, eff_now)
                if am is not None
                else ()
            )
            if pending_for_me and not roles:
                continue
            out.append(
                _serialize_patch(r, goal.title, pa, p, vis, emps, u_map, gp, roles)
            )
    return out


def list_patches(
    principal: Principal,
    session: Session,
    *,
    goal_id: UUID | None = None,
    status: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> list[PatchOut]:
    """List collaboration patches with rejection redaction and pending_for_me filter."""
    kw: dict[str, Any] = {"gid": goal_id, "st": status, "now": now, "org_id": org_id}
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
    kw: dict[str, Any] = {"allow_elastic": body.allow_elastic, "now": now}
    kw["is_authorized_global_planner"] = gp
    try:
        pv = commit_gate.preview_patch(principal, session, body.goal_id, dec, **kw)
    except commit_gate.PatchValidationFailed as exc:
        det = {"message": "沙盒变更无法应用，请核对后重试", "codes": list(exc.codes)}
        raise HTTPException(status_code=422, detail=det) from exc
    pf, di, dep_red = pv.feasibility, None, False
    if not pf.withheld:
        kw |= {"goal_ids": (body.goal_id,), "sandbox_ops": dec, "org_id": org_id}
        dep = outputs.get_dependency_output(principal, session, **kw)
        di, dep_red = dep.diff_impact, dep.has_redacted_cross_department
    priv = vis == cp.VisibilityMode.OPEN or principal.is_org_admin or gp
    data = pv.model_dump() | {"diff_impact": di}
    data["hard_findings"] = _agg_findings(pv.hard_findings, priv)
    data["soft_risks"] = _agg_findings(pv.soft_risks, priv)
    data["has_redacted_cross_department"] = pf.has_redacted_cross_department or dep_red
    return PatchPreviewOut(**data)
