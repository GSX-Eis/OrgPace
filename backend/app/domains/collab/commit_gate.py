"""CommitGate preview, hold expiry, proposal lifecycle, and atomic patch commit."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pydantic
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy import func, or_, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.policies import manages_department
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
    extract_allow_unknown_workload,
    non_committable_op_codes,
    parse_collab_uuid,
    validate_patch_scope,
)
from app.domains.evidence import models as em
from app.domains.inbox.models import InboxItem, InboxKind, InboxTargetType
from app.domains.inbox.service import add_item
from app.domains.org import models as om
from app.i18n import bilingual, tr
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


@dataclass(frozen=True, slots=True)
class PatchGroupMemberSpec:
    patch: sc.GraphPatch
    goal_id: UUID | None = None
    new_goal: NewGoalDraftInput | None = None
    kind: cm.PatchKind | str = cm.PatchKind.PROPOSE


class PatchGroupMemberPreview(_Frozen):
    goal_id: UUID
    new_goal: NewGoalDraftInput | None = None
    expected_approvals: tuple[PreviewApproval, ...] = ()
    can_direct_commit: bool


class PatchGroupPreview(_Frozen):
    verdict: str
    is_feasible: bool
    hard_findings: tuple[PreviewFinding, ...] = ()
    soft_risks: tuple[PreviewFinding, ...] = ()
    feasibility: cp.FeasibilityProjection
    can_direct_commit: bool
    graph_fingerprint: str
    committable: bool = True
    non_committable_codes: tuple[str, ...] = ()
    members: tuple[PatchGroupMemberPreview, ...] = ()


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
    gid: UUID | Collection[UUID],
    eff: datetime,
    *,
    exclude_patch_id: UUID | None = None,
    exclude_patch_ids: Collection[UUID] = (),
) -> tuple[list[cm.CollabPatch], dict[UUID, UUID], dict[UUID, UUID]]:
    CP, CW, CC = cm.CollabPatch, cm.CollabWork, cm.CollabCommitment
    gset = {gid} if isinstance(gid, UUID) else set(gid)
    excl = set(exclude_patch_ids) | ({exclude_patch_id} if exclude_patch_id else set())
    hc = col(CP.hold_expires_at)
    pq = select(CP).where(CP.org_id == oid, CP.status == cm.PatchStatus.PENDING)
    pq = pq.where(hc.is_not(None), hc > eff)
    if excl:
        pq = pq.where(col(CP.id).notin_(sorted(excl)))
    pq = pq.order_by(col(CP.created_at), col(CP.id))
    pending = [
        r
        for r in db.exec(pq).all()
        if r.hold_expires_at and _utc(r.hold_expires_at) > eff
    ]
    if not pending:
        return [], {}, {}
    wq = select(CW.id, CW.goal_id).where(CW.org_id == oid)
    if gset:
        wq = wq.where(col(CW.goal_id).notin_(sorted(gset)))
    wg_other = dict(db.exec(wq).all())
    cg = dict(db.exec(select(CC.id, CC.goal_id).where(CC.org_id == oid)).all())
    return pending, wg_other, cg


def _overlay_pending_holds(
    gid: UUID | Collection[UUID],
    graph: sc.WorldGraph,
    pending: Sequence[cm.CollabPatch],
    wg_other: Mapping[UUID, UUID],
    cg: Mapping[UUID, UUID],
) -> sc.WorldGraph:
    """Overlay active pending holds onto a formal or post-patch WorldGraph."""
    if not pending:
        return graph
    CE, pu, ph = sc.CommitmentEdge, graph_store._puuid, graph_store._patch_holds
    gids = {gid} if isinstance(gid, UUID) else set(gid)
    fb_gid = next(iter(gids)) if len(gids) == 1 else None
    wgm = {w.work_id: u for w in graph.works if (u := pu(w.goal_id)) is not None}
    all_c = graph.all_commitments()
    fby: dict[tuple[UUID, str], sc.CommitmentEdge] = {}
    formal_by_goal: dict[UUID, list[sc.CommitmentEdge]] = {g: [] for g in gids}
    for c in graph.commitments:
        cgid = wgm.get(c.work_id) or fb_gid
        if cgid is None:
            continue
        scid = (
            c.commitment_id
            if pu(c.commitment_id) is not None
            else str(
                uuid5(NAMESPACE_URL, f"orgpace-preview-sim:{cgid}:c:{c.commitment_id}")
            )
        )
        swid = (
            c.work_id
            if pu(c.work_id) is not None
            else str(uuid5(NAMESPACE_URL, f"orgpace-preview-sim:{cgid}:w:{c.work_id}"))
        )
        sc_edge = (
            c
            if scid == c.commitment_id and swid == c.work_id
            else replace(c, commitment_id=scid, work_id=swid)
        )
        formal_by_goal.setdefault(cgid, []).append(sc_edge)
        fby[(cgid, sc_edge.commitment_id)] = sc_edge
    for c in all_c:
        if (
            (cu := pu(c.commitment_id)) is not None
            and (c_gid := cg.get(cu)) is not None
            and c_gid not in gids
        ):
            formal_by_goal.setdefault(c_gid, []).append(c)
            fby[(c_gid, c.commitment_id)] = c
    fws = {k: set(sc.iter_weeks(c.start_date, c.end_date)) for k, c in fby.items()}
    seen_c, vpids = (
        {c.commitment_id for c in all_c} | {k[1] for k in fby},
        {p.person_id for p in graph.people},
    )
    wg = dict(wg_other)
    wg.update(
        {
            wu: u
            for wk in graph.works
            if (wu := pu(wk.work_id)) and (u := pu(wk.goal_id))
        }
    )
    add_p: dict[str, list[sc.CommitmentEdge]] = {}
    add_g: list[sc.CommitmentEdge] = []

    def _rec(edge: sc.CommitmentEdge, pg: UUID | None) -> None:
        if edge.commitment_id not in seen_c:
            seen_c.add(edge.commitment_id)
            add_p.setdefault(edge.person_id, []).append(edge)
            if pg in gids:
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
            wmap = wg if pg in gids else wg_other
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


def _draft_goal_salt(is_group: bool, member_index: int = 0) -> str | None:
    return f"grp:{member_index}" if is_group else None


def _draft_goal_uuid(oid: UUID, ng: NewGoalDraftInput, salt: str | None = None) -> UUID:
    raw = json.dumps(ng.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    pfx = f"orgpace-new-goal:{oid}:{salt}:" if salt else f"orgpace-new-goal:{oid}:"
    return uuid5(NAMESPACE_URL, f"{pfx}{raw}")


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


type _ResolvedMember = tuple[
    cm.CollabGoal | None,
    UUID,
    UUID,
    tuple[date, date],
    sc.GraphPatch,
    NewGoalDraftInput | None,
    cm.PatchKind,
]


def _check_new_goal(
    db: Session, p: Principal, oid: UUID, ng: NewGoalDraftInput
) -> None:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden("系统账号不可创建协作目标")
    if (did := ng.context_department_id) is not None and not _has_dept(db, oid, did):
        raise HTTPException(status_code=404, detail="未找到该部门")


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
        fg = _load_graph_multi(db, oid, (g.id,), now, holds=False)
        return g, g.id, g.owner_user_id, (g.target_start, g.target_end), patch, fg
    assert ng is not None
    _check_new_goal(db, p, oid, ng)
    assert p.user_id is not None
    eg, win = (
        _draft_goal_uuid(oid, ng, salt=_draft_goal_salt(False)),
        (ng.target_start, ng.target_end),
    )
    fg = _load_graph_multi(db, oid, (), now, holds=False, ngs=((eg, ng),))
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


def _scope_temp_ids(idx: int, patch: sc.GraphPatch) -> sc.GraphPatch:
    def ns(s: str) -> str:
        return s if parse_collab_uuid(s) is not None else f"m{idx}::{s}"

    def ns_opt(s: str | None) -> str | None:
        return ns(s) if s else None

    def wk(w: sc.WorkNode) -> sc.WorkNode:
        return replace(
            w, work_id=ns(w.work_id), parent_work_id=ns_opt(w.parent_work_id)
        )

    def cm_f(c: sc.CommitmentEdge) -> sc.CommitmentEdge:
        return replace(c, commitment_id=ns(c.commitment_id), work_id=ns(c.work_id))

    def rl(x: sc.RelationEdge) -> sc.RelationEdge:
        dep = x.relation_type == "work_dependency"
        return replace(
            x,
            relation_id=ns(x.relation_id),
            work_id=ns_opt(x.work_id),
            source_id=ns(x.source_id) if dep else x.source_id,
            target_id=ns(x.target_id) if dep else x.target_id,
        )

    ops = tuple(
        replace(o, work=wk(o.work))
        if isinstance(o, sc.AddWork)
        else replace(o, work_id=ns(o.work_id))
        if isinstance(o, (sc.RemoveWork, sc.ShiftWorkWindow))
        else replace(o, work_id=ns_opt(o.work_id))
        if isinstance(o, sc.InjectRTFeedback)
        else replace(
            o,
            source_work_id=ns(o.source_work_id),
            new_works=tuple(wk(w) for w in o.new_works),
            new_relations=tuple(rl(x) for x in o.new_relations),
            new_commitments=tuple(cm_f(x) for x in o.new_commitments),
        )
        if isinstance(o, sc.SplitWork)
        else replace(
            o,
            source_work_ids=tuple(ns(s) for s in o.source_work_ids),
            merged_work=wk(o.merged_work),
            new_relations=tuple(rl(x) for x in o.new_relations),
            new_commitments=tuple(cm_f(x) for x in o.new_commitments),
        )
        if isinstance(o, sc.MergeWorks)
        else replace(o, relation=rl(o.relation))
        if isinstance(o, sc.AddRelation)
        else replace(o, relation_id=ns(o.relation_id))
        if isinstance(o, sc.RemoveRelation)
        else replace(o, commitment=cm_f(o.commitment))
        if isinstance(o, sc.UpsertCommitment)
        else replace(o, commitment_id=ns(o.commitment_id))
        if isinstance(o, sc.RemoveCommitment)
        else o
        for o in patch.ops
    )
    return sc.GraphPatch(ops=ops, note=patch.note)


def _simulate_preview(
    principal: Principal,
    session: Session,
    resolved: Sequence[_ResolvedMember],
    formal: sc.WorldGraph,
    eff_now: datetime,
    *,
    allow_elastic: bool,
    include_diff: bool,
    gp: bool,
    exclude_patch_id: UUID | None = None,
) -> tuple[
    sc.ValidationReport,
    cp.FeasibilityProjection,
    tuple[PreviewFinding, ...],
    tuple[PreviewFinding, ...],
    list[cp.ApprovalPlan],
    list[tuple[PreviewApproval, ...]],
    bool,
    tuple[str, ...],
    str,
    sc.ImpactDiff | None,
]:
    oid, VP = principal.org_id, cp.VisibilityPolicy
    vis_mode, _ = _load_modes(session, oid)
    eff_gids = [r[1] for r in resolved]
    for g, _, _, _, bp, _, _ in resolved:
        encode_patch(bp)
        _validate_patch_object_ownership(session, oid, g.id if g else None, bp)
    pending, wg_other, cg = _load_pending_snapshot(
        session, oid, eff_gids, eff_now, exclude_patch_id=exclude_patch_id
    )
    base_holds = _overlay_pending_holds(eff_gids, formal, pending, wg_other, cg)
    after_formal, plans = formal, []
    try:
        for idx, (_, _, ouid, gwin, bp, _, _) in enumerate(resolved):
            sim_bp = _scope_temp_ids(idx, bp) if len(resolved) > 1 else bp
            after_formal = sc.apply_patch(after_formal, sim_bp)
            plans.append(
                _resolve_plan(session, oid, (ouid, gwin), principal, formal, sim_bp)
            )
    except (sc.PatchError, ValueError) as exc:
        raise PatchValidationFailed(
            "Patch could not be applied to current graph", codes=("patch_apply_failed",)
        ) from exc
    after = _overlay_pending_holds(eff_gids, after_formal, pending, wg_other, cg)
    touched = {e for pl in plans for e in pl.touched_employee_ids}
    report = sc.validate(
        _scope_validation_graph(
            after, _relevant_person_ids(formal, after, touched_eids=touched)
        ),
        allow_elastic=allow_elastic,
    )
    non_comm = tuple(
        dict.fromkeys(c for r in resolved for c in non_committable_op_codes(r[4]))
    )
    subj_set = touched | {
        r.subject_employee_id
        for pl in plans
        for r in pl.required_approvals
        if r.subject_employee_id is not None
    }
    for f in (*report.hard_findings, *report.soft_risks):
        if pid := _opt_uuid(f.person_id):
            subj_set.add(pid)
        for k, v in f.details:
            if k == "mentor_person_id" and isinstance(v, str) and (mid := _opt_uuid(v)):
                subj_set.add(mid)
    subj_eids = sorted(subj_set)
    uids = {
        u for pl in plans for r in pl.required_approvals for u in r.eligible_user_ids
    }
    emps, srcs, u_emps = _load_ctx(session, oid, subj_eids, uids)
    cands = [
        cp.CandidatePersonInput(
            employee_id=eid,
            employee_org_id=oid,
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
    feas = VP.project_feasibility_for_viewer(
        principal,
        org_id=oid,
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
    exp_per_plan = [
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
            for r in pl.required_approvals
            if r.subject_employee_id is None
            or _can_view_emp(principal, vis_mode, emps.get(r.subject_employee_id), gp)
        )
        for pl in plans
    ]
    fp = graph_store.compute_graph_fingerprint(base_holds)
    scope = sc.ProjectionScope(
        goal_ids=frozenset(str(g) for g in eff_gids), allow_elastic=allow_elastic
    )
    raw_diff = (
        sc.diff_impact(base_holds, after, scope)
        if (include_diff and not feas.withheld)
        else None
    )
    return (
        report,
        feas,
        hard,
        soft,
        plans,
        exp_per_plan,
        not non_comm,
        non_comm,
        fp,
        raw_diff,
    )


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
    eff_now = _utc(now) if now is not None else utc_now()
    goal, eff_gid, ouid, gwin, bp, formal = _resolve_target(
        session, principal, goal_id, new_goal, patch, eff_now, lock=False
    )
    resolved: list[_ResolvedMember] = [
        (goal, eff_gid, ouid, gwin, bp, new_goal, cm.PatchKind.PROPOSE)
    ]
    report, feas, hard, soft, plans, exp_list, comm, non_comm, fp, raw_diff = (
        _simulate_preview(
            principal,
            session,
            resolved,
            formal,
            eff_now,
            allow_elastic=allow_elastic,
            include_diff=include_diff,
            gp=is_authorized_global_planner,
            exclude_patch_id=exclude_patch_id,
        )
    )
    pv = PatchPreview(
        goal_id=eff_gid,
        verdict=feas.conclusion or "withheld",
        is_feasible=report.is_feasible and not feas.withheld,
        hard_findings=hard,
        soft_risks=soft,
        feasibility=feas,
        expected_approvals=exp_list[0],
        can_direct_commit=comm and plans[0].can_direct_commit,
        graph_fingerprint=fp,
        committable=comm,
        non_committable_codes=non_comm,
    )
    return pv, raw_diff


def _resolve_group_targets(
    db: Session,
    p: Principal,
    members: Sequence[PatchGroupMemberSpec],
    now: datetime,
    *,
    lock: bool,
    allow_same_goal: bool = False,
) -> tuple[list[_ResolvedMember], sc.WorldGraph]:
    if len(members) < 2:
        raise PatchInvalid(tr("联动提议组至少需要 2 个成员补丁"))
    oid, CG, seen, ex_gids = p.org_id, cm.CollabGoal, set[UUID](), list[UUID]()
    for m in members:
        if (m.goal_id is None) == (m.new_goal is None):
            raise PatchInvalid("Exactly one of goal_id or new_goal must be provided")
        if m.goal_id is not None:
            if not allow_same_goal and m.goal_id in seen:
                raise PatchInvalid(tr("联动提议组内不能重复包含同一协作目标"))
            if m.goal_id not in seen:
                ex_gids.append(m.goal_id)
            seen.add(m.goal_id)
        else:
            assert m.new_goal is not None
            _check_new_goal(db, p, oid, m.new_goal)
    gmap: dict[UUID, cm.CollabGoal] = {}
    for gid in sorted(ex_gids):
        q = select(CG).where(CG.org_id == oid, CG.id == gid)
        if (
            g := _lock_opt(db, CG, oid, gid) if lock else db.exec(q).one_or_none()
        ) is None:
            raise CollabNotFound()
        gmap[gid] = g
    res: list[_ResolvedMember] = []
    ngs: list[tuple[UUID, NewGoalDraftInput]] = []
    for idx, m in enumerate(members):
        try:
            pk = cm.PatchKind(m.kind)
        except ValueError as exc:
            raise PatchInvalid("Invalid collaboration patch kind") from exc
        if m.goal_id is not None:
            g = gmap[m.goal_id]
            validate_patch_scope(g.id, m.patch)
            res.append(
                (
                    g,
                    g.id,
                    g.owner_user_id,
                    (g.target_start, g.target_end),
                    m.patch,
                    None,
                    pk,
                )
            )
        else:
            assert m.new_goal is not None and p.user_id is not None
            eg = _draft_goal_uuid(oid, m.new_goal, salt=_draft_goal_salt(True, idx))
            ngs.append((eg, m.new_goal))
            res.append(
                (
                    None,
                    eg,
                    p.user_id,
                    (m.new_goal.target_start, m.new_goal.target_end),
                    _rebind_patch_goal(m.patch, eg),
                    m.new_goal,
                    pk,
                )
            )
    return res, _load_graph_multi(db, oid, sorted(ex_gids), now, holds=False, ngs=ngs)


def preview_patch_group_with_impact(
    principal: Principal,
    session: Session,
    members: Sequence[PatchGroupMemberSpec],
    *,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    now: datetime | None = None,
    include_diff: bool = True,
) -> tuple[PatchGroupPreview, sc.ImpactDiff | None]:
    """Simulate a multi-goal patch group on a joint WorldGraph with redaction."""
    eff_now = _utc(now) if now is not None else utc_now()
    resolved, formal = _resolve_group_targets(
        session, principal, members, eff_now, lock=False
    )
    report, feas, hard, soft, plans, exp_list, comm, non_comm, fp, raw_diff = (
        _simulate_preview(
            principal,
            session,
            resolved,
            formal,
            eff_now,
            allow_elastic=allow_elastic,
            include_diff=include_diff,
            gp=is_authorized_global_planner,
        )
    )
    m_pvs = tuple(
        PatchGroupMemberPreview(
            goal_id=eg,
            new_goal=ng,
            can_direct_commit=comm and pl.can_direct_commit,
            expected_approvals=exp,
        )
        for (_, eg, _, _, _, ng, _), pl, exp in zip(
            resolved, plans, exp_list, strict=True
        )
    )
    pv = PatchGroupPreview(
        verdict=feas.conclusion or "withheld",
        is_feasible=report.is_feasible and not feas.withheld,
        hard_findings=hard,
        soft_risks=soft,
        feasibility=feas,
        can_direct_commit=comm and all(m.can_direct_commit for m in m_pvs),
        graph_fingerprint=fp,
        committable=comm,
        non_committable_codes=non_comm,
        members=m_pvs,
    )
    return pv, raw_diff


def expire_patches(
    session: Session, *, org_id: UUID | None = None, now: datetime | None = None
) -> int:
    """Expire pending holds with hold_expires_at <= now in strict global lock order."""
    eff_now, CP, CG = (
        _utc(now) if now is not None else utc_now(),
        cm.CollabPatch,
        cm.CollabGoal,
    )
    q = select(CP.org_id, CP.id, CP.patch_group_id, CP.goal_id).where(
        CP.status == cm.PatchStatus.PENDING,
        col(CP.hold_expires_at).is_not(None),
        col(CP.hold_expires_at) <= eff_now,
    )
    if org_id is not None:
        q = q.where(CP.org_id == org_id)
    if not (seeds := session.exec(q).all()):
        return 0
    grp_keys = {(o, gid) for o, _, gid, _ in seeds if gid is not None}
    cands: dict[UUID, tuple[UUID, UUID | None, UUID | None]] = {
        pid: (o, gid, goal_id) for o, pid, gid, goal_id in seeds if gid is None
    }
    for o, gid in sorted(grp_keys):
        for m_pid, m_gid in session.exec(
            select(CP.id, CP.goal_id).where(CP.org_id == o, CP.patch_group_id == gid)
        ).all():
            cands[m_pid] = (o, gid, m_gid)
    if cand_gpairs := sorted({(o, g) for o, _, g in cands.values() if g is not None}):
        session.exec(
            select(CG.id)
            .where(tuple_(col(CG.org_id), col(CG.id)).in_(cand_gpairs))
            .order_by(col(CG.id))
            .with_for_update()
        ).all()
    cand_ppairs = sorted((o, pid) for pid, (o, _, _) in cands.items())
    locked = list(
        session.exec(
            select(CP)
            .where(tuple_(col(CP.org_id), col(CP.id)).in_(cand_ppairs))
            .order_by(col(CP.id))
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    epairs: set[tuple[UUID, UUID]] = set()
    for r in locked:
        if r.status == cm.PatchStatus.PENDING:
            try:
                epairs.update(
                    (r.org_id, eid)
                    for eid in patch_apply.collect_touched_employee_ids(
                        session, r.org_id, decode_patch(r.ops)
                    )
                )
            except PatchInvalid:
                pass
    if epairs:
        session.exec(
            select(om.Employee.id)
            .where(
                tuple_(col(om.Employee.org_id), col(om.Employee.id)).in_(sorted(epairs))
            )
            .order_by(col(om.Employee.id))
            .with_for_update()
        ).all()
    to_exp = [
        r
        for r in locked
        if r.patch_group_id is None
        and r.status == cm.PatchStatus.PENDING
        and r.hold_expires_at is not None
        and _utc(r.hold_expires_at) <= eff_now
    ]
    for o, gid in sorted(grp_keys):
        grp_rows = [r for r in locked if r.org_id == o and r.patch_group_id == gid]
        if (
            grp_rows
            and all(r.status == cm.PatchStatus.PENDING for r in grp_rows)
            and any(
                r.hold_expires_at is not None and _utc(r.hold_expires_at) <= eff_now
                for r in grp_rows
            )
        ):
            to_exp.extend(grp_rows)
    for row in sorted(to_exp, key=lambda r: r.id):
        row.status, row.fail_reason = cm.PatchStatus.FAILED, "expired"
        session.add(row)
        det: dict[str, JsonValue] = {
            "goal_id": str(row.goal_id) if row.goal_id is not None else None,
            "fail_reason": "expired",
        }
        if row.patch_group_id is not None:
            det["patch_group_id"] = str(row.patch_group_id)
        record_audit(
            session,
            org_id=row.org_id,
            actor_type=ActorKind.SYSTEM_WORKER,
            actor_id=None,
            action="collab.patch_failed",
            target_type="collab_patch",
            target_id=str(row.id),
            details=det,
            flush=False,
        )
    if to_exp:
        by_org: dict[UUID, list[UUID]] = {}
        for row in to_exp:
            by_org.setdefault(row.org_id, []).append(row.id)
        for exp_oid, exp_pids in by_org.items():
            _close_patch_inbox_items(session, exp_oid, exp_pids, eff_now)
        session.flush()
    return len(to_exp)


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
    if pr.patch_group_id is not None:
        det["patch_group_id"] = str(pr.patch_group_id)
    _audit(p, db, "collab.patch_failed", pr.id, det)
    db.flush()


_PATCH_INBOX_NOTICE = "你有新的协作方案待确认或审批，请前往「协作工作台」处理。"


def _notify_patch_approvers(
    session: Session,
    prs: Sequence[cm.CollabPatch],
    plans: Sequence[cp.ApprovalPlan],
    proposer_uid: UUID,
    custom_notices: Sequence[tuple[str, str]] | None = None,
) -> None:
    def_zh, def_en = bilingual(_PATCH_INBOX_NOTICE)
    for idx, (pr, pl) in enumerate(zip(prs, plans, strict=True)):
        if pl.can_direct_commit:
            continue
        msg_zh, msg_en = (
            custom_notices[idx]
            if custom_notices is not None and idx < len(custom_notices)
            else (def_zh, def_en)
        )
        recipients = sorted(
            {
                uid
                for req in pl.required_approvals
                for uid in (req.eligible_user_ids | req.delegated_user_ids)
                if uid != proposer_uid
            },
            key=str,
        )
        for recipient_uid in recipients:
            add_item(
                session,
                InboxItem(
                    org_id=pr.org_id,
                    recipient_user_id=recipient_uid,
                    kind=InboxKind.CAPACITY,
                    target_type=InboxTargetType.COLLAB_PATCH,
                    target_id=pr.id,
                    message=msg_zh,
                    message_en=msg_en,
                ),
            )


def _close_patch_inbox_items(
    session: Session,
    org_id: UUID,
    patch_ids: Sequence[UUID],
    now: datetime,
    *,
    keep_user_ids: Collection[UUID] = (),
) -> None:
    if not patch_ids:
        return
    stmt = update(InboxItem).where(
        col(InboxItem.org_id) == org_id,
        col(InboxItem.kind) == InboxKind.CAPACITY,
        col(InboxItem.target_type) == InboxTargetType.COLLAB_PATCH,
        col(InboxItem.target_id).in_(patch_ids),
        col(InboxItem.done_at).is_(None),
    )
    if keep_user_ids:
        stmt = stmt.where(
            or_(
                col(InboxItem.recipient_user_id).is_(None),
                col(InboxItem.recipient_user_id).not_in(keep_user_ids),
            )
        )
    session.exec(
        stmt.values(done_at=now, read_at=func.coalesce(InboxItem.read_at, now))
    )


def _fail_group_patches(
    p: Principal,
    db: Session,
    prs: Sequence[cm.CollabPatch],
    gids: Sequence[UUID | None],
    reason: str,
    via: str,
    *,
    now: datetime | None = None,
) -> None:
    for pr, gid in sorted(zip(prs, gids, strict=True), key=lambda pair: pair[0].id):
        _fail_patch(p, db, gid, pr, reason, via)
    _close_patch_inbox_items(
        db, p.org_id, [pr.id for pr in prs], now if now is not None else utc_now()
    )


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


def _load_graph_multi(
    db: Session,
    oid: UUID,
    existing_gids: Collection[UUID],
    now: datetime,
    *,
    holds: bool,
    excl_ids: Collection[UUID] = (),
    ngs: Sequence[tuple[UUID, NewGoalDraftInput]] = (),
    dw: Collection[UUID] = (),
    dc: Collection[UUID] = (),
) -> sc.WorldGraph:
    gw = tuple((ng.target_start, ng.target_end) for _, ng in ngs)
    base = graph_store.load_world_graph(
        db,
        oid,
        goal_ids=tuple(existing_gids),
        include_pending_holds=holds,
        exclude_patch_ids=excl_ids,
        now=now,
        extra_goal_windows=gw,
        exclude_draft_work_ids=dw,
        exclude_draft_commitment_ids=dc,
    )
    if not ngs:
        return base
    extra = tuple(
        sc.GoalNode(str(dg), ng.title, ng.target_start, ng.target_end, ng.priority)
        for dg, ng in ngs
    )
    return replace(base, goals=(*base.goals, *extra))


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


def _group_member_index(db: Session, oid: UUID, pr: cm.CollabPatch) -> int:
    assert pr.patch_group_id is not None
    CP = cm.CollabPatch
    ids = list(
        db.exec(
            select(CP.id)
            .where(CP.org_id == oid, CP.patch_group_id == pr.patch_group_id)
            .order_by(col(CP.created_at), col(CP.id))
        ).all()
    )
    try:
        return ids.index(pr.id)
    except ValueError as exc:
        raise CollabNotFound() from exc


def _approval_state(
    db: Session,
    oid: UUID,
    goal: cm.CollabGoal | None,
    pr: cm.CollabPatch,
    patch: sc.GraphPatch,
    now: datetime,
    *,
    group_idx: int | None = None,
) -> tuple[
    Principal,
    cp.ApprovalPlan,
    list[cm.CollabPatchApproval],
    set[tuple[str, UUID | None]],
    dict[UUID, Principal],
]:
    proposer, CA = _user_p(db, oid, pr.proposed_by_user_id), cm.CollabPatchApproval
    if goal is not None:
        formal = _load_graph_multi(db, oid, (goal.id,), now, holds=False)
        plan = _resolve_plan(db, oid, goal, proposer, formal, patch)
    else:
        ng = NewGoalDraftInput.model_validate(pr.new_goal_payload)
        is_grp = pr.patch_group_id is not None
        g_idx = (
            _group_member_index(db, oid, pr)
            if is_grp and group_idx is None
            else (group_idx or 0)
        )
        dg = _draft_goal_uuid(oid, ng, salt=_draft_goal_salt(is_grp, g_idx))
        formal = _load_graph_multi(db, oid, (), now, holds=False, ngs=((dg, ng),))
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


def _lock_pending_scope(
    p: Principal, db: Session, pid: UUID
) -> tuple[
    int,
    list[cm.CollabPatch],
    dict[UUID, cm.CollabGoal],
    list[sc.GraphPatch],
    dict[UUID, om.Employee],
]:
    CG, CP = cm.CollabGoal, cm.CollabPatch
    meta = db.exec(
        select(CP.id, CP.goal_id, CP.patch_group_id).where(
            CP.org_id == p.org_id, CP.id == pid
        )
    ).one_or_none()
    if meta is None:
        raise CollabNotFound()
    rows_meta = (
        list(
            db.exec(
                select(CP.id, CP.goal_id)
                .where(CP.org_id == p.org_id, CP.patch_group_id == meta[2])
                .order_by(col(CP.id))
            ).all()
        )
        if meta[2] is not None
        else [(meta[0], meta[1])]
    )
    if not rows_meta:
        raise CollabNotFound()
    gmap = {
        gid: g
        for gid in sorted({g for _, g in rows_meta if g is not None})
        if (g := _lock_opt(db, CG, p.org_id, gid)) is not None
    }
    if len(gmap) != len({g for _, g in rows_meta if g is not None}):
        raise CollabNotFound()
    locked_prs = [
        r
        for pid_i in sorted(i for i, _ in rows_meta)
        if (r := _lock_opt(db, CP, p.org_id, pid_i)) is not None
    ]
    if len(locked_prs) != len(rows_meta):
        raise CollabNotFound()
    if any(r.status != cm.PatchStatus.PENDING for r in locked_prs):
        raise PatchConflict("Collaboration patch has already been processed")
    for r in locked_prs:
        if r.goal_id is not None and r.goal_id not in gmap:
            if (g := _lock_opt(db, CG, p.org_id, r.goal_id)) is None:
                raise CollabNotFound()
            gmap[r.goal_id] = g
    prs = sorted(locked_prs, key=lambda r: (r.created_at, r.id))
    idx = next(i for i, r in enumerate(prs) if r.id == pid)
    patches, all_eids = [], set[UUID]()
    for r in prs:
        pt = decode_patch(r.ops)
        validate_patch_scope(r.goal_id, pt)
        if r.goal_id is None:
            NewGoalDraftInput.model_validate(r.new_goal_payload)
        patches.append(pt)
        all_eids.update(patch_apply.collect_touched_employee_ids(db, p.org_id, pt))
    return idx, prs, gmap, patches, _lock_emps(db, p.org_id, all_eids)


def _fail_if_expired_group(
    p: Principal, db: Session, prs: Sequence[cm.CollabPatch], via: str, now: datetime
) -> None:
    if any(
        r.hold_expires_at is not None and _utc(r.hold_expires_at) <= now for r in prs
    ):
        _fail_group_patches(
            Principal.system_worker(p.org_id),
            db,
            prs,
            [r.goal_id for r in prs],
            "expired",
            via,
            now=now,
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


def _try_apply_group(
    db: Session,
    oid: UUID,
    goals: Sequence[cm.CollabGoal],
    prs: Sequence[cm.CollabPatch],
    patches: Sequence[sc.GraphPatch],
    live_b: sc.WorldGraph,
    allow_elastic: bool,
    now: datetime,
    *,
    allow_unknown_workload: bool = False,
) -> tuple[bool, sc.WorldGraph | None, tuple[str, ...], str]:
    try:
        bc, nw_s, nc_s, touched = (
            {c.commitment_id for c in live_b.commitments},
            list[str](),
            list[str](),
            set[UUID](),
        )
        for goal, pr, patch in zip(goals, prs, patches, strict=True):
            _validate_patch_object_ownership(db, oid, goal.id, patch)
            patch_apply.apply_patch_to_db(db, oid, goal, pr, patch, now)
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
            touched.update(
                cp.ApprovalPolicy.extract_touched_employee_ids(live_b, patch)
            )
        pu = graph_store._puuid
        dw = {u for s in nw_s if (u := pu(s)) is not None}
        dc = {u for s in nc_s if s not in bc and (u := pu(s)) is not None}
        live_a = _load_graph_multi(
            db,
            oid,
            [g.id for g in goals],
            now,
            holds=True,
            excl_ids={r.id for r in prs},
            dw=dw,
            dc=dc,
        )
        report = sc.validate(
            _scope_validation_graph(
                live_a, _relevant_person_ids(live_b, live_a, touched_eids=touched)
            ),
            allow_elastic=allow_elastic,
        )
        hard_blockers = [
            f
            for f in report.hard_findings
            if not (allow_unknown_workload and f.severity == "hard_insufficient_data")
        ]
        if not hard_blockers:
            return True, live_a, (), ""
        codes = tuple(dict.fromkeys(f.code for f in hard_blockers))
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
    if pr.patch_group_id is not None:
        det["patch_group_id"] = str(pr.patch_group_id)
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


def _commit_group_locked(
    p: Principal,
    db: Session,
    prs: Sequence[cm.CollabPatch],
    gmap: Mapping[UUID, cm.CollabGoal],
    patches: Sequence[sc.GraphPatch],
    emps: dict[UUID, om.Employee],
    actors: Sequence[Principal],
    allow_elastic: bool,
    via: str,
    now: datetime,
    *,
    target_idx: int = 0,
    allow_unknown_workload: bool = False,
) -> cm.CollabPatch:
    orig_gids = [pr.goal_id for pr in prs]
    ngs = [
        (
            _draft_goal_uuid(
                p.org_id,
                ng := NewGoalDraftInput.model_validate(pr.new_goal_payload),
                salt=_draft_goal_salt(pr.patch_group_id is not None, i),
            ),
            ng,
        )
        for i, pr in enumerate(prs)
        if pr.goal_id is None
    ]
    live_b = _load_graph_multi(
        db,
        p.org_id,
        [g for g in orig_gids if g],
        now,
        holds=True,
        excl_ids={r.id for r in prs},
        ngs=ngs,
    )
    committed, msg = False, ""
    codes: tuple[str, ...] = ()
    with db.begin_nested() as sp:
        try:
            if len(prs) > 1 and any(
                pr.goal_id is not None and gmap[pr.goal_id].revision != pr.base_revision
                for pr in prs
            ):
                codes, msg = (
                    ("revision_conflict",),
                    "Target goal revision conflicted with pending patch group",
                )
            else:
                gs, pts = [], []
                for pr, patch in zip(prs, patches, strict=True):
                    if pr.goal_id is not None:
                        g, pt = gmap[pr.goal_id], patch
                    else:
                        g = _create_goal_for_patch(db, p.org_id, pr)
                        pr.goal_id, pt = g.id, _rebind_patch_goal(patch, g.id)
                        pr.ops = encode_patch(
                            pt,
                            allow_elastic=allow_elastic,
                            allow_unknown_workload=extract_allow_unknown_workload(
                                pr.ops
                            ),
                        )
                    gs.append(g)
                    pts.append(pt)
                ok, live_a, codes, msg = _try_apply_group(
                    db,
                    p.org_id,
                    gs,
                    prs,
                    pts,
                    live_b,
                    allow_elastic,
                    now,
                    allow_unknown_workload=allow_unknown_workload,
                )
                if ok:
                    assert live_a is not None
                    cmf, PS = patch_apply.confirm_manager_forecasts, cm.PatchStatus
                    for g, pr, pt in zip(gs, prs, pts, strict=True):
                        cmf(db, p.org_id, g, pr, live_b, live_a, pt, actors, emps, via)
                        if (
                            g.status == cm.GoalStatus.DRAFT
                            and pr.kind == cm.PatchKind.PROPOSE
                        ):
                            g.status = cm.GoalStatus.ACTIVE
                        g.revision += 1
                        pr.status, pr.fail_reason, pr.committed_at = (
                            PS.COMMITTED,
                            None,
                            now,
                        )
                        db.add_all([g, pr])
                        det: dict[str, JsonValue] = {
                            "goal_id": str(g.id),
                            "goal_revision": g.revision,
                            "via": via,
                        }
                        if pr.patch_group_id is not None:
                            det["patch_group_id"] = str(pr.patch_group_id)
                        _audit(p, db, "collab.patch_committed", pr.id, det)
                    _close_patch_inbox_items(db, p.org_id, [r.id for r in prs], now)
                    db.flush()
                    committed = True
                    return prs[target_idx]
        except Exception as exc:
            codes, msg = _match_patch_err(exc)
        finally:
            if not committed:
                if sp.is_active:
                    sp.rollback()
                for g in gmap.values():
                    db.expire(g)
                for pr in prs:
                    db.expire(pr)
    reason = ",".join(codes) if codes else "validation_failed"
    _fail_group_patches(p, db, prs, orig_gids, reason, via)
    raise PatchFailed(
        msg or "Collaboration patch validation failed", codes=codes, fail_reason=reason
    )


def _draft_card_patch_uuid(oid: UUID, cid: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"orgpace-draft-card-patch:{oid}:{cid}")


def _propose_resolved(
    principal: Principal,
    session: Session,
    uid: UUID,
    resolved: Sequence[_ResolvedMember],
    formal: sc.WorldGraph,
    *,
    allow_elastic: bool,
    via: str,
    eff_now: datetime,
    is_group: bool,
    patch_group_id: UUID | None = None,
    single_patch_id: UUID | None = None,
    custom_notices: Sequence[tuple[str, str]] | None = None,
    allow_unknown_workload: bool = False,
) -> list[cm.CollabPatch]:
    oid = principal.org_id
    enc_ops = [
        encode_patch(
            r[4],
            allow_elastic=allow_elastic,
            allow_unknown_workload=allow_unknown_workload,
        )
        for r in resolved
    ]
    emps = _lock_emps(
        session,
        oid,
        {
            e
            for r in resolved
            for e in patch_apply.collect_touched_employee_ids(session, oid, r[4])
        },
    )
    ex_gids = [r[0].id for r in resolved if r[0] is not None]
    ngs = [(r[1], r[5]) for r in resolved if r[0] is None and r[5] is not None]
    before = _load_graph_multi(session, oid, ex_gids, eff_now, holds=True, ngs=ngs)
    plans: list[cp.ApprovalPlan] = []
    for g, _, ouid, gwin, bp, _, _ in resolved:
        _validate_patch_object_ownership(session, oid, g.id if g else None, bp)
        try:
            plans.append(
                _resolve_plan(session, oid, (ouid, gwin), principal, formal, bp)
            )
        except (sc.PatchError, ValueError) as exc:
            raise PatchValidationFailed(
                "Patch could not be applied to current graph",
                codes=("patch_apply_failed",),
            ) from exc
    base_kws: list[dict[str, Any]] = [
        {
            "org_id": oid,
            "goal_id": g.id if g else None,
            "new_goal_payload": ng.model_dump(mode="json") if ng else None,
            "kind": pk,
            "ops": ops,
            "proposed_by_user_id": uid,
            "base_revision": g.revision if g else 1,
        }
        for (g, _, _, _, _, ng, pk), ops in zip(resolved, enc_ops, strict=True)
    ]
    if single_patch_id is not None and not is_group:
        base_kws[0]["id"] = single_patch_id
    ok, msg = False, ""
    codes: tuple[str, ...] = ()
    with session.begin_nested() as trial_sp:
        try:
            tgs, tps, tprs = [], [], []
            for (g, _, _, _, bp, ng, _), bkw in zip(resolved, base_kws, strict=True):
                tg, tp = g, bp
                if tg is None:
                    assert ng is not None
                    tg = _build_new_goal_row(oid, uid, ng)
                    session.add(tg)
                    session.flush()
                    tp = _rebind_patch_goal(bp, tg.id)
                tpr = cm.CollabPatch(
                    **{**bkw, "goal_id": tg.id},
                    status=cm.PatchStatus.FAILED,
                    fail_reason="dry_run",
                )
                session.add(tpr)
                tgs.append(tg)
                tps.append(tp)
                tprs.append(tpr)
            session.flush()
            ok, _, codes, msg = _try_apply_group(
                session,
                oid,
                tgs,
                tprs,
                tps,
                before,
                allow_elastic,
                eff_now,
                allow_unknown_workload=allow_unknown_workload,
            )
        finally:
            if trial_sp.is_active:
                trial_sp.rollback()
    if not ok:
        raise PatchValidationFailed(
            msg or "Collaboration patch validation failed", codes=codes
        )
    for pl in plans:
        if not pl.can_direct_commit and (
            not pl.required_approvals
            or any(
                not ((r.eligible_user_ids | r.delegated_user_ids) - {uid})
                for r in pl.required_approvals
            )
        ):
            raise PatchConflict(
                "Collaboration patch has no eligible non-proposer approver"
            )
    gid_grp = (patch_group_id or uuid4()) if is_group else None
    hold_exp = eff_now + HOLD_DURATION
    prs = [
        cm.CollabPatch(
            **bkw,
            patch_group_id=gid_grp,
            status=cm.PatchStatus.PENDING,
            hold_expires_at=hold_exp,
            created_at=eff_now + timedelta(microseconds=i),
        )
        for i, bkw in enumerate(base_kws)
    ]
    session.add_all(prs)
    session.flush()
    for pr in prs:
        det: dict[str, JsonValue] = {
            "goal_id": str(pr.goal_id) if pr.goal_id else None,
            "via": via,
        }
        if gid_grp is not None:
            det["patch_group_id"] = str(gid_grp)
        _audit(principal, session, "collab.patch_proposed", pr.id, det)
    if all(pl.can_direct_commit for pl in plans):
        gmap = {r[0].id: r[0] for r in resolved if r[0] is not None}
        _commit_group_locked(
            principal,
            session,
            prs,
            gmap,
            [r[4] for r in resolved],
            emps,
            (principal,),
            allow_elastic,
            via,
            eff_now,
            allow_unknown_workload=allow_unknown_workload,
        )
    else:
        _notify_patch_approvers(session, prs, plans, uid, custom_notices=custom_notices)
    return prs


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
    custom_notice: tuple[str, str] | None = None,
    allow_unknown_workload: bool = False,
) -> cm.CollabPatch:
    """Propose a GraphPatch with deterministic locks, 72h hold, or direct commit."""
    uid = _require_web_user(principal, via, "System accounts cannot propose patches")
    if not patch.ops:
        raise PatchInvalid("Patch ops must not be empty")
    try:
        pk = cm.PatchKind(kind)
    except ValueError as exc:
        raise PatchInvalid("Invalid collaboration patch kind") from exc
    eff_now = _utc(now) if now is not None else utc_now()
    goal, eff_gid, owner_uid, goal_win, bound_patch, formal = _resolve_target(
        session, principal, goal_id, new_goal, patch, eff_now, lock=True
    )
    resolved: list[_ResolvedMember] = [
        (goal, eff_gid, owner_uid, goal_win, bound_patch, new_goal, pk)
    ]
    return _propose_resolved(
        principal,
        session,
        uid,
        resolved,
        formal,
        allow_elastic=allow_elastic,
        via=via,
        eff_now=eff_now,
        is_group=False,
        single_patch_id=patch_id,
        custom_notices=(custom_notice,) if custom_notice else None,
        allow_unknown_workload=allow_unknown_workload,
    )[0]


def propose_patch_group(
    principal: Principal,
    session: Session,
    members: Sequence[PatchGroupMemberSpec],
    *,
    allow_elastic: bool = False,
    via: str = "web",
    now: datetime | None = None,
    patch_group_id: UUID | None = None,
    allow_same_goal: bool = False,
    custom_notices: Sequence[tuple[str, str]] | None = None,
    allow_unknown_workload: bool = False,
) -> list[cm.CollabPatch]:
    """Propose a linked multi-goal patch group with joint validation and shared hold."""
    uid = _require_web_user(principal, via, "System accounts cannot propose patches")
    for m in members:
        if not m.patch.ops:
            raise PatchInvalid("Patch ops must not be empty")
    eff_now = _utc(now) if now is not None else utc_now()
    resolved, formal = _resolve_group_targets(
        session, principal, members, eff_now, lock=True, allow_same_goal=allow_same_goal
    )
    return _propose_resolved(
        principal,
        session,
        uid,
        resolved,
        formal,
        allow_elastic=allow_elastic,
        via=via,
        eff_now=eff_now,
        is_group=True,
        patch_group_id=patch_group_id,
        custom_notices=custom_notices,
        allow_unknown_workload=allow_unknown_workload,
    )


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
    self_workload_percent: int | None = None,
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
    if self_workload_percent is not None and not 0 <= self_workload_percent <= 100:
        raise PatchInvalid("Current workload percent must be between 0 and 100")
    eff_now = _utc(now) if now is not None else utc_now()
    idx, prs, gmap, patches, emps = _lock_pending_scope(principal, session, patch_id)
    pr, patch = prs[idx], patches[idx]
    goal = gmap[pr.goal_id] if pr.goal_id is not None else None
    if any(uid == r.proposed_by_user_id for r in prs):
        raise cp.SelfApprovalForbidden()
    prop, plan, existing, done, approvers = _approval_state(
        session, principal.org_id, goal, pr, patch, eff_now, group_idx=idx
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
    _fail_if_expired_group(principal, session, prs, via, eff_now)
    SC_R = cp.ApprovalRole.SELF_CONSENT
    if dec == AD.APPROVED and self_workload_percent is not None:
        if principal.employee_id is None or not any(
            r.approval_role == SC_R and r.subject_employee_id == principal.employee_id
            for r in matched
        ):
            raise cp.CollabForbidden("仅本人确认邀请时可补充本人当前忙闲")
        from app.domains.capacity.workload_weeks import set_week

        wk_added: dict[date, int] = {}
        for op in patch.ops:
            if isinstance(op, sc.UpsertCommitment) and op.commitment.person_id == str(
                principal.employee_id
            ):
                for wk in sc.iter_weeks(
                    op.commitment.start_date, op.commitment.end_date
                ) or (sc.week_start(op.commitment.start_date),):
                    wk_added[wk] = (
                        wk_added.get(wk, 0) + op.commitment.allocation_percent
                    )
        if wk_added:
            known = set(
                session.exec(
                    select(col(capm.CapacityWeek.week_start)).where(
                        capm.CapacityWeek.org_id == oid,
                        capm.CapacityWeek.employee_id == principal.employee_id,
                        col(capm.CapacityWeek.week_start).in_(sorted(wk_added)),
                    )
                ).all()
            )
            unk_wks = sorted(set(wk_added) - known)
            if unk_wks:
                el_ok = any(extract_allow_elastic(r.ops) for r in prs)
                g_chk = _load_graph_multi(
                    session,
                    oid,
                    list(gmap),
                    eff_now,
                    holds=True,
                    excl_ids={r.id for r in prs},
                )
                person = g_chk.person(str(principal.employee_id))
                av = (
                    {w.week_start: w for w in person.weekly_availability}
                    if person
                    else {}
                )
                cmts = (
                    g_chk.all_commitments(str(principal.employee_id)) if person else ()
                )
                for wk in unk_wks:
                    wa = av.get(wk)
                    cap_lim = (
                        wa.effective_elastic_cap()
                        if (wa and el_ok)
                        else 100
                        if el_ok
                        else (wa.effective_regular_cap() if wa else 70)
                    )
                    ext = wa.external_committed_percent if wa else 0
                    we = wk + timedelta(days=6)
                    ex_cmt = sum(
                        c.allocation_percent
                        for c in cmts
                        if c.start_date <= we and c.end_date >= wk
                    )
                    if self_workload_percent + ext + ex_cmt + wk_added[wk] > cap_lim:
                        raise PatchValidationFailed(
                            tr(
                                "填报当前忙闲后总负荷将超过上限，请先核对或选择调整时间"
                            ),
                            codes=("over_capacity",),
                        )
                for wk in unk_wks:
                    set_week(
                        principal,
                        session,
                        principal.employee_id,
                        self_workload_percent,
                        wk,
                    )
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
    grp_rej = dec == AD.REJECTED and pr.patch_group_id is not None
    self_decl = dec == AD.REJECTED and any(r.approval_role == SC_R for r in to_rec)
    actor = Principal.system_worker(oid) if (self_decl or grp_rej) else principal
    out_dec = "not_reached" if (self_decl or grp_rej) else dec.value
    det: dict[str, JsonValue] = {
        "goal_id": str(gid_opt) if gid_opt else None,
        "via": via,
    }
    if pr.patch_group_id is not None:
        det["patch_group_id"] = str(pr.patch_group_id)
    _audit(actor, session, "collab.patch_decided", pr.id, {**det, "decision": out_dec})
    if dec == AD.REJECTED:
        _fail_group_patches(
            actor, session, prs, [r.goal_id for r in prs], out_dec, via, now=eff_now
        )
        return pr
    still_needed = {
        u
        for req in plan.required_approvals
        if _rk(req) not in done
        for u in (req.eligible_user_ids | req.delegated_user_ids)
        if u != pr.proposed_by_user_id
    }
    _close_patch_inbox_items(session, oid, [pr.id], eff_now, keep_user_ids=still_needed)
    if not _all_done(plan, done):
        return pr
    all_app = dict(approvers)
    for m_idx, (m_pr, m_pt) in enumerate(zip(prs, patches, strict=True)):
        if m_idx == idx:
            continue
        m_g = gmap[m_pr.goal_id] if m_pr.goal_id is not None else None
        _, m_pl, _, m_done, m_ap = _approval_state(
            session, oid, m_g, m_pr, m_pt, eff_now, group_idx=m_idx
        )
        if not (m_pl.can_direct_commit or _all_done(m_pl, m_done)):
            return pr
        all_app.update(m_ap)
    actors = [prop, *(ap for k, ap in all_app.items() if k != prop.user_id)]
    return _commit_group_locked(
        principal,
        session,
        prs,
        gmap,
        patches,
        emps,
        actors,
        any(extract_allow_elastic(r.ops) for r in prs),
        via,
        eff_now,
        target_idx=idx,
        allow_unknown_workload=all(extract_allow_unknown_workload(r.ops) for r in prs),
    )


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
    idx, prs, gmap, patches, emps = _lock_pending_scope(principal, session, patch_id)
    oid, all_app, auth_uids, incomplete = (
        principal.org_id,
        dict[UUID, Principal](),
        set[UUID](),
        False,
    )
    prop: Principal | None = None
    for m_idx, (m_pr, m_pt) in enumerate(zip(prs, patches, strict=True)):
        m_g = gmap[m_pr.goal_id] if m_pr.goal_id is not None else None
        m_prop, m_pl, _, m_done, m_ap = _approval_state(
            session, oid, m_g, m_pr, m_pt, eff_now, group_idx=m_idx
        )
        prop = prop or m_prop
        auth_uids.add(m_pr.proposed_by_user_id)
        if not m_pl.can_direct_commit:
            auth_uids.update(m_ap)
            incomplete = incomplete or not _all_done(m_pl, m_done)
        all_app.update(m_ap)
    assert prop is not None
    if uid not in auth_uids:
        raise cp.CollabForbidden("Not authorized to commit this collaboration patch")
    if incomplete:
        raise PatchConflict("Required collaboration patch approvals are incomplete")
    _fail_if_expired_group(principal, session, prs, via, eff_now)
    actors = [prop, *(ap for k, ap in all_app.items() if k != prop.user_id)]
    return _commit_group_locked(
        principal,
        session,
        prs,
        gmap,
        patches,
        emps,
        actors,
        any(extract_allow_elastic(r.ops) for r in prs),
        via,
        eff_now,
        target_idx=idx,
        allow_unknown_workload=all(extract_allow_unknown_workload(r.ops) for r in prs),
    )


def is_commitment_reduction_or_shortening(
    old_pct: int,
    old_start: date,
    old_end: date,
    new_pct: int,
    new_start: date,
    new_end: date,
) -> bool:
    """Return True iff allocation/window only shrinks without increasing load or duration."""
    return (
        new_pct <= old_pct
        and new_start >= old_start
        and new_end <= old_end
        and (new_pct < old_pct or new_start > old_start or new_end < old_end)
    )


def apply_active_plan_changes(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    ops_spec: Mapping[str, Any],
    *,
    expected_revision: int | None = None,
    via: str = "web",
    now: datetime | None = None,
) -> tuple[cm.CollabGoal, list[cm.CollabPatch], list[UUID]]:
    """Apply confirmed active-plan changes: direct+notice on shrink, CollabPatch on expand/new."""
    uid = _require_web_user(
        principal, via, "Collaboration mutations are only allowed via web"
    )
    eff_now = _utc(now) if now is not None else utc_now()
    oid, CG, CW, CC = (
        principal.org_id,
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabCommitment,
    )
    goal = _lock_opt(session, CG, oid, goal_id)
    if goal is None:
        raise CollabNotFound()
    if goal.status != cm.GoalStatus.ACTIVE:
        raise PatchConflict("仅进行中计划支持此变更路径")
    if expected_revision is not None and goal.revision != expected_revision:
        raise HTTPException(409, tr("计划已被更新，请刷新后重试"))
    can_edit = (
        principal.is_org_admin
        or goal.owner_user_id == uid
        or manages_department(principal, goal.context_department_id)
    )
    if not can_edit and principal.managed_department_ids:
        owner_emp = session.exec(
            select(om.Employee)
            .join(
                om.OrgMembership,
                (col(om.OrgMembership.org_id) == om.Employee.org_id)
                & (col(om.OrgMembership.employee_id) == om.Employee.id),
            )
            .where(
                om.OrgMembership.org_id == oid,
                om.OrgMembership.user_id == goal.owner_user_id,
            )
        ).first()
        can_edit = owner_emp is not None and manages_department(
            principal, owner_emp.department_id
        )
    if not can_edit:
        raise cp.CollabForbidden("无权修改该进行中计划")
    works = {
        w.id: w
        for w in session.exec(
            select(CW).where(CW.org_id == oid, CW.goal_id == goal_id).with_for_update()
        ).all()
    }
    cmts = {
        c.id: c
        for c in session.exec(
            select(CC)
            .where(
                CC.org_id == oid,
                CC.goal_id == goal_id,
                CC.status == cm.CommitmentStatus.ACTIVE,
            )
            .with_for_update()
        ).all()
    }
    cmts_by_w: dict[UUID, list[cm.CollabCommitment]] = {}
    for c in cmts.values():
        cmts_by_w.setdefault(c.work_id, []).append(c)

    def _d(v: Any, fb: date) -> date:
        return (
            v
            if isinstance(v, date) and not isinstance(v, datetime)
            else (date.fromisoformat(v) if isinstance(v, str) and len(v) == 10 else fb)
        )

    def _adj(ops: tuple[Any, ...], msg: tuple[str, str]) -> None:
        patches.append(
            propose_patch(
                principal,
                session,
                goal.id,
                sc.GraphPatch(ops=ops, note=goal.title),
                allow_elastic=True,
                kind=cm.PatchKind.ADJUST,
                via=via,
                now=eff_now,
                custom_notice=msg,
                allow_unknown_workload=True,
            )
        )

    notices: dict[UUID, tuple[str, str]] = {}
    patches: list[cm.CollabPatch] = []
    direct_dirty, shifted_wids = False, set[UUID]()
    raw_st_upds = [
        st for st in (ops_spec.get("stage_updates") or ()) if isinstance(st, Mapping)
    ]
    raw_wk_upds = [
        wu for wu in (ops_spec.get("work_updates") or ()) if isinstance(wu, Mapping)
    ]
    parsed_wk_upds: list[tuple[Mapping[str, Any], cm.CollabWork, date, date]] = []
    defer_shift = False
    for wu in raw_wk_upds:
        if (wid_raw := wu.get("id")) and (
            wr := works.get(UUID(str(wid_raw)))
        ) is not None:
            ns, ne = (
                _d(wu.get("window_start"), wr.window_start),
                _d(wu.get("window_end"), wr.window_end),
            )
            if ne < ns:
                raise HTTPException(422, tr("结束日期不能早于开始日期"))
            parsed_wk_upds.append((wu, wr, ns, ne))
            if cmts_by_w.get(wr.id) and (ns < wr.window_start or ne > wr.window_end):
                defer_shift = True

    shift_ops: list[sc.ShiftWorkWindow] = []
    if (
        not defer_shift
        and isinstance(raw_te := ops_spec.get("target_end"), str)
        and (te := _d(raw_te, goal.target_end)) >= goal.target_start
        and te != goal.target_end
    ):
        goal.target_end, direct_dirty = te, True
    for st in raw_st_upds:
        if (sid_raw := st.get("id")) and (
            sr := works.get(UUID(str(sid_raw)))
        ) is not None:
            ns, ne = (
                _d(st.get("window_start"), sr.window_start),
                _d(st.get("window_end"), sr.window_end),
            )
            if ne < ns:
                raise HTTPException(422, tr("结束日期不能早于开始日期"))
            if st.get("title"):
                sr.title = str(st["title"]).strip() or sr.title
                direct_dirty = True
            if st.get("stage_goal") is not None:
                sr.stage_goal = str(st["stage_goal"])
                direct_dirty = True
            if (ns, ne) != (sr.window_start, sr.window_end):
                d_s, d_e = (ns - sr.window_start).days, (ne - sr.window_end).days
                if defer_shift and d_s == d_e and d_s != 0:
                    shift_ops.append(
                        sc.ShiftWorkWindow(str(sr.id), d_s, shift_commitments=False)
                    )
                elif not defer_shift:
                    sr.window_start, sr.window_end, goal.target_end, direct_dirty = (
                        ns,
                        ne,
                        max(goal.target_end, ne),
                        True,
                    )
            session.add(sr)
    for wu, wr, ns, ne in parsed_wk_upds:
        w_cmts = cmts_by_w.get(wr.id, [])
        if wu.get("title"):
            wr.title, direct_dirty = str(wu["title"]).strip() or wr.title, True
        if (ns, ne) != (wr.window_start, wr.window_end):
            is_expand = ns < wr.window_start or ne > wr.window_end
            d_s, d_e = (ns - wr.window_start).days, (ne - wr.window_end).days
            if (w_cmts and is_expand) or (defer_shift and d_s == d_e and d_s != 0):
                delta = d_e or d_s
                shift_ops.append(
                    sc.ShiftWorkWindow(str(wr.id), delta, shift_commitments=True)
                )
                shifted_wids.add(wr.id)
            else:
                wr.window_start, wr.window_end, direct_dirty = ns, ne, True
                for c in w_cmts:
                    c.start_date, c.end_date = (
                        max(c.start_date, ns),
                        min(c.end_date, ne),
                    )
                    if c.end_date < c.start_date:
                        c.start_date, c.end_date = ns, ne
                    session.add(c)
                    notices[c.employee_id] = bilingual(
                        "「{title}」中的「{work}」周期已缩短为 {sd} → {ed}。",
                        title=goal.title,
                        work=wr.title,
                        sd=c.start_date.isoformat(),
                        ed=c.end_date.isoformat(),
                    )
        session.add(wr)
    if shift_ops:
        _adj(
            tuple(shift_ops),
            bilingual(
                "「{title}」有排期调整，请确认新时间。",
                title=goal.title,
            ),
        )
    for cu in ops_spec.get("commitment_updates") or ():
        if not isinstance(cu, Mapping) or not (cid_raw := cu.get("commitment_id")):
            continue
        if (cr := cmts.get(UUID(str(cid_raw)))) is None or cr.work_id in shifted_wids:
            continue
        npct = (
            int(cu["allocation_percent"])
            if cu.get("allocation_percent") is not None
            else cr.allocation_percent
        )
        ns, ne = (
            _d(cu.get("start_date"), cr.start_date),
            _d(cu.get("end_date"), cr.end_date),
        )
        if not (1 <= npct <= 100) or ne < ns:
            raise HTTPException(422, tr("工作投入或日期范围无效"))
        if (npct, ns, ne) == (cr.allocation_percent, cr.start_date, cr.end_date):
            continue
        wt = works[cr.work_id].title if cr.work_id in works else goal.title
        if is_commitment_reduction_or_shortening(
            cr.allocation_percent, cr.start_date, cr.end_date, npct, ns, ne
        ):
            old_pct = cr.allocation_percent
            cr.allocation_percent, cr.start_date, cr.end_date, direct_dirty = (
                npct,
                ns,
                ne,
                True,
            )
            session.add(cr)
            _audit(
                principal,
                session,
                "collab.commitment_reduced",
                cr.id,
                {
                    "goal_id": str(goal.id),
                    "work_id": str(cr.work_id),
                    "old_percent": old_pct,
                    "new_percent": npct,
                },
            )
            notices[cr.employee_id] = bilingual(
                "「{title}」中你的「{work}」投入已调整为 {pct}%（{sd} → {ed}），无需重新审批。",
                title=goal.title,
                work=wt,
                pct=npct,
                sd=ns.isoformat(),
                ed=ne.isoformat(),
            )
        else:
            _adj(
                (
                    sc.UpsertCommitment(
                        sc.CommitmentEdge(
                            str(cr.id),
                            str(cr.employee_id),
                            str(cr.work_id),
                            npct,
                            ns,
                            ne,
                            cr.role_in_work,
                        )
                    ),
                ),
                bilingual(
                    "「{title}」中的「{work}」需要你重新确认投入或时间。",
                    title=goal.title,
                    work=wt,
                ),
            )
    for nw in ops_spec.get("add_works") or ():
        if isinstance(nw, Mapping):
            wid = UUID(str(nw.get("id") or uuid4()))
            wr = CW(
                id=wid,
                org_id=oid,
                goal_id=goal.id,
                parent_work_id=UUID(str(nw["parent_work_id"]))
                if nw.get("parent_work_id")
                else None,
                title=str(nw.get("title") or "新工作"),
                deliverable="",
                window_start=_d(nw.get("window_start"), goal.target_start),
                window_end=_d(nw.get("window_end"), goal.target_end),
                allocation_percent=int(nw.get("allocation_percent") or 20),
                status=cm.WorkStatus.OPEN,
            )
            session.add(wr)
            works[wid], direct_dirty = wr, True
    session.flush()
    for cid_raw in ops_spec.get("cancel_commitment_ids") or ():
        if (cr := cmts.get(UUID(str(cid_raw)))) is not None:
            cr.status, cr.closed_at, direct_dirty = (
                cm.CommitmentStatus.CANCELLED,
                eff_now,
                True,
            )
            session.add(cr)
            notices[cr.employee_id] = bilingual(
                "你已从「{title}」中的「{work}」移除安排。",
                title=goal.title,
                work=works[cr.work_id].title if cr.work_id in works else goal.title,
            )
    add_c = [
        ac
        for ac in (ops_spec.get("add_commitments") or ())
        if isinstance(ac, Mapping) and ac.get("work_id") and ac.get("employee_id")
    ]
    eids = set(notices) | {UUID(str(ac["employee_id"])) for ac in add_c}
    enames = (
        dict(
            session.exec(
                select(om.Employee.id, om.Employee.display_name).where(
                    om.Employee.org_id == oid, col(om.Employee.id).in_(eids)
                )
            ).all()
        )
        if eids
        else {}
    )
    for ac in add_c:
        wid, eid = UUID(str(ac["work_id"])), UUID(str(ac["employee_id"]))
        if (wr := works.get(wid)) is None:
            continue
        pct = int(ac.get("allocation_percent") or wr.allocation_percent or 20)
        sd, ed = (
            _d(ac.get("start_date"), wr.window_start),
            _d(ac.get("end_date"), wr.window_end),
        )
        _adj(
            (
                sc.UpsertCommitment(
                    sc.CommitmentEdge(
                        str(uuid4()),
                        str(eid),
                        str(wid),
                        pct,
                        sd,
                        ed,
                        str(ac.get("role_in_work") or "execution"),
                    )
                ),
            ),
            bilingual(
                "「{title}」邀请你加入「{work}」，请在收件箱确认。",
                title=goal.title,
                work=wr.title,
            ),
        )
        for ex_c in cmts_by_w.get(wid, ()):
            if ex_c.employee_id != eid and ex_c.status == cm.CommitmentStatus.ACTIVE:
                notices.setdefault(
                    ex_c.employee_id,
                    bilingual(
                        "「{title}」中的「{work}」已邀请 {name} 加入协助。",
                        title=goal.title,
                        work=wr.title,
                        name=enames.get(eid, tr("成员")),
                    ),
                )
    notified_users: list[UUID] = []
    if notices:
        u_by_emp = cp._load_emp_users(session, oid, sorted(notices))
        for eid, (m_zh, m_en) in sorted(notices.items(), key=lambda kv: str(kv[0])):
            if (ruid := u_by_emp.get(eid)) is not None and ruid != uid:
                add_item(
                    session,
                    InboxItem(
                        org_id=oid,
                        recipient_user_id=ruid,
                        kind=InboxKind.CAPACITY,
                        target_type=InboxTargetType.CAPACITY_PLANS,
                        target_id=goal.id,
                        message=m_zh,
                        message_en=m_en,
                    ),
                )
                notified_users.append(ruid)
    if direct_dirty:
        goal.revision += 1
        session.add(goal)
    session.flush()
    return goal, patches, notified_users


def withdraw_patch(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Withdraw a pending collaboration patch (or group) and release 72h holds."""
    uid = _require_web_user(principal, via, "System accounts cannot withdraw patches")
    eff_now = _utc(now) if now is not None else utc_now()
    idx, prs, _, _, _ = _lock_pending_scope(principal, session, patch_id)
    if any(uid != r.proposed_by_user_id for r in prs) and not principal.is_org_admin:
        raise cp.CollabForbidden(
            "Only the proposer or an org admin can withdraw this patch"
        )
    _fail_if_expired_group(principal, session, prs, via, eff_now)
    for r in sorted(prs, key=lambda x: x.id):
        r.status, r.fail_reason, r.hold_expires_at = (
            cm.PatchStatus.WITHDRAWN,
            None,
            None,
        )
        session.add(r)
        det: dict[str, JsonValue] = {
            "goal_id": str(r.goal_id) if r.goal_id else None,
            "via": via,
        }
        if r.patch_group_id is not None:
            det["patch_group_id"] = str(r.patch_group_id)
        _audit(principal, session, "collab.patch_withdrawn", r.id, det)
    _close_patch_inbox_items(session, principal.org_id, [r.id for r in prs], eff_now)
    session.flush()
    return prs[idx]
