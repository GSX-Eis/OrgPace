"""Read-only redacted preview and 72h hold expiration for CommitGate."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID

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
    """Raised when a GraphPatch fails apply or validation checks."""

    def __init__(
        self, detail: str = "协作补丁未通过约束校验", *, codes: tuple[str, ...] = ()
    ) -> None:
        super().__init__(detail={"message": detail, "codes": list(codes)})
        self.codes = codes


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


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
    db: Session, oid: UUID, gid: UUID, patch: sc.GraphPatch, before: sc.WorldGraph
) -> None:
    """Block patching or referencing persisted/held objects belonging to other goals."""
    wids, cids, raw_cids, rids = set[UUID](), set[UUID](), set[str](), set[UUID]()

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
        raw_cids.add(c.commitment_id)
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
            raw_cids.add(op.commitment_id)
            _add(op.commitment_id, cids)

    holds = {c.commitment_id for c in before.all_commitments()}
    if raw_cids & (holds - {c.commitment_id for c in before.commitments}):
        raise PatchInvalid("Cannot modify commitment belonging to another goal")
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
    for f in findings:
        pid, d = _opt_uuid(f.person_id), {k: cast(JsonValue, v) for k, v in f.details}
        vis = pid is None or _can_view_emp(p, mode, emps.get(pid), gp)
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


def preview_patch(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    patch: sc.GraphPatch,
    *,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    now: datetime | None = None,
) -> PatchPreview:
    """Pure read-only simulation of a GraphPatch with VisibilityPolicy redaction."""
    CG, VP, AP = cm.CollabGoal, cp.VisibilityPolicy, cp.ApprovalPolicy
    goal = session.exec(
        select(CG).where(CG.org_id == principal.org_id, CG.id == goal_id)
    ).one_or_none()
    if goal is None:
        raise CollabNotFound()
    encode_patch(patch)
    validate_patch_scope(goal_id, patch)
    eff_now = _utc(now) if now is not None else utc_now()
    vis_mode, app_mode = _load_modes(session, principal.org_id)
    before = _load_live(session, principal.org_id, goal_id, eff_now)
    _validate_patch_object_ownership(session, principal.org_id, goal_id, patch, before)
    try:
        after = sc.apply_patch(before, patch)
        plan = AP.resolve_required_approvals(
            session,
            org_id=principal.org_id,
            mode=app_mode,
            proposer=principal,
            goal_owner_user_id=goal.owner_user_id,
            goal_window=(goal.target_start, goal.target_end),
            graph=before,
            patch=patch,
        )
    except (sc.PatchError, ValueError) as exc:
        raise PatchValidationFailed(str(exc), codes=("patch_apply_failed",)) from exc

    report = sc.validate(after, allow_elastic=allow_elastic)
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
    return PatchPreview(
        goal_id=goal_id,
        verdict=feas.conclusion or "withheld",
        is_feasible=report.is_feasible and not feas.withheld,
        hard_findings=hard,
        soft_risks=soft,
        feasibility=feas,
        expected_approvals=exp,
        can_direct_commit=plan.can_direct_commit,
        graph_fingerprint=graph_store.compute_graph_fingerprint(before),
    )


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
            details={"goal_id": str(row.goal_id), "fail_reason": "expired"},
            flush=False,
        )
    if rows:
        session.flush()
    return len(rows)


def _lock_emps(db: Session, oid: UUID, eids: set[UUID]) -> dict[UUID, om.Employee]:
    out: dict[UUID, om.Employee] = {}
    for eid in sorted(eids):
        q = select(om.Employee).where(om.Employee.org_id == oid, om.Employee.id == eid)
        r = db.exec(
            q.with_for_update().execution_options(populate_existing=True)
        ).one_or_none()
        if r is not None:
            out[eid] = r
    return out


def _audit(
    p: Principal, db: Session, act: str, pid: UUID, d: dict[str, JsonValue]
) -> None:
    aid = str(p.user_id) if p.user_id is not None else None
    record_audit(
        db,
        org_id=p.org_id,
        actor_type=p.actor_type,
        actor_id=aid,
        action=act,
        target_type="collab_patch",
        target_id=str(pid),
        details=d,
    )


def _fail_patch(
    p: Principal, db: Session, gid: UUID, pr: cm.CollabPatch, reason: str, via: str
) -> None:
    pr.status, pr.fail_reason = cm.PatchStatus.FAILED, reason
    db.add(pr)
    _audit(
        p,
        db,
        "collab.patch_failed",
        pr.id,
        {"goal_id": str(gid), "fail_reason": reason, "via": via},
    )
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
    goal: cm.CollabGoal,
    prop: Principal,
    g: sc.WorldGraph,
    patch: sc.GraphPatch,
) -> cp.ApprovalPlan:
    _, am = _load_modes(db, oid)
    return cp.ApprovalPolicy.resolve_required_approvals(
        db,
        org_id=oid,
        mode=am,
        proposer=prop,
        goal_owner_user_id=goal.owner_user_id,
        goal_window=(goal.target_start, goal.target_end),
        graph=g,
        patch=patch,
    )


def _load_live(
    db: Session, oid: UUID, gid: UUID, now: datetime, excl: UUID | None = None
) -> sc.WorldGraph:
    return graph_store.load_world_graph(
        db,
        oid,
        goal_ids=(gid,),
        include_pending_holds=True,
        exclude_patch_id=excl,
        now=now,
    )


def _lock_one[T](db: Session, model: type[T], oid: UUID, rid: UUID) -> T:
    m = cast(Any, model)
    q = select(m).where(m.org_id == oid, m.id == rid)
    return cast(
        T, db.exec(q.with_for_update().execution_options(populate_existing=True)).one()
    )


def _lock_ctx(
    p: Principal, db: Session, pid: UUID, via: str, now: datetime
) -> tuple[cm.CollabGoal, cm.CollabPatch, sc.GraphPatch, dict[UUID, om.Employee]]:
    CG, CP = cm.CollabGoal, cm.CollabPatch
    meta = db.exec(
        select(CP.id, CP.goal_id).where(CP.org_id == p.org_id, CP.id == pid)
    ).one_or_none()
    if meta is None:
        raise CollabNotFound()
    goal = _lock_one(db, CG, p.org_id, meta[1])
    pr = _lock_one(db, CP, p.org_id, pid)
    patch = decode_patch(pr.ops)
    validate_patch_scope(goal.id, patch)
    emps = _lock_emps(
        db, p.org_id, patch_apply.collect_touched_employee_ids(db, p.org_id, patch)
    )
    if pr.status != cm.PatchStatus.PENDING:
        raise PatchConflict("Collaboration patch has already been processed")
    if pr.hold_expires_at is not None and _utc(pr.hold_expires_at) <= now:
        _fail_patch(p, db, goal.id, pr, "expired", via)
        raise PatchConflict("Collaboration patch hold has expired")
    return goal, pr, patch, emps


def _commit_actors(
    db: Session,
    oid: UUID,
    pr: cm.CollabPatch,
    actor: Principal,
    proposer: Principal | None = None,
) -> list[Principal]:
    CA = cm.CollabPatchApproval
    prop = proposer or (
        actor
        if actor.user_id == pr.proposed_by_user_id
        else _user_p(db, oid, pr.proposed_by_user_id)
    )
    actors, seen = [prop], {prop.user_id}
    if actor.user_id is not None and actor.user_id not in seen:
        actors.append(actor)
        seen.add(actor.user_id)
    q = select(CA.approver_user_id).where(
        CA.org_id == oid,
        CA.patch_id == pr.id,
        CA.decision == cm.ApprovalDecision.APPROVED,
    )
    for uid in db.exec(q).all():
        if uid not in seen:
            actors.append(_user_p(db, oid, uid))
            seen.add(uid)
    return actors


def _commit_locked(
    p: Principal,
    db: Session,
    goal: cm.CollabGoal,
    pr: cm.CollabPatch,
    patch: sc.GraphPatch,
    emps: dict[UUID, om.Employee],
    actors: Sequence[Principal],
    *,
    allow_elastic: bool,
    via: str,
    now: datetime,
) -> cm.CollabPatch:
    live_b = _load_live(db, p.org_id, goal.id, now, pr.id)
    codes: tuple[str, ...] = ()
    msg = ""
    try:
        with db.begin_nested() as sp:
            _validate_patch_object_ownership(db, p.org_id, goal.id, patch, live_b)
            patch_apply.apply_patch_to_db(db, p.org_id, goal, pr, patch, now)
            live_a = sc.apply_patch(live_b, patch)
            report = sc.validate(live_a, allow_elastic=allow_elastic)
            if not report.is_feasible:
                codes = tuple(dict.fromkeys(f.code for f in report.hard_findings))
                msg = report.hard_findings[0].message
                sp.rollback()
            else:
                patch_apply.confirm_manager_forecasts(
                    db, p.org_id, goal, pr, live_b, live_a, patch, actors, emps, via
                )
                goal.revision += 1
                pr.status, pr.fail_reason, pr.committed_at = (
                    cm.PatchStatus.COMMITTED,
                    None,
                    now,
                )
                db.add_all([goal, pr])
                _audit(
                    p,
                    db,
                    "collab.patch_committed",
                    pr.id,
                    {
                        "goal_id": str(goal.id),
                        "goal_revision": goal.revision,
                        "via": via,
                    },
                )
                db.flush()
                return pr
    except PatchInvalid as exc:
        codes, msg = ("patch_invalid",), str(exc.detail)
    except sc.PatchError as exc:
        codes, msg = ("patch_error",), str(exc)
    except IntegrityError as exc:
        codes, msg = ("integrity_error",), str(exc)
    _fail_patch(
        p, db, goal.id, pr, ",".join(codes) if codes else "validation_failed", via
    )
    raise PatchValidationFailed(
        msg or "Collaboration patch validation failed", codes=codes
    )


def propose_patch(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    patch: sc.GraphPatch,
    *,
    allow_elastic: bool = False,
    kind: cm.PatchKind | str = cm.PatchKind.PROPOSE,
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Propose a GraphPatch with deterministic locks, 72h hold, or direct commit."""
    if principal.actor_type != ActorKind.USER or principal.user_id is None:
        raise cp.CollabForbidden("System accounts cannot propose collaboration patches")
    if not patch.ops:
        raise PatchInvalid("Patch ops must not be empty")
    ops = encode_patch(patch)
    validate_patch_scope(goal_id, patch)
    try:
        pk = cm.PatchKind(kind)
    except ValueError as exc:
        raise PatchInvalid("Invalid collaboration patch kind") from exc
    eff_now, CG = _utc(now) if now is not None else utc_now(), cm.CollabGoal
    goal = session.exec(
        select(CG)
        .where(CG.org_id == principal.org_id, CG.id == goal_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if goal is None:
        raise CollabNotFound()
    eids = patch_apply.collect_touched_employee_ids(session, principal.org_id, patch)
    emps = _lock_emps(session, principal.org_id, eids)
    expire_patches(session, org_id=principal.org_id, now=eff_now)
    before = _load_live(session, principal.org_id, goal_id, eff_now)
    _validate_patch_object_ownership(session, principal.org_id, goal_id, patch, before)
    try:
        after = sc.apply_patch(before, patch)
        plan = _resolve_plan(session, principal.org_id, goal, principal, before, patch)
    except (sc.PatchError, ValueError) as exc:
        raise PatchValidationFailed(str(exc), codes=("patch_apply_failed",)) from exc
    report = sc.validate(after, allow_elastic=allow_elastic)
    if not report.is_feasible:
        raise PatchValidationFailed(
            report.hard_findings[0].message,
            codes=tuple(dict.fromkeys(f.code for f in report.hard_findings)),
        )
    pr = cm.CollabPatch(
        org_id=principal.org_id,
        goal_id=goal.id,
        kind=pk,
        status=cm.PatchStatus.PENDING,
        ops=ops,
        proposed_by_user_id=principal.user_id,
        hold_expires_at=eff_now + HOLD_DURATION,
        base_revision=goal.revision,
    )
    session.add(pr)
    session.flush()
    _audit(
        principal,
        session,
        "collab.patch_proposed",
        pr.id,
        {"goal_id": str(goal.id), "via": via},
    )
    if plan.can_direct_commit:
        return _commit_locked(
            principal,
            session,
            goal,
            pr,
            patch,
            emps,
            (principal,),
            allow_elastic=allow_elastic,
            via=via,
            now=eff_now,
        )
    return pr


def decide_patch(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    decision: cm.ApprovalDecision | str,
    reason: str | None = None,
    allow_elastic: bool = False,
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Record an approval or rejection under deterministic locks; reject releases holds."""
    if principal.actor_type != ActorKind.USER or principal.user_id is None:
        raise cp.CollabForbidden("系统账号不可执行人工审批")
    try:
        dec = cm.ApprovalDecision(decision)
    except ValueError as exc:
        raise PatchInvalid("Invalid approval decision") from exc
    eff_now, CA = _utc(now) if now is not None else utc_now(), cm.CollabPatchApproval
    goal, pr, patch, emps = _lock_ctx(principal, session, patch_id, via, eff_now)
    if principal.user_id == pr.proposed_by_user_id:
        raise cp.SelfApprovalForbidden()
    proposer = _user_p(session, principal.org_id, pr.proposed_by_user_id)
    before = _load_live(session, principal.org_id, goal.id, eff_now, pr.id)
    plan = _resolve_plan(session, principal.org_id, goal, proposer, before, patch)
    existing = list(
        session.exec(
            select(CA).where(CA.org_id == principal.org_id, CA.patch_id == pr.id)
        ).all()
    )
    done = {
        (a.approval_role.value, a.subject_employee_id)
        for a in existing
        if a.decision == cm.ApprovalDecision.APPROVED
    }
    matched, self_err = [], None
    for req in plan.required_approvals:
        if (req.approval_role.value, req.subject_employee_id) in done:
            continue
        try:
            cp.ApprovalPolicy.verify_approver(
                session,
                principal,
                req,
                org_id=principal.org_id,
                proposed_by_user_id=pr.proposed_by_user_id,
            )
            matched.append(req)
        except cp.SelfApprovalForbidden as exc:
            self_err = exc
        except cp.CollabForbidden:
            continue
    if not matched:
        if self_err is not None:
            raise self_err
        if any(a.approver_user_id == principal.user_id for a in existing):
            raise PatchConflict("Approver has already decided this patch")
        raise cp.CollabForbidden("无权执行此协作操作")

    to_record = (
        sorted(matched, key=lambda r: r.approval_role != cp.ApprovalRole.SELF_CONSENT)[
            :1
        ]
        if dec == cm.ApprovalDecision.REJECTED
        else matched
    )
    for req in to_record:
        session.add(
            CA(
                org_id=principal.org_id,
                patch_id=pr.id,
                approver_user_id=principal.user_id,
                subject_employee_id=req.subject_employee_id,
                approval_role=cm.ApprovalRole(req.approval_role.value),
                decision=dec,
                reason=reason,
                via=via,
            )
        )
        done.add((req.approval_role.value, req.subject_employee_id))
    session.flush()
    _audit(
        principal,
        session,
        "collab.patch_decided",
        pr.id,
        {"goal_id": str(goal.id), "decision": dec.value, "via": via},
    )
    if dec == cm.ApprovalDecision.REJECTED:
        _fail_patch(principal, session, goal.id, pr, "rejected", via)
        return pr
    if not all(
        (r.approval_role.value, r.subject_employee_id) in done
        for r in plan.required_approvals
    ):
        return pr
    actors = _commit_actors(session, principal.org_id, pr, principal, proposer)
    return _commit_locked(
        principal,
        session,
        goal,
        pr,
        patch,
        emps,
        actors,
        allow_elastic=allow_elastic,
        via=via,
        now=eff_now,
    )


def commit_patch(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    allow_elastic: bool = False,
    via: str = "web",
    now: datetime | None = None,
) -> cm.CollabPatch:
    """Lock, reload WorldGraph, validate, confirm forecasts, and commit atomically."""
    eff_now = _utc(now) if now is not None else utc_now()
    goal, pr, patch, emps = _lock_ctx(principal, session, patch_id, via, eff_now)
    actors = _commit_actors(session, principal.org_id, pr, principal)
    return _commit_locked(
        principal,
        session,
        goal,
        pr,
        patch,
        emps,
        actors,
        allow_elastic=allow_elastic,
        via=via,
        now=eff_now,
    )
