from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import JsonValue
from sqlmodel import Session, col, func, select

from app.authz.deps import get_org_principal
from app.authz.policies import employee_scope_clause
from app.authz.principal import Principal
from app.domains.base import utc_now
from app.domains.capability import models as capm
from app.domains.capacity import calendar
from app.domains.capacity.common import (
    CapacityForbidden,
    CapacityNotFound,
    employee,
    open_jira_task_counts,
    require_enabled,
    user_names,
)
from app.domains.capacity.models import (
    ApprovalMode,
    CapacityRequestStatus,
    CapacitySetting,
    CapacityUnavailability,
    CapacityWeek,
    CapacityWorkloadRequest,
    VisibilityMode,
)
from app.domains.capacity.schemas import (
    LastConfirmed,
    MyWorkload,
    RedactedDepartmentSummary,
    WorkloadAssignmentSegment,
    WorkloadHoldSegment,
    WorkloadList,
    WorkloadPublic,
    WorkloadRequestPublic,
    WorkloadUnavailabilitySegment,
)
from app.domains.collab import models as cm
from app.domains.collab.graph_store import _puuid, load_pending_holds
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    OrgMembership,
)
from app.domains.review.routing import can_review, review_participants
from app.i18n import tr
from app.models import User

AVAILABLE_BELOW = 80


def department_hierarchy(
    departments: Sequence[Department],
) -> dict[UUID, tuple[Department, list[str]]]:
    by_id = {d.id: d for d in departments}
    out: dict[UUID, tuple[Department, list[str]]] = {}
    for dept in departments:
        path, seen = list[str](), set[UUID]()
        cur: Department | None = dept
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            path.append(cur.name)
            cur = (
                by_id.get(cur.parent_department_id)
                if cur.parent_department_id
                else None
            )
        out[dept.id] = (dept, list(reversed(path)))
    return out


def build_redacted_department_summaries(
    session: Session,
    org_id: UUID,
    hidden_employees: Sequence[Employee],
    dept_hier: Mapping[UUID, tuple[Department, list[str]]],
    *,
    from_week: date | None = None,
    now: datetime | None = None,
) -> list[RedactedDepartmentSummary]:
    by_dept: dict[UUID, list[Employee]] = defaultdict(list)
    for emp in hidden_employees:
        if emp.department_id is not None and emp.department_id in dept_hier:
            by_dept[emp.department_id].append(emp)
    if not by_dept:
        return []
    lmap = calendar.loads(
        session,
        org_id,
        [e.id for emps in by_dept.values() for e in emps],
        from_week or calendar.this_week(session, org_id),
        1,
        now=now or utc_now(),
    )
    sr = session.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == org_id)
    ).one_or_none()
    rcap = sr.default_allocation_cap_percent if sr else 70
    needs_manager = (sr.approval_mode if sr else ApprovalMode.MANAGER_ROUTED) != (
        ApprovalMode.DIRECT_CONSENT
    )
    out: list[RedactedDepartmentSummary] = []
    for did, demps in sorted(
        by_dept.items(), key=lambda kv: (dept_hier[kv[0]][1], str(kv[0]))
    ):
        dept, path = dept_hier[did]
        tots = [
            wks[0].other_percent + wks[0].platform_percent
            for emp in demps
            if (wks := lmap.get(emp.id))
            and wks[0].status == "confirmed"
            and wks[0].other_percent is not None
        ]
        borrowable = sum(
            1
            for emp in demps
            if (wks := lmap.get(emp.id))
            and wks[0].status == "confirmed"
            and wks[0].other_percent is not None
            and wks[0].other_percent + wks[0].platform_percent
            < min(wks[0].capacity_percent, rcap)
        )
        safe = len(tots) >= 2
        out.append(
            RedactedDepartmentSummary(
                department_id=dept.id,
                department_name=dept.name,
                department_path=list(path),
                employee_count=len(demps),
                load_min_percent=min(tots) if safe else None,
                load_max_percent=max(tots) if safe else None,
                available_borrow_count=borrowable if safe else 0,
                manager_approval_required=needs_manager,
            )
        )
    return out


@dataclass
class WorkloadSegments:
    assignments: list[WorkloadAssignmentSegment] = field(default_factory=list)
    holds: list[WorkloadHoldSegment] = field(default_factory=list)
    unavailabilities: list[WorkloadUnavailabilitySegment] = field(default_factory=list)


