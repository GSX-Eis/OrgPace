"""CommitGate preview, hold expiry, proposal lifecycle, and atomic patch commit."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pydantic
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capacity import models as capm
from app.domains.collab import graph_store, patch_apply
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.collab.patch_codec import PatchInvalid as PatchInvalid
from app.domains.collab.patch_codec import (
    decode_patch,
    encode_patch,
    extract_allow_elastic,
    non_committable_op_codes,
    parse_collab_uuid,
    validate_patch_scope,
)
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.models import User

HOLD_DURATION = timedelta(hours=72)
_PRIV_KEYS = frozenset(
    "mentor_person_id total_load cap excess_percent forecast_other_percent "
    "elastic_used_percent regular_cap elastic_cap allocation_percent commitment_id".split()
)


class CollabNotFound(HTTPException):
    """Raised when a collaboration goal or patch is missing in the caller org."""

    def __init__(self, detail: str = "未找到协作目标或补丁") -> None:
        super().__init__(status_code=404, detail=detail)


class PatchConflict(HTTPException):
    """Raised when a collaboration patch conflicts with current state or is expired."""

    def __init__(self, detail: JsonValue = "协作补丁状态冲突或已过期") -> None:
        super().__init__(status_code=409, detail=detail)


class PatchValidationFailed(PatchConflict):
    """Raised on pre-write GraphPatch validation failure (caller rolls back)."""

    def __init__(
        self,
        detail: str = "Collaboration patch validation failed",
        *,
        codes: tuple[str, ...] = (),
    ) -> None:
        super().__init__(detail={"message": detail, "codes": list(codes)})
        self.codes = codes


class PatchFailed(PatchConflict):
    """Raised after PatchStatus.FAILED and audit are persisted (caller commits)."""

    def __init__(
        self,
        detail: str = "Collaboration patch failed",
        *,
        codes: tuple[str, ...] = (),
        fail_reason: str = "",
    ) -> None:
        super().__init__(detail={"message": detail, "codes": list(codes)})
        self.codes = codes
        self.fail_reason = fail_reason


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class NewGoalDraftInput(BaseModel):
    """Validated draft payload for creating a new CollabGoal atomically with a patch."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    target_start: date
    target_end: date
    priority: int = Field(default=0, strict=True, ge=-1000, le=1000)
    context_department_id: UUID | None = None

    @pydantic.field_validator("title")
    @classmethod
    def _strip_title(cls, v: str) -> str:
        if not (s := v.strip()):
            raise ValueError("协作目标标题不能为空")
        return s

    @pydantic.model_validator(mode="after")
    def _validate_dates(self) -> NewGoalDraftInput:
        if self.target_end < self.target_start:
            raise ValueError("结束日期不能早于开始日期")
        return self


class PreviewFinding(_Frozen):
    code: str
    severity: str
    message: str
    person_id: UUID | None = None
    work_id: str | None = None
    goal_id: str | None = None
    week_start: date | None = None
    details: dict[str, JsonValue] = Field(default_factory=dict)


class PreviewApproval(_Frozen):
    approval_role: cm.ApprovalRole
    subject_employee_id: UUID | None = None
    eligible_user_ids: tuple[UUID, ...] = ()


class PatchPreview(_Frozen):
    goal_id: UUID
    verdict: str
    is_feasible: bool
    hard_findings: tuple[PreviewFinding, ...] = ()
    soft_risks: tuple[PreviewFinding, ...] = ()
    feasibility: cp.FeasibilityProjection
    expected_approvals: tuple[PreviewApproval, ...] = ()
    can_direct_commit: bool
    graph_fingerprint: str
    committable: bool = True
    non_committable_codes: tuple[str, ...] = ()


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _opt_uuid(raw: str | None) -> UUID | None:
    try:
        return UUID(raw) if raw else None
    except ValueError:
        return None


def _load_modes(db: Session, oid: UUID) -> tuple[cp.VisibilityMode, cp.ApprovalMode]:
    CS = capm.CapacitySetting
    row = db.exec(select(CS).where(CS.org_id == oid)).one_or_none()
    if row is None:
        return cp.VisibilityMode.DEPARTMENT_SCOPED, cp.ApprovalMode.MANAGER_ROUTED
    return cp.VisibilityMode(row.visibility_mode), cp.ApprovalMode(row.approval_mode)


def _validate_patch_object_ownership(
    db: Session, oid: UUID, gid: UUID | None, patch: sc.GraphPatch
) -> None:
    """Block patching or referencing persisted objects belonging to other goals."""
    wids, cids, rids = set[UUID](), set[UUID](), set[UUID]()

    def _add(raw: str | None, out: set[UUID]) -> None:
        if raw and (u := parse_collab_uuid(raw)) is not None:
            out.add(u)

    def _rel(r: sc.RelationEdge) -> None:
        _add(r.relation_id, rids)
        refs = (
            (r.source_id, r.target_id)
            if r.relation_type == "work_dependency"
            else (r.work_id,)
        )
        for ref in refs:
            _add(ref, wids)

    def _comm(c: sc.CommitmentEdge) -> None:
        _add(c.commitment_id, cids)
        _add(c.work_id, wids)

    for op in patch.ops:
        ws = (
            (op.work,)
            if isinstance(op, sc.AddWork)
            else op.new_works
            if isinstance(op, sc.SplitWork)
            else (op.merged_work,)
            if isinstance(op, sc.MergeWorks)
            else ()
        )
        for w in ws:
            _add(w.work_id, wids)
            _add(w.parent_work_id, wids)
        for r in (
            (op.relation,)
            if isinstance(op, sc.AddRelation)
            else getattr(op, "new_relations", ())
        ):
            _rel(r)
        for c in (
            (op.commitment,)
            if isinstance(op, sc.UpsertCommitment)
            else getattr(op, "new_commitments", ())
        ):
            _comm(c)
        if isinstance(op, (sc.RemoveWork, sc.ShiftWorkWindow, sc.InjectRTFeedback)):
            _add(op.work_id, wids)
        elif isinstance(op, sc.SplitWork):
            _add(op.source_work_id, wids)
        elif isinstance(op, sc.MergeWorks):
            wids.update(u for s in op.source_work_ids if (u := parse_collab_uuid(s)))
        elif isinstance(op, sc.RemoveRelation):
            _add(op.relation_id, rids)
        elif isinstance(op, sc.RemoveCommitment):
            _add(op.commitment_id, cids)

    tbls = (
        (cm.CollabWork, wids, "work"),
        (cm.CollabCommitment, cids, "commitment"),
        (cm.CollabRelation, rids, "relation"),
    )
    for cls, ids, lbl in tbls:
        if not ids:
            continue
        m = cast(Any, cls)
        q = select(m.goal_id).where(m.org_id == oid, col(m.id).in_(sorted(ids)))
        if any(rgid != gid for rgid in db.exec(q).all()):
            raise PatchInvalid(f"Cannot reference or modify {lbl} from another goal")


