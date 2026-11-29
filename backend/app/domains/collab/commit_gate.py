"""Read-only redacted preview and 72h hold expiration for CommitGate."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capacity import models as capm
from app.domains.collab import graph_store
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.collab.patch_codec import PatchInvalid as PatchInvalid
from app.domains.collab.patch_codec import encode_patch, validate_patch_scope
from app.domains.evidence import models as em
from app.domains.org.models import Employee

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


def _can_view(
    p: Principal,
    mode: cp.VisibilityMode,
    eid: UUID,
    emps: Mapping[UUID, Employee],
    gp: bool,
) -> bool:
    if (emp := emps.get(eid)) is None:
        return False
    return cp.VisibilityPolicy.can_view_person_detail(
        p,
        mode=mode,
        employee_org_id=emp.org_id,
        employee_id=eid,
        employee_department_id=emp.department_id,
        is_authorized_global_planner=gp,
    )


def _redact(
    findings: Sequence[sc.ValidationFinding],
    p: Principal,
    mode: cp.VisibilityMode,
    emps: Mapping[UUID, Employee],
    gp: bool,
) -> tuple[PreviewFinding, ...]:
    out: list[PreviewFinding] = []
    for f in findings:
        pid = _opt_uuid(f.person_id)
        d = {k: cast(JsonValue, v) for k, v in f.details}
        vis = pid is None or _can_view(p, mode, pid, emps, gp)
        if vis and isinstance(mraw := d.get("mentor_person_id"), str):
            mid = _opt_uuid(mraw)
            if mid is None or not _can_view(p, mode, mid, emps, gp):
                d.pop("mentor_person_id", None)
        out.append(
            PreviewFinding(
                code=f.code,
                severity=f.severity,
                message=f.message if vis else f.code,
                person_id=pid if vis else None,
                work_id=f.work_id,
                goal_id=f.goal_id,
                week_start=f.week_start,
                details=d
                if vis
                else {k: v for k, v in d.items() if k not in _PRIV_KEYS},
            )
        )
    return tuple(out)


def _load_emps_and_sources(
    db: Session,
    oid: UUID,
    touched: Sequence[UUID],
    findings: Sequence[sc.ValidationFinding],
) -> tuple[dict[UUID, Employee], dict[UUID, set[str]]]:
    extra = {u for f in findings if (u := _opt_uuid(f.person_id))}
    for f in findings:
        for k, v in f.details:
            if k == "mentor_person_id" and isinstance(v, str) and (u := _opt_uuid(v)):
                extra.add(u)
    all_eids = sorted(set(touched) | extra)
    emps = (
        {
            e.id: e
            for e in db.exec(
                select(Employee).where(
                    Employee.org_id == oid, col(Employee.id).in_(all_eids)
                )
            ).all()
        }
        if all_eids
        else {}
    )
    srcs: dict[UUID, set[str]] = {eid: set() for eid in touched}
    if touched:
        EV = em.Evidence
        q_ev = (
            select(EV.subject_employee_id, EV.source)
            .where(
                EV.org_id == oid,
                col(EV.subject_employee_id).in_(touched),
                EV.status == em.EvidenceStatus.ACTIVE,
                EV.source != em.ASSIGNMENT_FEEDBACK_SOURCE,
            )
            .distinct()
        )
        for eid, src in db.exec(q_ev).all():
            srcs[eid].add(src)
    return emps, srcs


def _weekly_loads(
    person_node: sc.PersonNode | None, after: sc.WorldGraph, eid: str
) -> tuple[tuple[date, int], ...]:
    if person_node is None:
        return ()
    cmts = after.all_commitments(eid)
    loads: list[tuple[date, int]] = []
    for wa in person_node.weekly_availability:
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
    CG = cm.CollabGoal
    goal = session.exec(
        select(CG).where(CG.org_id == principal.org_id, CG.id == goal_id)
    ).one_or_none()
    if goal is None:
        raise CollabNotFound()
    encode_patch(patch)
    validate_patch_scope(goal_id, patch)
    eff_now = _utc(now) if now is not None else utc_now()
    vis_mode, app_mode = _load_modes(session, principal.org_id)
    before = graph_store.load_world_graph(
        session,
        principal.org_id,
        goal_ids=(goal_id,),
        include_pending_holds=True,
        now=eff_now,
    )
    try:
        after = sc.apply_patch(before, patch)
        plan = cp.ApprovalPolicy.resolve_required_approvals(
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
    touched = sorted(plan.touched_employee_ids)
    emps, srcs = _load_emps_and_sources(
        session, principal.org_id, touched, (*report.hard_findings, *report.soft_risks)
    )
    cands = [
        cp.CandidatePersonInput(
            employee_id=eid,
            employee_org_id=principal.org_id,
            employee_department_id=emps[eid].department_id,
            display_name=emps[eid].display_name,
            matched_capabilities=tuple(
                c.key for c in person_node.capabilities if c.status != "unverified"
            )
            if (person_node := after.person(str(eid)))
            else (),
            weekly_loads=_weekly_loads(person_node, after, str(eid)),
            independent_sources=tuple(sorted(srcs[eid])),
        )
        for eid in touched
        if eid in emps
    ]
    phases = tuple(
        cp.SchedulePhase(
            start_date=w.window_start, end_date=w.window_end, label=w.title
        )
        for w in after.works
    )
    gp = is_authorized_global_planner
    feas = cp.VisibilityPolicy.project_feasibility_for_viewer(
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
    exp = tuple(
        PreviewApproval(
            approval_role=cm.ApprovalRole(r.approval_role.value),
            subject_employee_id=r.subject_employee_id if ok else None,
            eligible_user_ids=tuple(sorted(r.eligible_user_ids)) if ok else (),
        )
        for r in plan.required_approvals
        if (
            ok := r.subject_employee_id is None
            or _can_view(principal, vis_mode, r.subject_employee_id, emps, gp)
        )
        is not None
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