def _can_view_goal_segment(
    principal: Principal,
    vis: VisibilityMode,
    subject: Employee,
    owner_user_id: UUID,
    dept_id: UUID | None,
) -> bool:
    if (
        vis == VisibilityMode.OPEN
        or principal.is_org_admin
        or principal.employee_id == subject.id
        or (principal.user_id is not None and principal.user_id == owner_user_id)
    ):
        return True
    return dept_id is not None and dept_id in principal.managed_department_ids


def _cap_label(
    reqs: Sequence[Mapping[str, JsonValue]] | None,
    role: str,
    names: Mapping[str, str],
) -> str:
    keys = [
        str(r["key"])
        for r in (reqs or ())
        if isinstance(r, Mapping) and isinstance(r.get("key"), str)
    ]
    return " / ".join(dict.fromkeys(names.get(k, k) for k in keys)) if keys else role


def _seg_title(goal_title: str, work_title: str, fallback: str) -> str:
    gt, wt = goal_title.strip(), work_title.strip()
    return (
        (wt if gt == wt else f"{gt} · {wt}") if (gt and wt) else (wt or gt or fallback)
    )


def _patch_work_meta(
    ops: Sequence[Mapping[str, JsonValue]],
) -> dict[str, tuple[str, list[dict[str, JsonValue]]]]:
    meta: dict[str, tuple[str, list[dict[str, JsonValue]]]] = {}
    for op in ops:
        k = str(op.get("op") or op.get("kind") or op.get("type") or "").lower()
        items: Sequence[Any] = ()
        if k in {"add_work", "addwork"}:
            items = [op.get("work") if isinstance(op.get("work"), Mapping) else op]
        elif k in {"split_work", "splitwork"} and isinstance(
            ws := op.get("new_works") or op.get("works"), list
        ):
            items = ws
        elif k in {"merge_works", "mergeworks"}:
            items = [op.get("merged_work") or op.get("work")]
        for raw in items:
            if not isinstance(raw, Mapping):
                continue
            wid = raw.get("work_id") or raw.get("id")
            if isinstance(wid, str) and wid:
                t = raw.get("title")
                reqs = raw.get("required_capabilities")
                meta[wid] = (
                    t.strip() if isinstance(t, str) else "",
                    [r for r in reqs if isinstance(r, dict)]
                    if isinstance(reqs, list)
                    else [],
                )
    return meta