def _can_view_emp(
    p: Principal, mode: cp.VisibilityMode, emp: om.Employee | None, gp: bool
) -> bool:
    if emp is None:
        return False
    return cp.VisibilityPolicy.can_view_person_detail(
        p,
        mode=mode,
        employee_org_id=emp.org_id,
        employee_id=emp.id,
        employee_department_id=emp.department_id,
        is_authorized_global_planner=gp,
    )


def _can_view_user(
    p: Principal,
    mode: cp.VisibilityMode,
    uid: UUID,
    u_emps: Mapping[UUID, om.Employee | None],
    gp: bool,
) -> bool:
    if p.user_id == uid:
        return True
    if uid not in u_emps:
        return False
    if mode == cp.VisibilityMode.OPEN or p.is_org_admin or gp:
        return True
    return _can_view_emp(p, mode, u_emps[uid], gp)


def _redact(
    findings: Sequence[sc.ValidationFinding],
    p: Principal,
    mode: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
) -> tuple[PreviewFinding, ...]:
    out: list[PreviewFinding] = []
    seen_hidden: set[tuple[str, str, str | None, str | None, date | None]] = set()
    for f in findings:
        pid, d = _opt_uuid(f.person_id), {k: cast(JsonValue, v) for k, v in f.details}
        vis = pid is None or _can_view_emp(p, mode, emps.get(pid), gp)
        if not vis:
            dedup_key = (f.code, f.severity, f.work_id, f.goal_id, f.week_start)
            if dedup_key in seen_hidden:
                continue
            seen_hidden.add(dedup_key)
        if vis and isinstance(mraw := d.get("mentor_person_id"), str):
            mid = _opt_uuid(mraw)
            if mid is None or not _can_view_emp(p, mode, emps.get(mid), gp):
                d.pop("mentor_person_id", None)
        det = d if vis else {k: v for k, v in d.items() if k not in _PRIV_KEYS}
        out.append(
            PreviewFinding(
                code=f.code,
                severity=f.severity,
                message=f.message if vis else f.code,
                person_id=pid if vis else None,
                work_id=f.work_id,
                goal_id=f.goal_id,
                week_start=f.week_start,
                details=det,
            )
        )
    return tuple(out)


def _satisfies_cap(
    g: sc.WorldGraph, p: sc.PersonNode, req: sc.CapabilityRequirement
) -> bool:
    rk = g.capability_rank(req.minimum_level)
    for c in p.capabilities:
        if c.key == req.key and c.status != "unverified":
            ok_rank = rk >= 0 and g.capability_rank(c.level) >= rk
            if ok_rank or (rk < 0 and c.level == req.minimum_level):
                return True
    return False


def _matched_caps(
    after: sc.WorldGraph, pnode: sc.PersonNode | None, eid: str
) -> tuple[str, ...]:
    if pnode is None:
        return ()
    wmap = {w.work_id: w for w in after.works}
    wids = {
        c.work_id
        for c in after.all_commitments(eid)
        if c.end_date >= c.start_date and c.allocation_percent > 0 and c.work_id in wmap
    }
    keys = {
        req.key
        for wid in wids
        for req in wmap[wid].required_capabilities
        if _satisfies_cap(after, pnode, req)
    }
    return tuple(sorted(keys))


def _load_ctx(
    db: Session, oid: UUID, eids: list[UUID], uids: set[UUID]
) -> tuple[
    dict[UUID, om.Employee], dict[UUID, set[str]], dict[UUID, om.Employee | None]
]:
    E, EV, OM = om.Employee, em.Evidence, om.OrgMembership
    q_e = select(E).where(E.org_id == oid, col(E.id).in_(eids))
    emps = {e.id: e for e in db.exec(q_e).all()} if eids else {}
    srcs: dict[UUID, set[str]] = {eid: set() for eid in eids}
    if eids:
        q_ev = (
            select(EV.subject_employee_id, EV.source)
            .where(
                EV.org_id == oid,
                col(EV.subject_employee_id).in_(eids),
                EV.status == em.EvidenceStatus.ACTIVE,
                EV.source != em.ASSIGNMENT_FEEDBACK_SOURCE,
            )
            .distinct()
        )
        for eid, src in db.exec(q_ev).all():
            srcs[eid].add(src)
    u_emps: dict[UUID, om.Employee | None] = {}
    if uids:
        j = (col(E.id) == OM.employee_id) & (col(E.org_id) == OM.org_id)
        q_u = (
            select(OM.user_id, E)
            .outerjoin(E, j)
            .where(OM.org_id == oid, col(OM.user_id).in_(sorted(uids)))
        )
        u_emps = dict(db.exec(q_u).all())
    return emps, srcs, u_emps


def _weekly_loads(
    pnode: sc.PersonNode | None, after: sc.WorldGraph, eid: str
) -> tuple[tuple[date, int], ...]:
    if pnode is None:
        return ()
    cmts, loads = after.all_commitments(eid), []
    for wa in pnode.weekly_availability:
        if (other := wa.effective_other()[0]) is None:
            continue
        we = wa.week_start + timedelta(days=6)
        w_cmt = sum(
            c.allocation_percent
            for c in cmts
            if c.start_date <= we and c.end_date >= wa.week_start
        )
        loads.append((wa.week_start, other + wa.external_committed_percent + w_cmt))
    return tuple(loads)


def _relevant_person_ids(
    *graphs: sc.WorldGraph, touched_eids: Collection[UUID] = ()
) -> set[str]:
    pids: set[str] = {str(eid) for eid in touched_eids}
    for g in graphs:
        pids.update(c.person_id for c in g.commitments)
        for r in g.relations:
            if r.relation_type == "person_collaboration":
                pids.add(r.source_id)
                pids.add(r.target_id)
    return pids


def _scope_validation_graph(
    graph: sc.WorldGraph, relevant_person_ids: set[str]
) -> sc.WorldGraph:
    """Scope WorldGraph.people to relevant_person_ids while keeping full commitments."""
    return replace(
        graph,
        people=tuple(p for p in graph.people if p.person_id in relevant_person_ids),
    )


