"""On-demand read-only Schedule and Workload output projections."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import graph_store
from app.domains.collab import policy as cp
from app.domains.evidence import models as em
from app.domains.org import models as om

REDACTED_PERSON_ID = "redacted"


@dataclass(frozen=True, slots=True)
class ScheduleOutput:
    visibility_mode: cp.VisibilityMode
    has_redacted_cross_department: bool = False
    total_person_weeks: int | None = None
    total_allocated_percent_weeks: int | None = None
    person_names: dict[str, str] = field(default_factory=dict)
    goal_titles: dict[str, str] = field(default_factory=dict)
    work_titles: dict[str, str] = field(default_factory=dict)
    goals: tuple[sc.GoalSchedule, ...] = ()


@dataclass(frozen=True, slots=True)
class CapabilityBottleneckOut:
    capability_key: str
    demand_percent_weeks: int
    available_regular_percent_weeks: int | None = None
    shortage_percent_weeks: int | None = None
    is_bottleneck: bool | None = None
    withheld: bool = False


@dataclass(frozen=True, slots=True)
class IdleCapabilitySummaryOut:
    capability_key: str
    withheld: bool = False
    has_idle_capacity: bool | None = None
    total_free_regular_percent_weeks: int | None = None


@dataclass(frozen=True, slots=True)
class WorkloadOutput:
    visibility_mode: cp.VisibilityMode
    has_redacted_cross_department: bool = False
    total_committed_work_percent_weeks: int | None = None
    total_platform_load_percent_weeks: int | None = None
    person_names: dict[str, str] = field(default_factory=dict)
    person_weeks: tuple[sc.PersonWeekLoad, ...] = ()
    person_summaries: tuple[sc.PersonWorkloadSummary, ...] = ()
    capability_bottlenecks: tuple[CapabilityBottleneckOut, ...] = ()
    idle_capabilities: tuple[IdleCapabilitySummaryOut, ...] = ()
    visible_idle_people: tuple[sc.IdleCapabilityPerson, ...] = ()


def _opt_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _setup(
    p: Principal, db: Session, org_id: UUID | None, with_src: bool
) -> tuple[cp.VisibilityMode, dict[UUID, om.Employee], dict[UUID, set[str]]]:
    if org_id is not None and org_id != p.org_id:
        raise cp.CollabForbidden("跨租户访问被拒绝")
    require_enabled(p, db)
    CS, E, EV = CapacitySetting, om.Employee, em.Evidence
    row = db.exec(select(CS).where(CS.org_id == p.org_id)).one_or_none()
    vis = (
        cp.VisibilityMode(row.visibility_mode)
        if row
        else cp.VisibilityMode.DEPARTMENT_SCOPED
    )
    emps = {e.id: e for e in db.exec(select(E).where(E.org_id == p.org_id)).all()}
    srcs: dict[UUID, set[str]] = defaultdict(set)
    if with_src and emps:
        q = select(EV.subject_employee_id, EV.source).where(
            EV.org_id == p.org_id,
            EV.status == em.EvidenceStatus.ACTIVE,
            EV.source != em.ASSIGNMENT_FEEDBACK_SOURCE,
        )
        for eid, src in db.exec(q.distinct()).all():
            if clean := src.strip():
                srcs[eid].add(clean)
    return vis, emps, srcs


def _can_view(
    p: Principal, m: cp.VisibilityMode, e: om.Employee | None, gp: bool
) -> bool:
    if e is None:
        return False
    return cp.VisibilityPolicy.can_view_person_detail(
        p,
        mode=m,
        employee_org_id=e.org_id,
        employee_id=e.id,
        employee_department_id=e.department_id,
        is_authorized_global_planner=gp,
    )


def _vis(
    raw: str,
    p: Principal,
    m: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
) -> tuple[UUID, om.Employee] | None:
    pid = _opt_uuid(raw)
    e = emps.get(pid) if pid is not None else None
    return (pid, e) if (pid and e and _can_view(p, m, e, gp)) else None


def _prepare(
    p: Principal,
    db: Session,
    gids: Collection[UUID] | None,
    pids: Collection[UUID] | None,
    ws: date | None,
    we: date | None,
    el: bool,
    gp: bool,
    org_id: UUID | None,
    *,
    with_src: bool = False,
    now: datetime | None = None,
) -> tuple[
    cp.VisibilityMode,
    dict[UUID, om.Employee],
    dict[UUID, set[str]],
    sc.WorldGraph,
    sc.ProjectionScope,
]:
    if ws is not None and we is not None and we < ws:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    vis, emps, srcs = _setup(p, db, org_id, with_src)
    gt = tuple(gids) if gids is not None else None
    g = graph_store.load_world_graph(db, p.org_id, goal_ids=gt, now=now)
    # Filter person_ids upfront so callers cannot probe invisible employees via totals.
    gf = frozenset(str(x) for x in gids) if gids is not None else None
    pf = (
        frozenset(str(x) for x in pids if _can_view(p, vis, emps.get(x), gp))
        if pids is not None
        else None
    )
    return vis, emps, srcs, g, sc.ProjectionScope(gf, pf, ws, we, el)


def _k_ok(hidden: Sequence[UUID], srcs: Mapping[UUID, set[str]]) -> bool:
    d = set(hidden)
    sourced = {e for e in d if srcs.get(e)}
    all_s = {s for e in d for s in srcs.get(e, ())}
    return len(d) >= 2 and len(sourced) >= 2 and len(all_s) >= 2


def get_schedule_output(
    principal: Principal,
    session: Session,
    *,
    goal_ids: Collection[UUID] | None = None,
    person_ids: Collection[UUID] | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> ScheduleOutput:
    """Return VisibilityPolicy-redacted Schedule projection from WorldGraph."""
    gp = is_authorized_global_planner
    args = (goal_ids, person_ids, window_start, window_end, allow_elastic, gp, org_id)
    vis, emps, _, g, scope = _prepare(principal, session, *args, now=now)
    proj = sc.project_schedule(g, scope)
    redacted, names, goals_out = False, {}, []
    for gs in proj.goals:
        works_out = []
        for ws in gs.works:
            p_out, roles = [], set()
            for wp in ws.people:
                if hit := _vis(wp.person_id, principal, vis, emps, gp):
                    names[wp.person_id] = hit[1].display_name
                    p_out.append(wp)
                else:
                    redacted = True
                    # Deduplicate redacted role placeholders so headcount is not leaked.
                    if wp.role_in_work not in roles:
                        roles.add(wp.role_in_work)
                        p_out.append(
                            sc.WorkPersonSchedule(
                                REDACTED_PERSON_ID, wp.role_in_work, ()
                            )
                        )
            works_out.append(replace(ws, people=tuple(p_out)))
        goals_out.append(replace(gs, works=tuple(works_out)))
    gt = {x.goal_id: x.title for x in g.goals}
    wt = {w.work_id: w.title for w in g.works}
    tpw = None if redacted else proj.total_person_weeks
    tap = None if redacted else proj.total_allocated_percent_weeks
    return ScheduleOutput(vis, redacted, tpw, tap, names, gt, wt, tuple(goals_out))


def get_workload_output(
    principal: Principal,
    session: Session,
    *,
    goal_ids: Collection[UUID] | None = None,
    person_ids: Collection[UUID] | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> WorkloadOutput:
    """Return VisibilityPolicy-redacted Workload projection and k-anonymous summaries."""
    gp = is_authorized_global_planner
    args = (goal_ids, person_ids, window_start, window_end, allow_elastic, gp, org_id)
    vis, emps, srcs, g, scope = _prepare(
        principal, session, *args, with_src=True, now=now
    )
    proj = sc.project_workload(g, scope)
    vis_pids, names, redacted = set(), {}, False
    for p in g.people:
        if hit := _vis(p.person_id, principal, vis, emps, gp):
            vis_pids.add(p.person_id)
            names[p.person_id] = hit[1].display_name
        elif scope.person_ids is None or p.person_id in scope.person_ids:
            redacted = True

    holders: dict[str, list[UUID]] = defaultdict(list)
    for p in g.people:
        ok_p = scope.person_ids is None or p.person_id in scope.person_ids
        if p.active and ok_p and (pid := _opt_uuid(p.person_id)):
            for c in p.capabilities:
                if c.status != "unverified":
                    holders[c.key].append(pid)

    scoped, bns = vis == cp.VisibilityMode.DEPARTMENT_SCOPED, []
    for bn in proj.capability_bottlenecks:
        hd = [e for e in holders.get(bn.capability_key, ()) if str(e) not in vis_pids]
        wh = scoped and bool(hd) and not _k_ok(hd, srcs)
        redacted = redacted or (scoped and bool(hd))
        vals = (
            (None, None, None)
            if wh
            else (
                bn.available_regular_percent_weeks,
                bn.shortage_percent_weeks,
                bn.is_bottleneck,
            )
        )
        bns.append(
            CapabilityBottleneckOut(
                bn.capability_key,
                bn.demand_percent_weeks,
                vals[0],
                vals[1],
                vals[2],
                wh,
            )
        )

    idle_by_cap: dict[str, list[tuple[UUID, int]]] = defaultdict(list)
    vis_idle = []
    for ic in proj.idle_capabilities:
        if (pid := _opt_uuid(ic.person_id)) is None:
            continue
        for ck in ic.capability_keys:
            idle_by_cap[ck].append((pid, ic.total_free_regular_percent_weeks))
        if ic.person_id in vis_pids:
            vis_idle.append(ic)
        else:
            redacted = True

    idle_sums = []
    for ck, items in sorted(idle_by_cap.items()):
        hd = [p for p, _ in items if str(p) not in vis_pids]
        wh = scoped and bool(hd) and not _k_ok(hd, srcs)
        idle_sums.append(
            IdleCapabilitySummaryOut(
                ck, wh, None if wh else True, None if wh else sum(f for _, f in items)
            )
        )
    tc = None if redacted else proj.total_committed_work_percent_weeks
    tp = None if redacted else proj.total_platform_load_percent_weeks
    pws = tuple(r for r in proj.person_weeks if r.person_id in vis_pids)
    psums = tuple(s for s in proj.person_summaries if s.person_id in vis_pids)
    return WorkloadOutput(
        vis,
        redacted,
        tc,
        tp,
        names,
        pws,
        psums,
        tuple(bns),
        tuple(idle_sums),
        tuple(vis_idle),
    )