def workload_segments(
    session: Session,
    principal: Principal,
    employees_by_id: dict[UUID, Employee],
    start: date,
    end: date,
    *,
    now: datetime | None = None,
) -> dict[UUID, WorkloadSegments]:
    ids = list(employees_by_id)
    if not ids:
        return {}
    org_id = principal.org_id
    segments: dict[UUID, WorkloadSegments] = defaultdict(WorkloadSegments)
    for interval in session.exec(
        select(CapacityUnavailability)
        .where(
            CapacityUnavailability.org_id == org_id,
            col(CapacityUnavailability.employee_id).in_(ids),
            CapacityUnavailability.end_date >= start,
            CapacityUnavailability.start_date < end,
        )
        .order_by(
            col(CapacityUnavailability.start_date), col(CapacityUnavailability.id)
        )
    ):
        segments[interval.employee_id].unavailabilities.append(
            WorkloadUnavailabilitySegment.model_validate(interval, from_attributes=True)
        )
    if end <= start:
        return segments

    CC, CG, CW = cm.CollabCommitment, cm.CollabGoal, cm.CollabWork
    eff_now = now if now is not None else utc_now()
    q_c = select(CC).where(
        CC.org_id == org_id,
        col(CC.employee_id).in_(ids),
        CC.status == cm.CommitmentStatus.ACTIVE,
        CC.end_date >= start,
        CC.start_date < end,
    )
    commitments = list(session.exec(q_c.order_by(col(CC.start_date), col(CC.id))).all())
    raw_holds = load_pending_holds(
        session,
        org_id,
        valid_employee_ids=ids,
        window_start=start,
        window_end=end - timedelta(days=1),
        now=eff_now,
    )
    holds = [
        e for e in raw_holds if e.edge.start_date < end and e.edge.end_date >= start
    ]
    if not commitments and not holds:
        return segments

    def _q(m: Any, *w: Any) -> list[Any]:
        return list(session.exec(select(m).where(m.org_id == org_id, *w)).all())

    sr = session.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == org_id)
    ).one_or_none()
    vis = VisibilityMode(sr.visibility_mode) if sr else VisibilityMode.DEPARTMENT_SCOPED
    gids = sorted(
        {c.goal_id for c in commitments}
        | {e.patch.goal_id for e in holds if e.patch.goal_id}
    )
    goals: dict[UUID, cm.CollabGoal] = (
        {g.id: g for g in _q(CG, col(CG.id).in_(gids))} if gids else {}
    )
    wids = sorted(
        {c.work_id for c in commitments}
        | {hw for e in holds if (hw := _puuid(e.edge.work_id))}
    )
    works: dict[UUID, cm.CollabWork] = (
        {w.id: w for w in _q(CW, col(CW.id).in_(wids))} if wids else {}
    )
    depts = {d.id: d.name for d in _q(Department)}
    ouids = sorted(
        {g.owner_user_id for g in goals.values()}
        | {e.patch.proposed_by_user_id for e in holds if e.patch.goal_id is None}
    )
    OM, EM = OrgMembership, Employee
    q_u = (
        select(OM.user_id, EM.department_id)
        .join(EM, (col(EM.org_id) == OM.org_id) & (col(EM.id) == OM.employee_id))
        .where(OM.org_id == org_id, col(OM.user_id).in_(ouids))
    )
    udepts = dict(session.exec(q_u).all()) if ouids else {}
    CS, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
    svs = sorted(_q(CS), key=lambda x: x.version, reverse=True)
    sid = next(
        (s.id for s in svs if s.status == capm.SchemaStatus.ACTIVE),
        svs[0].id if svs else None,
    )
    caps = {d.key: d.name for d in _q(CD, CD.schema_version_id == sid)} if sid else {}
    fb_dept, fb_hold = tr("协作项目"), tr("协作方案")

    def _meta(
        owner_uid: UUID, raw_dept: UUID | None, subject: Employee
    ) -> tuple[bool, str] | None:
        ed_id = raw_dept if raw_dept is not None else udepts.get(owner_uid)
        if not _can_view_goal_segment(principal, vis, subject, owner_uid, ed_id):
            return None
        return ed_id is not None and ed_id != subject.department_id, (
            depts.get(ed_id) or fb_dept
        ) if ed_id else fb_dept

    for c in commitments:
        s, g, w = (
            employees_by_id.get(c.employee_id),
            goals.get(c.goal_id),
            works.get(c.work_id),
        )
        if s is None or g is None or w is None:
            continue
        if (m := _meta(g.owner_user_id, g.context_department_id, s)) is None:
            continue
        seg = WorkloadAssignmentSegment(
            id=c.id,
            demand_id=c.work_id,
            title=_seg_title(g.title, w.title, c.role_in_work),
            capability_name=_cap_label(w.required_capabilities, c.role_in_work, caps),
            requesting_department_name=m[1],
            kind="borrow" if m[0] else "committed",
            allocation_percent=c.allocation_percent,
            start_date=c.start_date,
            due_date=c.end_date,
            legacy_start=False,
        )
        segments[c.employee_id].assignments.append(seg)

    pw_meta = {e.patch.id: _patch_work_meta(e.patch.ops) for e in holds}
    for entry in holds:
        p, e = entry.patch, entry.edge
        eid = _puuid(e.person_id)
        s = employees_by_id.get(eid) if eid is not None else None
        if p.hold_expires_at is None or s is None or eid is None:
            continue
        g = goals.get(p.goal_id) if p.goal_id is not None else None
        ng = p.new_goal_payload if g is None else None
        if g is not None:
            gt, ouid, r_dept = g.title, g.owner_user_id, g.context_department_id
        elif isinstance(ng, Mapping):
            rt = ng.get("title")
            gt, ouid, r_dept = (
                rt if isinstance(rt, str) else "",
                p.proposed_by_user_id,
                _puuid(ng.get("context_department_id")),
            )
        else:
            continue
        if (m := _meta(ouid, r_dept, s)) is None:
            continue
        wu = _puuid(e.work_id)
        w = works.get(wu) if wu is not None else None
        wt, req_c = (
            (w.title, w.required_capabilities)
            if w
            else pw_meta.get(p.id, {}).get(e.work_id, ("", []))
        )
        did = (
            wu
            or p.goal_id
            or uuid5(NAMESPACE_URL, f"orgpace-hold-work:{p.id}:{e.work_id}")
        )
        seg_h = WorkloadHoldSegment(
            proposal_id=p.id,
            demand_id=did,
            title=_seg_title(gt, wt, fb_hold),
            capability_name=_cap_label(req_c, e.role_in_work, caps),
            requesting_department_name=m[1],
            is_borrow=m[0],
            allocation_percent=e.allocation_percent,
            start_date=e.start_date,
            end_date=e.end_date,
            expires_at=p.hold_expires_at,
        )
        segments[eid].holds.append(seg_h)
    for item in segments.values():
        item.holds.sort(key=lambda h: (h.start_date, h.expires_at, h.proposal_id))
    return segments