def _load_pending_snapshot(
    db: Session,
    oid: UUID,
    gid: UUID,
    eff: datetime,
    *,
    exclude_patch_id: UUID | None = None,
) -> tuple[list[cm.CollabPatch], dict[UUID, UUID], dict[UUID, UUID]]:
    CP, CW, CC = cm.CollabPatch, cm.CollabWork, cm.CollabCommitment
    hc = col(CP.hold_expires_at)
    pq = select(CP).where(CP.org_id == oid, CP.status == cm.PatchStatus.PENDING)
    pq = pq.where(hc.is_not(None), hc > eff)
    if exclude_patch_id is not None:
        pq = pq.where(CP.id != exclude_patch_id)
    pq = pq.order_by(col(CP.created_at), col(CP.id))
    pending = [
        r
        for r in db.exec(pq).all()
        if r.hold_expires_at and _utc(r.hold_expires_at) > eff
    ]
    if not pending:
        return [], {}, {}
    wq = select(CW.id, CW.goal_id).where(CW.org_id == oid, CW.goal_id != gid)
    wg_other = dict(db.exec(wq).all())
    cg = dict(db.exec(select(CC.id, CC.goal_id).where(CC.org_id == oid)).all())
    return pending, wg_other, cg


def _overlay_pending_holds(
    gid: UUID,
    graph: sc.WorldGraph,
    pending: Sequence[cm.CollabPatch],
    wg_other: Mapping[UUID, UUID],
    cg: Mapping[UUID, UUID],
) -> sc.WorldGraph:
    """Overlay active pending holds onto a formal or post-patch WorldGraph."""
    if not pending:
        return graph
    CE, pu, ph = sc.CommitmentEdge, graph_store._puuid, graph_store._patch_holds
    all_c = graph.all_commitments()
    fby: dict[tuple[UUID, str], sc.CommitmentEdge] = {}
    formal_by_goal: dict[UUID, list[sc.CommitmentEdge]] = {gid: []}
    for c in graph.commitments:
        scid = (
            c.commitment_id
            if pu(c.commitment_id) is not None
            else str(
                uuid5(NAMESPACE_URL, f"orgpace-preview-sim:{gid}:c:{c.commitment_id}")
            )
        )
        swid = (
            c.work_id
            if pu(c.work_id) is not None
            else str(uuid5(NAMESPACE_URL, f"orgpace-preview-sim:{gid}:w:{c.work_id}"))
        )
        sc_edge = (
            c
            if scid == c.commitment_id and swid == c.work_id
            else replace(c, commitment_id=scid, work_id=swid)
        )
        formal_by_goal[gid].append(sc_edge)
        fby[(gid, sc_edge.commitment_id)] = sc_edge
    for c in all_c:
        if (
            (cu := pu(c.commitment_id)) is not None
            and (c_gid := cg.get(cu)) is not None
            and c_gid != gid
        ):
            formal_by_goal.setdefault(c_gid, []).append(c)
            fby[(c_gid, c.commitment_id)] = c
    fws = {k: set(sc.iter_weeks(c.start_date, c.end_date)) for k, c in fby.items()}
    seen_c, vpids = (
        {c.commitment_id for c in all_c} | {k[1] for k in fby},
        {p.person_id for p in graph.people},
    )
    wg = dict(wg_other)
    wg.update({wu: gid for wk in graph.works if (wu := pu(wk.work_id))})
    add_p: dict[str, list[sc.CommitmentEdge]] = {}
    add_g: list[sc.CommitmentEdge] = []

    def _rec(edge: sc.CommitmentEdge, pg: UUID | None) -> None:
        if edge.commitment_id not in seen_c:
            seen_c.add(edge.commitment_id)
            add_p.setdefault(edge.person_id, []).append(edge)
            if pg == gid:
                add_g.append(edge)

    for row in pending:
        pg, pid = row.goal_id, row.id
        edges, nw = ph(
            row.ops,
            str(pg) if pg is not None else None,
            formal_by_goal.get(pg, ()) if pg is not None else (),
        )
        for e in edges:
            wu, cu = pu(e.work_id), pu(e.commitment_id)
            wmap = wg if pg == gid else wg_other
            ewg, ecg = wmap.get(wu) if wu else None, cg.get(cu) if cu else None
            ok_w = (
                (pg is not None and ewg == pg) if ewg is not None else e.work_id in nw
            )
            bad = e.allocation_percent <= 0 or e.end_date < e.start_date
            if e.person_id not in vpids or not ok_w or (ecg and ecg != pg) or bad:
                continue
            ecid = e.commitment_id
            if pg is None or (cf := fby.get((pg, ecid))) is None:
                hid0 = f"{ecid}::hold::{pid}"
                _rec(replace(e, commitment_id=hid0), pg)
                continue
            fw = fws[(pg, ecid)]
            for ws in sc.iter_weeks(e.start_date, e.end_date):
                fp = (
                    cf.allocation_percent
                    if e.person_id == cf.person_id and ws in fw
                    else 0
                )
                if (delta := e.allocation_percent - fp) > 0:
                    ea = (
                        f"{ecid}::hold::{pid}::{ws.isoformat()}",
                        e.person_id,
                        e.work_id,
                    )
                    _rec(CE(*ea, delta, ws, ws + timedelta(days=6), e.role_in_work), pg)
    if not add_p and not add_g:
        return graph
    np = tuple(
        replace(p, active_commitments=(*p.active_commitments, *add_p[p.person_id]))
        if p.person_id in add_p
        else p
        for p in graph.people
    )
    return replace(graph, people=np, commitments=(*graph.commitments, *add_g))