def views(
    principal: Principal,
    session: Session,
    employees: list[Employee],
    from_week: date | None = None,
    weeks: int = 8,
    *,
    include_segments: bool = False,
) -> list[WorkloadPublic]:
    ids = [e.id for e in employees]
    org_id = principal.org_id
    eff_now = utc_now()
    current = calendar.this_week(session, org_id)
    start = from_week or current
    weekly = calendar.loads(session, org_id, ids, start, weeks, now=eff_now)
    segments = (
        workload_segments(
            session,
            principal,
            {e.id: e for e in employees},
            start,
            start + timedelta(weeks=weeks),
            now=eff_now,
        )
        if include_segments
        else {}
    )
    pending = {
        r.employee_id: r
        for r in session.exec(
            select(CapacityWorkloadRequest).where(
                CapacityWorkloadRequest.org_id == org_id,
                col(CapacityWorkloadRequest.employee_id).in_(ids),
                CapacityWorkloadRequest.status == CapacityRequestStatus.PENDING,
            )
        ).all()
    }
    current_loads = (
        weekly
        if start == current
        else calendar.loads(session, org_id, ids, current, 1, now=eff_now)
    )
    cutoff = eff_now - timedelta(days=calendar.FRESH_DAYS)
    latest = {
        record.employee_id: record
        for record in session.exec(
            select(CapacityWeek)
            .where(
                CapacityWeek.org_id == org_id,
                col(CapacityWeek.employee_id).in_(ids),
                CapacityWeek.confirmed_at >= cutoff,
            )
            .distinct(col(CapacityWeek.employee_id))
            .order_by(
                col(CapacityWeek.employee_id), col(CapacityWeek.week_start).desc()
            )
        ).all()
    }
    jira = open_jira_task_counts(session, org_id, ids)
    all_depts = list(
        session.exec(select(Department).where(Department.org_id == org_id)).all()
    )
    dept_hier = department_hierarchy(all_depts)
    result = []
    empty_segments = WorkloadSegments()
    for e in employees:
        request = pending.get(e.id)
        load = current_loads[e.id][0]
        base, platform = load.other_percent, load.platform_percent
        last = latest.get(e.id)
        total = None if base is None else base + platform
        intervals = segments.get(e.id, empty_segments)
        dept_info = dept_hier.get(e.department_id) if e.department_id else None
        result.append(
            WorkloadPublic(
                employee_id=e.id,
                employee_name=e.display_name,
                department_id=e.department_id,
                department_name=dept_info[0].name if dept_info else None,
                parent_department_id=dept_info[0].parent_department_id
                if dept_info
                else None,
                department_path=list(dept_info[1]) if dept_info else [],
                jira_task_count=jira.get(e.id),
                base_percent=base,
                platform_percent=platform,
                confirmed_percent=total,
                band="unconfirmed"
                if load.status != "confirmed" or total is None
                else "available"
                if total < load.capacity_percent * AVAILABLE_BELOW // 100
                else "overloaded"
                if total > load.capacity_percent
                else "full",
                weeks=weekly[e.id],
                assignments=intervals.assignments,
                holds=intervals.holds,
                unavailabilities=intervals.unavailabilities,
                correction_pending={
                    w.week_start: request is not None
                    and (request.start_week or current)
                    <= w.week_start
                    <= (request.end_week or current)
                    for w in weekly[e.id]
                },
                last_confirmed=LastConfirmed(
                    percent=last.other_percent,
                    week_start=last.week_start,
                    confirmed_at=last.confirmed_at,
                )
                if last
                else None,
            )
        )
    return result


def workload_reviewers(
    principal: Principal, session: Session, employee_id: UUID
) -> list[User]:
    managers, delegates = review_participants(session, principal.org_id, employee_id)
    recipients = set(managers) | delegates
    if not recipients:
        return []
    users = session.exec(
        select(User)
        .join(OrgMembership, col(OrgMembership.user_id) == User.id)
        .where(
            OrgMembership.org_id == principal.org_id,
            col(User.id).in_(recipients),
            User.is_active,
        )
        .order_by(col(User.id))
    ).all()
    return [
        user
        for user in users
        if user.id != principal.user_id
        and can_review(
            session,
            get_org_principal(principal.org_id, user, session),
            employee_id,
        )
        is not None
    ]


def workload_reviewer_names(
    principal: Principal, session: Session, users: list[User]
) -> list[str]:
    return list(
        user_names(session, principal.org_id, {user.id for user in users}).values()
    )


def get_my_workload(
    principal: Principal,
    session: Session,
    from_week: date | None = None,
    weeks: int = 8,
) -> MyWorkload:
    require_enabled(principal, session)
    subject = employee(principal, session, principal.employee_id)
    requests = session.exec(
        select(CapacityWorkloadRequest)
        .where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            CapacityWorkloadRequest.employee_id == subject.id,
        )
        .order_by(
            col(CapacityWorkloadRequest.created_at).desc(),
            col(CapacityWorkloadRequest.id),
        )
    ).all()
    return MyWorkload(
        **views(principal, session, [subject], from_week, weeks, include_segments=True)[
            0
        ].model_dump(),
        requests=[WorkloadRequestPublic.model_validate(r) for r in requests],
        reviewer_names=workload_reviewer_names(
            principal, session, workload_reviewers(principal, session, subject.id)
        ),
    )


def list_workloads(
    principal: Principal,
    session: Session,
    department_id: UUID | None = None,
    from_week: date | None = None,
    weeks: int = 8,
    *,
    employee_name: str | None = None,
) -> WorkloadList:
    require_enabled(principal, session)
    if not principal.is_org_admin and not principal.managed_department_ids:
        raise CapacityForbidden()
    query = (
        select(Employee)
        .outerjoin(
            Department,
            (col(Department.org_id) == Employee.org_id)
            & (col(Department.id) == Employee.department_id),
        )
        .where(
            employee_scope_clause(principal),
            Employee.employment_status == EmploymentStatus.ACTIVE,
        )
    )
    if department_id is not None:
        if (
            not principal.is_org_admin
            and department_id not in principal.managed_department_ids
        ):
            raise CapacityNotFound()
        query = query.where(Employee.department_id == department_id)
    if employee_name is not None:
        query = query.where(
            func.lower(Employee.display_name) == func.lower(employee_name)
        )
    rows = list(
        session.exec(
            query.order_by(
                col(Department.name), col(Employee.display_name), col(Employee.id)
            )
        ).all()
    )
    data = views(principal, session, rows, from_week, weeks, include_segments=True)
    redacted: list[RedactedDepartmentSummary] = []
    if not principal.is_org_admin and department_id is None and employee_name is None:
        sr = session.exec(
            select(CapacitySetting).where(CapacitySetting.org_id == principal.org_id)
        ).one_or_none()
        vis = (
            VisibilityMode(sr.visibility_mode)
            if sr
            else VisibilityMode.DEPARTMENT_SCOPED
        )
        if vis == VisibilityMode.DEPARTMENT_SCOPED:
            vis_ids = {e.id for e in rows}
            hidden = [
                e
                for e in session.exec(
                    select(Employee).where(
                        Employee.org_id == principal.org_id,
                        Employee.employment_status == EmploymentStatus.ACTIVE,
                        col(Employee.department_id).is_not(None),
                    )
                ).all()
                if e.id not in vis_ids
                and e.department_id not in principal.managed_department_ids
            ]
            if hidden:
                depts = list(
                    session.exec(
                        select(Department).where(Department.org_id == principal.org_id)
                    ).all()
                )
                redacted = build_redacted_department_summaries(
                    session,
                    principal.org_id,
                    hidden,
                    department_hierarchy(depts),
                    from_week=from_week,
                )
    return WorkloadList(
        data=data, count=len(data), redacted_department_summaries=redacted
    )