def _draft_goal_uuid(oid: UUID, ng: NewGoalDraftInput) -> UUID:
    raw = json.dumps(ng.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return uuid5(NAMESPACE_URL, f"orgpace-new-goal:{oid}:{raw}")


def _rebind_patch_goal(patch: sc.GraphPatch, gid: UUID) -> sc.GraphPatch:
    """Return a copy of patch with all WorkNode goal_id fields bound to gid."""
    validate_patch_scope(None, patch)
    gs, r = str(gid), replace
    ops = tuple(
        r(o, work=r(o.work, goal_id=gs))
        if isinstance(o, sc.AddWork)
        else r(o, new_works=tuple(r(w, goal_id=gs) for w in o.new_works))
        if isinstance(o, sc.SplitWork)
        else r(o, merged_work=r(o.merged_work, goal_id=gs))
        if isinstance(o, sc.MergeWorks)
        else o
        for o in patch.ops
    )
    return sc.GraphPatch(ops=ops, note=patch.note)


def _has_dept(db: Session, oid: UUID, did: UUID) -> bool:
    dq = select(om.Department.id).where(
        om.Department.org_id == oid, om.Department.id == did
    )
    return db.exec(dq).one_or_none() is not None


def _resolve_target(
    db: Session,
    p: Principal,
    gid: UUID | None,
    ng: NewGoalDraftInput | None,
    patch: sc.GraphPatch,
    now: datetime,
    *,
    lock: bool,
) -> tuple[
    cm.CollabGoal | None, UUID, UUID, tuple[date, date], sc.GraphPatch, sc.WorldGraph
]:
    if (gid is None) == (ng is None):
        raise PatchInvalid("Exactly one of goal_id or new_goal must be provided")
    oid, CG = p.org_id, cm.CollabGoal
    if gid is not None:
        gq = select(CG).where(CG.org_id == oid, CG.id == gid)
        g = _lock_opt(db, CG, oid, gid) if lock else db.exec(gq).one_or_none()
        if g is None:
            raise CollabNotFound()
        validate_patch_scope(g.id, patch)
        fg = _load_graph(db, oid, g.id, now, holds=False)
        return g, g.id, g.owner_user_id, (g.target_start, g.target_end), patch, fg
    assert ng is not None
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden("系统账号不可创建协作目标")
    if (did := ng.context_department_id) is not None and not _has_dept(db, oid, did):
        raise HTTPException(status_code=404, detail="未找到该部门")
    eg, win = _draft_goal_uuid(oid, ng), (ng.target_start, ng.target_end)
    fg = _load_graph(db, oid, eg, now, holds=False, ng=ng)
    return None, eg, p.user_id, win, _rebind_patch_goal(patch, eg), fg


def preview_patch(
    principal: Principal,
    session: Session,
    goal_id: UUID | None,
    patch: sc.GraphPatch,
    *,
    new_goal: NewGoalDraftInput | None = None,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    exclude_patch_id: UUID | None = None,
    now: datetime | None = None,
) -> PatchPreview:
    """Pure read-only simulation of a GraphPatch with VisibilityPolicy redaction."""
    return preview_patch_with_impact(
        principal,
        session,
        goal_id,
        patch,
        new_goal=new_goal,
        allow_elastic=allow_elastic,
        is_authorized_global_planner=is_authorized_global_planner,
        exclude_patch_id=exclude_patch_id,
        now=now,
        include_diff=False,
    )[0]


def preview_patch_with_impact(
    principal: Principal,
    session: Session,
    goal_id: UUID | None,
    patch: sc.GraphPatch,
    *,
    new_goal: NewGoalDraftInput | None = None,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    exclude_patch_id: UUID | None = None,
    now: datetime | None = None,
    include_diff: bool = True,
) -> tuple[PatchPreview, sc.ImpactDiff | None]:
    """Simulate a GraphPatch and optionally compute diff_impact from the same graphs."""
    VP = cp.VisibilityPolicy
    eff_now = _utc(now) if now is not None else utc_now()
    vis_mode, _ = _load_modes(session, principal.org_id)
    _, eff_gid, owner_uid, goal_win, bound_patch, formal = _resolve_target(
        session, principal, goal_id, new_goal, patch, eff_now, lock=False
    )
    encode_patch(bound_patch)
    pending, wg_other, cg = _load_pending_snapshot(
        session, principal.org_id, eff_gid, eff_now, exclude_patch_id=exclude_patch_id
    )
    baseline_with_holds = _overlay_pending_holds(eff_gid, formal, pending, wg_other, cg)
    _validate_patch_object_ownership(session, principal.org_id, goal_id, bound_patch)
    try:
        after_formal = sc.apply_patch(formal, bound_patch)
        plan = _resolve_plan(
            session,
            principal.org_id,
            (owner_uid, goal_win),
            principal,
            formal,
            bound_patch,
        )
    except (sc.PatchError, ValueError) as exc:
        raise PatchValidationFailed(
            "Patch could not be applied to current graph", codes=("patch_apply_failed",)
        ) from exc
    after = _overlay_pending_holds(eff_gid, after_formal, pending, wg_other, cg)
    rel_pids = _relevant_person_ids(
        formal, after, touched_eids=plan.touched_employee_ids
    )
    report = sc.validate(
        _scope_validation_graph(after, rel_pids), allow_elastic=allow_elastic
    )
    non_comm = non_committable_op_codes(bound_patch)
    committable = not non_comm
    subj_set = set(plan.touched_employee_ids) | {
        r.subject_employee_id
        for r in plan.required_approvals
        if r.subject_employee_id is not None
    }
    for f in (*report.hard_findings, *report.soft_risks):
        if pid := _opt_uuid(f.person_id):
            subj_set.add(pid)
        for k, v in f.details:
            if k == "mentor_person_id" and isinstance(v, str) and (mid := _opt_uuid(v)):
                subj_set.add(mid)
    subj_eids = sorted(subj_set)
    uids = {uid for r in plan.required_approvals for uid in r.eligible_user_ids}
    emps, srcs, u_emps = _load_ctx(session, principal.org_id, subj_eids, uids)

    cands = [
        cp.CandidatePersonInput(
            employee_id=eid,
            employee_org_id=principal.org_id,
            employee_department_id=emp.department_id,
            display_name=emp.display_name,
            matched_capabilities=_matched_caps(
                after, (pnode := after.person(str(eid))), str(eid)
            ),
            weekly_loads=_weekly_loads(pnode, after, str(eid)),
            independent_sources=tuple(sorted(srcs[eid])),
        )
        for eid in subj_eids
        if (emp := emps.get(eid)) is not None
    ]
    phases = tuple(
        cp.SchedulePhase(
            start_date=w.window_start, end_date=w.window_end, label=w.title
        )
        for w in after.works
    )
    gp = is_authorized_global_planner
    feas = VP.project_feasibility_for_viewer(
        principal,
        org_id=principal.org_id,
        mode=vis_mode,
        conclusion=report.verdict,
        schedule_phases=phases,
        candidates=cands,
        is_authorized_global_planner=gp,
    )
    hard = (
        ()
        if feas.withheld
        else _redact(report.hard_findings, principal, vis_mode, emps, gp)
    )
    soft = (
        ()
        if feas.withheld
        else _redact(report.soft_risks, principal, vis_mode, emps, gp)
    )
    exp = (
        ()
        if feas.withheld
        else tuple(
            PreviewApproval(
                approval_role=cm.ApprovalRole(r.approval_role.value),
                subject_employee_id=r.subject_employee_id,
                eligible_user_ids=tuple(
                    sorted(
                        u
                        for u in r.eligible_user_ids
                        if _can_view_user(principal, vis_mode, u, u_emps, gp)
                    )
                ),
            )
            for r in plan.required_approvals
            if r.subject_employee_id is None
            or _can_view_emp(principal, vis_mode, emps.get(r.subject_employee_id), gp)
        )
    )
    pv = PatchPreview(
        goal_id=eff_gid,
        verdict=feas.conclusion or "withheld",
        is_feasible=report.is_feasible and not feas.withheld,
        hard_findings=hard,
        soft_risks=soft,
        feasibility=feas,
        expected_approvals=exp,
        can_direct_commit=committable and plan.can_direct_commit,
        graph_fingerprint=graph_store.compute_graph_fingerprint(baseline_with_holds),
        committable=committable,
        non_committable_codes=non_comm,
    )
    raw_diff: sc.ImpactDiff | None = None
    if include_diff and not feas.withheld:
        scope = sc.ProjectionScope(
            goal_ids=frozenset({str(eff_gid)}), allow_elastic=allow_elastic
        )
        raw_diff = sc.diff_impact(baseline_with_holds, after, scope)
    return pv, raw_diff


def expire_patches(
    session: Session, *, org_id: UUID | None = None, now: datetime | None = None
) -> int:
    """Expire all pending holds with hold_expires_at <= now and release their capacity."""
    eff_now, CP = _utc(now) if now is not None else utc_now(), cm.CollabPatch
    q = select(CP).where(
        CP.status == cm.PatchStatus.PENDING,
        col(CP.hold_expires_at).is_not(None),
        col(CP.hold_expires_at) <= eff_now,
    )
    if org_id is not None:
        q = q.where(CP.org_id == org_id)
    rows = session.exec(
        q.order_by(col(CP.id))
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    for row in rows:
        row.status, row.fail_reason = cm.PatchStatus.FAILED, "expired"
        session.add(row)
        record_audit(
            session,
            org_id=row.org_id,
            actor_type=ActorKind.SYSTEM_WORKER,
            actor_id=None,
            action="collab.patch_failed",
            target_type="collab_patch",
            target_id=str(row.id),
            details={
                "goal_id": str(row.goal_id) if row.goal_id is not None else None,
                "fail_reason": "expired",
            },
            flush=False,
        )
    if rows:
        session.flush()
    return len(rows)


def _lock_emps(db: Session, oid: UUID, eids: set[UUID]) -> dict[UUID, om.Employee]:
    out: dict[UUID, om.Employee] = {}
    for eid in sorted(eids):
        if (r := _lock_opt(db, om.Employee, oid, eid)) is not None:
            out[eid] = r
    return out


def _audit(
    p: Principal, db: Session, act: str, pid: UUID, d: dict[str, JsonValue]
) -> None:
    record_audit(
        db,
        org_id=p.org_id,
        actor_type=p.actor_type,
        actor_id=str(p.user_id) if p.user_id is not None else None,
        action=act,
        target_type="collab_patch",
        target_id=str(pid),
        details=d,
    )


def _fail_patch(
    p: Principal,
    db: Session,
    gid: UUID | None,
    pr: cm.CollabPatch,
    reason: str,
    via: str,
) -> None:
    pr.status, pr.fail_reason = cm.PatchStatus.FAILED, reason
    db.add(pr)
    gid_s = str(gid) if gid is not None else None
    det: dict[str, JsonValue] = {"goal_id": gid_s, "fail_reason": reason, "via": via}
    _audit(p, db, "collab.patch_failed", pr.id, det)
    db.flush()


def _user_p(db: Session, oid: UUID, uid: UUID) -> Principal:
    user = db.exec(select(User).where(User.id == uid, User.is_active)).one_or_none()
    if user is None:
        raise PatchConflict("Actor user account is inactive")
    try:
        return get_org_principal(oid, user, db)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise PatchConflict("Actor user is not a member of this org") from exc


def _resolve_plan(
    db: Session,
    oid: UUID,
    goal: cm.CollabGoal | tuple[UUID, tuple[date, date]],
    prop: Principal,
    g: sc.WorldGraph,
    patch: sc.GraphPatch,
) -> cp.ApprovalPlan:
    own, win = (
        (goal.owner_user_id, (goal.target_start, goal.target_end))
        if isinstance(goal, cm.CollabGoal)
        else goal
    )
    return cp.ApprovalPolicy.resolve_required_approvals(
        db,
        org_id=oid,
        mode=_load_modes(db, oid)[1],
        proposer=prop,
        goal_owner_user_id=own,
        goal_window=win,
        graph=g,
        patch=patch,
    )


def _load_graph(
    db: Session,
    oid: UUID,
    gid: UUID,
    now: datetime,
    *,
    holds: bool,
    excl: UUID | None = None,
    ng: NewGoalDraftInput | None = None,
    dw: Collection[UUID] = (),
    dc: Collection[UUID] = (),
) -> sc.WorldGraph:
    gw = ((ng.target_start, ng.target_end),) if ng is not None else ()
    base = graph_store.load_world_graph(
        db,
        oid,
        goal_ids=() if ng is not None else (gid,),
        include_pending_holds=holds,
        exclude_patch_id=excl,
        now=now,
        extra_goal_windows=gw,
        exclude_draft_work_ids=dw,
        exclude_draft_commitment_ids=dc,
    )
    if ng is None:
        return base
    gn = sc.GoalNode(str(gid), ng.title, ng.target_start, ng.target_end, ng.priority)
    return replace(base, goals=(gn,))


def _lock_opt[T](db: Session, model: type[T], oid: UUID, rid: UUID) -> T | None:
    m = cast(Any, model)
    q = select(m).where(m.org_id == oid, m.id == rid).with_for_update()
    return cast(
        T | None, db.exec(q.execution_options(populate_existing=True)).one_or_none()
    )


def _require_web_user(p: Principal, via: str, msg: str) -> UUID:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden(msg)
    if via != "web":
        raise cp.CollabForbidden("Collaboration mutations are only allowed via web")
    return p.user_id


def _approval_state(
    db: Session,
    oid: UUID,
    goal: cm.CollabGoal | None,
    pr: cm.CollabPatch,
    patch: sc.GraphPatch,
    now: datetime,
) -> tuple[
    Principal,
    cp.ApprovalPlan,
    list[cm.CollabPatchApproval],
    set[tuple[str, UUID | None]],
    dict[UUID, Principal],
]:
    proposer, CA = _user_p(db, oid, pr.proposed_by_user_id), cm.CollabPatchApproval
    if goal is not None:
        formal = _load_graph(db, oid, goal.id, now, holds=False)
        plan = _resolve_plan(db, oid, goal, proposer, formal, patch)
    else:
        ng = NewGoalDraftInput.model_validate(pr.new_goal_payload)
        dg = _draft_goal_uuid(oid, ng)
        formal = _load_graph(db, oid, dg, now, holds=False, ng=ng)
        ref = (pr.proposed_by_user_id, (ng.target_start, ng.target_end))
        plan = _resolve_plan(
            db, oid, ref, proposer, formal, _rebind_patch_goal(patch, dg)
        )
    existing = list(
        db.exec(select(CA).where(CA.org_id == oid, CA.patch_id == pr.id)).all()
    )
    req_map = {_rk(r): r for r in plan.required_approvals}
    done: set[tuple[str, UUID | None]] = set()
    approvers: dict[UUID, Principal] = {}
    for row in existing:
        if row.decision != cm.ApprovalDecision.APPROVED:
            continue
        key = (row.approval_role.value, row.subject_employee_id)
        if (req := req_map.get(key)) is None:
            continue
        try:
            ap = approvers.get(row.approver_user_id) or _user_p(
                db, oid, row.approver_user_id
            )
            cp.ApprovalPolicy.verify_approver(
                db, ap, req, org_id=oid, proposed_by_user_id=pr.proposed_by_user_id
            )
        except PatchConflict, cp.CollabForbidden:
            continue
        done.add(key)
        approvers[row.approver_user_id] = ap
    return proposer, plan, existing, done, approvers


def _lock_pending_patch(
    p: Principal, db: Session, pid: UUID
) -> tuple[
    cm.CollabGoal | None, cm.CollabPatch, sc.GraphPatch, dict[UUID, om.Employee]
]:
    CG, CP = cm.CollabGoal, cm.CollabPatch
    meta = db.exec(
        select(CP.id, CP.goal_id).where(CP.org_id == p.org_id, CP.id == pid)
    ).one_or_none()
    if meta is None:
        raise CollabNotFound()
    goal = _lock_opt(db, CG, p.org_id, meta[1]) if meta[1] is not None else None
    pr = _lock_opt(db, CP, p.org_id, pid)
    if (meta[1] is not None and goal is None) or pr is None:
        raise CollabNotFound()
    if goal is None and pr.goal_id is not None:
        if (goal := _lock_opt(db, CG, p.org_id, pr.goal_id)) is None:
            raise CollabNotFound()
    patch = decode_patch(pr.ops)
    if goal is not None:
        validate_patch_scope(goal.id, patch)
    else:
        NewGoalDraftInput.model_validate(pr.new_goal_payload)
        validate_patch_scope(None, patch)
    if pr.status != cm.PatchStatus.PENDING:
        raise PatchConflict("Collaboration patch has already been processed")
    emps = _lock_emps(
        db, p.org_id, patch_apply.collect_touched_employee_ids(db, p.org_id, patch)
    )
    return goal, pr, patch, emps


def _fail_if_expired(
    p: Principal,
    db: Session,
    goal: cm.CollabGoal | None,
    pr: cm.CollabPatch,
    via: str,
    now: datetime,
) -> None:
    if pr.hold_expires_at is not None and _utc(pr.hold_expires_at) <= now:
        _fail_patch(
            Principal.system_worker(p.org_id),
            db,
            goal.id if goal else None,
            pr,
            "expired",
            via,
        )
        raise PatchFailed(
            "Collaboration patch hold has expired",
            codes=("expired",),
            fail_reason="expired",
        )


_PATCH_ERRS: tuple[tuple[type[Exception], tuple[str, ...], str], ...] = (
    (PatchInvalid, ("patch_invalid",), "Patch payload or scope is invalid"),
    (sc.PatchError, ("patch_error",), "Patch could not be applied to current graph"),
    (ValueError, ("patch_error",), "Patch could not be applied to current graph"),
    (
        IntegrityError,
        ("integrity_error",),
        "Patch persistence conflicted with current state",
    ),
)


def _match_patch_err(exc: Exception) -> tuple[tuple[str, ...], str]:
    matched = next(((c, m) for t, c, m in _PATCH_ERRS if isinstance(exc, t)), None)
    if matched is None:
        raise exc
    return matched


def _try_apply(
    db: Session,
    oid: UUID,
    goal: cm.CollabGoal,
    pr: cm.CollabPatch,
    patch: sc.GraphPatch,
    live_b: sc.WorldGraph,
    allow_elastic: bool,
    now: datetime,
) -> tuple[bool, sc.WorldGraph | None, tuple[str, ...], str]:
    """Apply patch in active savepoint and validate via authoritative GraphStore."""
    try:
        _validate_patch_object_ownership(db, oid, goal.id, patch)
        patch_apply.apply_patch_to_db(db, oid, goal, pr, patch, now)
        bc = {c.commitment_id for c in live_b.commitments}
        nw_s, nc_s = list[str](), list[str]()
        for op in patch.ops:
            if isinstance(op, sc.AddWork):
                nw_s.append(op.work.work_id)
            elif isinstance(op, sc.UpsertCommitment):
                nc_s.append(op.commitment.commitment_id)
            elif isinstance(op, sc.SplitWork):
                nw_s.extend(w.work_id for w in op.new_works)
                nc_s.extend(c.commitment_id for c in op.new_commitments)
            elif isinstance(op, sc.MergeWorks):
                nw_s.append(op.merged_work.work_id)
                nc_s.extend(c.commitment_id for c in op.new_commitments)
        pu = graph_store._puuid
        dw = {u for s in nw_s if (u := pu(s)) is not None}
        dc = {u for s in nc_s if s not in bc and (u := pu(s)) is not None}
        live_a = _load_graph(
            db, oid, goal.id, now, holds=True, excl=pr.id, dw=dw, dc=dc
        )
        touched = cp.ApprovalPolicy.extract_touched_employee_ids(live_b, patch)
        scoped_a = _scope_validation_graph(
            live_a, _relevant_person_ids(live_b, live_a, touched_eids=touched)
        )
        report = sc.validate(scoped_a, allow_elastic=allow_elastic)
        if report.is_feasible:
            return True, live_a, (), ""
        codes = tuple(dict.fromkeys(f.code for f in report.hard_findings))
        return False, None, codes, f"Patch validation failed: {', '.join(codes)}"
    except Exception as exc:
        return False, None, *_match_patch_err(exc)


def _build_new_goal_row(oid: UUID, uid: UUID, ng: NewGoalDraftInput) -> cm.CollabGoal:
    return cm.CollabGoal(
        id=uuid4(),
        org_id=oid,
        title=ng.title,
        description=ng.description,
        target_start=ng.target_start,
        target_end=ng.target_end,
        priority=ng.priority,
        status=cm.GoalStatus.ACTIVE,
        owner_user_id=uid,
        origin="assistant",
        context_department_id=ng.context_department_id,
        revision=1,
    )


def _create_goal_for_patch(db: Session, oid: UUID, pr: cm.CollabPatch) -> cm.CollabGoal:
    ng = NewGoalDraftInput.model_validate(pr.new_goal_payload)
    if (did := ng.context_department_id) is not None and not _has_dept(db, oid, did):
        raise PatchInvalid("Target context department no longer exists")
    goal = _build_new_goal_row(oid, pr.proposed_by_user_id, ng)
    db.add(goal)
    db.flush()
    det: dict[str, JsonValue] = {
        "title": goal.title,
        "origin": goal.origin,
        "target_start": goal.target_start.isoformat(),
        "target_end": goal.target_end.isoformat(),
        "context_department_id": str(did) if did else None,
        "patch_id": str(pr.id),
    }
    record_audit(
        db,
        org_id=oid,
        actor_type=ActorKind.USER,
        actor_id=str(pr.proposed_by_user_id),
        action="collab.goal_created",
        target_type="collab_goal",
        target_id=str(goal.id),
        details=det,
        flush=False,
    )
    return goal


def _commit_locked(
    p: Principal,
    db: Session,
    goal: cm.CollabGoal | None,
    pr: cm.CollabPatch,
    patch: sc.GraphPatch,
    emps: dict[UUID, om.Employee],
    actors: Sequence[Principal],
    allow_elastic: bool,
    via: str,
    now: datetime,
) -> cm.CollabPatch:
    existing_goal = goal is not None
    ng = (
        None
        if goal is not None
        else NewGoalDraftInput.model_validate(pr.new_goal_payload)
    )
    lgid = (
        goal.id
        if goal is not None
        else _draft_goal_uuid(p.org_id, cast(NewGoalDraftInput, ng))
    )
    live_b = _load_graph(db, p.org_id, lgid, now, holds=True, excl=pr.id, ng=ng)
    committed, msg = False, ""
    codes: tuple[str, ...] = ()
    with db.begin_nested() as sp:
        try:
            g, pt = goal, patch
            if g is None:
                g = _create_goal_for_patch(db, p.org_id, pr)
                pr.goal_id = g.id
                pt = _rebind_patch_goal(patch, g.id)
                pr.ops = encode_patch(pt, allow_elastic=allow_elastic)
            ok, live_a, codes, msg = _try_apply(
                db, p.org_id, g, pr, pt, live_b, allow_elastic, now
            )
            if ok:
                assert live_a is not None
                cmf = patch_apply.confirm_manager_forecasts
                cmf(db, p.org_id, g, pr, live_b, live_a, pt, actors, emps, via)
                g.revision += 1
                PS = cm.PatchStatus
                pr.status, pr.fail_reason, pr.committed_at = PS.COMMITTED, None, now
                db.add_all([g, pr])
                det: dict[str, JsonValue] = {"goal_id": str(g.id), "via": via}
                _audit(
                    p,
                    db,
                    "collab.patch_committed",
                    pr.id,
                    {**det, "goal_revision": g.revision},
                )
                db.flush()
                committed = True
                return pr
        except Exception as exc:
            codes, msg = _match_patch_err(exc)
        finally:
            if not committed:
                if sp.is_active:
                    sp.rollback()
                if existing_goal and goal is not None:
                    db.expire(goal)
                db.expire(pr)
    reason = ",".join(codes) if codes else "validation_failed"
    _fail_patch(p, db, goal.id if goal is not None else None, pr, reason, via)
    raise PatchFailed(
        msg or "Collaboration patch validation failed", codes=codes, fail_reason=reason
    )


def _draft_card_patch_uuid(oid: UUID, cid: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"orgpace-draft-card-patch:{oid}:{cid}")


def propose_patch(
    principal: Principal,
    session: Session,
    goal_id: UUID | None,
    patch: sc.GraphPatch,
    *,
    new_goal: NewGoalDraftInput | None = None,
    allow_elastic: bool = False,
    kind: cm.PatchKind | str = cm.PatchKind.PROPOSE,
    via: str = "web",
    now: datetime | None = None,
    patch_id: UUID | None = None,
) -> cm.CollabPatch:
    """Propose a GraphPatch with deterministic locks, 72h hold, or direct commit."""
    uid = _require_web_user(principal, via, "System accounts cannot propose patches")
    if not patch.ops:
        raise PatchInvalid("Patch ops must not be empty")
    try:
        pk = cm.PatchKind(kind)
    except ValueError as exc:
        raise PatchInvalid("Invalid collaboration patch kind") from exc
    eff_now, oid = _utc(now) if now is not None else utc_now(), principal.org_id
    goal, eff_gid, owner_uid, goal_win, bound_patch, formal = _resolve_target(
        session, principal, goal_id, new_goal, patch, eff_now, lock=True
    )
    ops = encode_patch(bound_patch, allow_elastic=allow_elastic)
    eids = patch_apply.collect_touched_employee_ids(session, oid, bound_patch)
    emps = _lock_emps(session, oid, eids)
    expire_patches(session, org_id=oid, now=eff_now)
    before = _load_graph(session, oid, eff_gid, eff_now, holds=True, ng=new_goal)
    _validate_patch_object_ownership(session, oid, goal_id, bound_patch)
    try:
        plan = _resolve_plan(
            session, oid, (owner_uid, goal_win), principal, formal, bound_patch
        )
    except (sc.PatchError, ValueError) as exc:
        raise PatchValidationFailed(
            "Patch could not be applied to current graph", codes=("patch_apply_failed",)
        ) from exc
    ok, msg = False, ""
    codes: tuple[str, ...] = ()
    base_kw: dict[str, Any] = {
        "org_id": oid,
        "goal_id": goal.id if goal else None,
        "new_goal_payload": new_goal.model_dump(mode="json") if new_goal else None,
        "kind": pk,
        "ops": ops,
        "proposed_by_user_id": uid,
        "base_revision": goal.revision if goal else 1,
    }
    with session.begin_nested() as trial_sp:
        try:
            tg, tp = goal, bound_patch
            if tg is None:
                assert new_goal is not None
                tg = _build_new_goal_row(oid, uid, new_goal)
                session.add(tg)
                session.flush()
                tp = _rebind_patch_goal(bound_patch, tg.id)
            trial_pr = cm.CollabPatch(
                **{**base_kw, "goal_id": tg.id},
                status=cm.PatchStatus.FAILED,
                fail_reason="dry_run",
            )
            session.add(trial_pr)
            session.flush()
            ok, _, codes, msg = _try_apply(
                session, oid, tg, trial_pr, tp, before, allow_elastic, eff_now
            )
        finally:
            if trial_sp.is_active:
                trial_sp.rollback()
    if not ok:
        raise PatchValidationFailed(
            msg or "Collaboration patch validation failed", codes=codes
        )
    if not plan.can_direct_commit and (
        not plan.required_approvals
        or any(
            not ((r.eligible_user_ids | r.delegated_user_ids) - {uid})
            for r in plan.required_approvals
        )
    ):
        raise PatchConflict("Collaboration patch has no eligible non-proposer approver")
    if patch_id is not None:
        base_kw["id"] = patch_id
    pr = cm.CollabPatch(
        **base_kw,
        status=cm.PatchStatus.PENDING,
        hold_expires_at=eff_now + HOLD_DURATION,
    )
    session.add(pr)
    session.flush()
    det: dict[str, JsonValue] = {"goal_id": str(goal.id) if goal else None, "via": via}
    _audit(principal, session, "collab.patch_proposed", pr.id, det)
    if plan.can_direct_commit:
        args = (principal, session, goal, pr, bound_patch, emps)
        return _commit_locked(*args, (principal,), allow_elastic, via, eff_now)
    return pr


def _rk(r: cp.RequiredApproval) -> tuple[str, UUID | None]:
    return (r.approval_role.value, r.subject_employee_id)


def _all_done(plan: cp.ApprovalPlan, done: set[tuple[str, UUID | None]]) -> bool:
    return bool(plan.required_approvals) and all(
        _rk(r) in done for r in plan.required_approvals
    )


def decide_patch(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    decision: cm.ApprovalDecision | str,
    reason: str | None = None,
    allow_elastic: bool = False,  # noqa: ARG001
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Record an approval or rejection under deterministic locks; reject releases holds."""
    AD, CA = cm.ApprovalDecision, cm.CollabPatchApproval
    uid = _require_web_user(principal, via, "System accounts cannot approve patches")
    try:
        dec = AD(decision)
    except ValueError as exc:
        raise PatchInvalid("Invalid approval decision") from exc
    eff_now = _utc(now) if now is not None else utc_now()
    goal, pr, patch, emps = _lock_pending_patch(principal, session, patch_id)
    if uid == pr.proposed_by_user_id:
        raise cp.SelfApprovalForbidden()
    prop, plan, existing, done, approvers = _approval_state(
        session, principal.org_id, goal, pr, patch, eff_now
    )
    va, oid, pb = (
        cp.ApprovalPolicy.verify_approver,
        principal.org_id,
        pr.proposed_by_user_id,
    )
    matched, self_err = [], None
    for req in plan.required_approvals:
        if _rk(req) in done:
            continue
        try:
            va(session, principal, req, org_id=oid, proposed_by_user_id=pb)
            matched.append(req)
        except cp.SelfApprovalForbidden as exc:
            self_err = exc
        except cp.CollabForbidden:
            continue
    if not matched:
        if self_err is not None:
            raise self_err
        if any(
            a.approver_user_id == uid
            and (a.approval_role.value, a.subject_employee_id) in done
            for a in existing
        ):
            raise PatchConflict("Approver has already decided this patch")
        raise cp.CollabForbidden("Forbidden collaboration action")
    gid_opt = goal.id if goal else None
    _fail_if_expired(principal, session, goal, pr, via, eff_now)
    SC_R = cp.ApprovalRole.SELF_CONSENT
    to_rec = (
        sorted(matched, key=lambda r: r.approval_role != SC_R)[:1]
        if dec == AD.REJECTED
        else matched
    )
    by_key = {(a.approval_role.value, a.subject_employee_id): a for a in existing}
    for req in to_rec:
        key, ar = _rk(req), cm.ApprovalRole(req.approval_role.value)
        row = by_key.get(key) or CA(
            org_id=oid,
            patch_id=pr.id,
            approver_user_id=uid,
            subject_employee_id=req.subject_employee_id,
            approval_role=ar,
        )
        row.approver_user_id, row.decision, row.reason, row.via = uid, dec, reason, via
        session.add(row)
        done.add(key)
    approvers[uid] = principal
    session.flush()
    self_decl = dec == AD.REJECTED and any(r.approval_role == SC_R for r in to_rec)
    actor = Principal.system_worker(oid) if self_decl else principal
    out_dec = "not_reached" if self_decl else dec.value
    det: dict[str, JsonValue] = {
        "goal_id": str(gid_opt) if gid_opt else None,
        "via": via,
    }
    _audit(actor, session, "collab.patch_decided", pr.id, {**det, "decision": out_dec})
    if dec == AD.REJECTED:
        _fail_patch(actor, session, gid_opt, pr, out_dec, via)
        return pr
    if not _all_done(plan, done):
        return pr
    effective_elastic = extract_allow_elastic(pr.ops)
    actors = [prop, *(ap for k, ap in approvers.items() if k != prop.user_id)]
    args = (principal, session, goal, pr, patch, emps)
    return _commit_locked(*args, actors, effective_elastic, via, eff_now)


def commit_patch(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    allow_elastic: bool = False,  # noqa: ARG001
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Verify caller authority and all approvals, then commit atomically."""
    uid = _require_web_user(principal, via, "System accounts cannot commit patches")
    eff_now = _utc(now) if now is not None else utc_now()
    goal, pr, patch, emps = _lock_pending_patch(principal, session, patch_id)
    prop, plan, _, done, approvers = _approval_state(
        session, principal.org_id, goal, pr, patch, eff_now
    )
    if uid not in (
        {pr.proposed_by_user_id} | (set() if plan.can_direct_commit else set(approvers))
    ):
        raise cp.CollabForbidden("Not authorized to commit this collaboration patch")
    if not plan.can_direct_commit and not _all_done(plan, done):
        raise PatchConflict("Required collaboration patch approvals are incomplete")
    _fail_if_expired(principal, session, goal, pr, via, eff_now)
    effective_elastic = extract_allow_elastic(pr.ops)
    actors = [prop, *(ap for k, ap in approvers.items() if k != prop.user_id)]
    args = (principal, session, goal, pr, patch, emps)
    return _commit_locked(*args, actors, effective_elastic, via, eff_now)


def withdraw_patch(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Withdraw a pending collaboration patch and release its 72h capacity hold."""
    uid = _require_web_user(principal, via, "System accounts cannot withdraw patches")
    eff_now = _utc(now) if now is not None else utc_now()
    goal, pr, _, _ = _lock_pending_patch(principal, session, patch_id)
    if uid != pr.proposed_by_user_id and not principal.is_org_admin:
        raise cp.CollabForbidden(
            "Only the proposer or an org admin can withdraw this patch"
        )
    _fail_if_expired(principal, session, goal, pr, via, eff_now)
    pr.status = cm.PatchStatus.WITHDRAWN
    pr.fail_reason = None
    pr.hold_expires_at = None
    session.add(pr)
    _audit(
        principal,
        session,
        "collab.patch_withdrawn",
        pr.id,
        {"goal_id": str(goal.id) if goal else None, "via": via},
    )
    session.flush()
    return pr
