"""On-demand read-only Schedule, Workload, Dependency, and Feasibility output projections."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.base import utc_now
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import graph_store, patch_codec
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.collab.commit_gate import CollabNotFound
from app.domains.org import models as om

REDACTED_PERSON_ID = "redacted"
REDACTED_WORK_ID = "redacted"


@dataclass(frozen=True, slots=True)
class ScheduleStageOut:
    id: str | None
    title: str
    window_start: date
    window_end: date
    status: Literal["completed", "in_progress", "stuck", "not_started"]


@dataclass(frozen=True, slots=True)
class ScheduleConflictAlertOut:
    person_id: str
    person_name: str
    week_start: date
    total_load_percent: int
    project_count: int
    target_goal_id: str | None = None
    target_goal_title: str | None = None
    target_work_id: str | None = None
    target_work_title: str | None = None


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
    goal_stages: dict[str, tuple[ScheduleStageOut, ...]] = field(default_factory=dict)
    conflict_alerts: tuple[ScheduleConflictAlertOut, ...] = ()


@dataclass(frozen=True, slots=True)
class CapabilityBottleneckOut:
    capability_key: str
    nominal_demand_percent_weeks: int
    demand_percent_weeks: int | None = None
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
class RedactedDepartmentSummaryOut:
    department_id: UUID
    department_name: str
    department_path: tuple[str, ...] = ()
    employee_count: int = 0
    load_min_percent: int | None = None
    load_max_percent: int | None = None
    available_borrow_count: int = 0
    manager_approval_required: bool = True


def _dept_hierarchy(
    depts: Sequence[om.Department],
) -> dict[UUID, tuple[om.Department, tuple[str, ...]]]:
    by_id = {d.id: d for d in depts}
    out: dict[UUID, tuple[om.Department, tuple[str, ...]]] = {}
    for d in depts:
        path, seen = list[str](), set[UUID]()
        cur: om.Department | None = d
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            path.append(cur.name)
            cur = (
                by_id.get(cur.parent_department_id)
                if cur.parent_department_id
                else None
            )
        out[d.id] = (d, tuple(reversed(path)))
    return out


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
    person_department_ids: dict[str, str] = field(default_factory=dict)
    person_department_paths: dict[str, tuple[str, ...]] = field(default_factory=dict)
    department_parents: dict[str, str | None] = field(default_factory=dict)
    redacted_department_summaries: tuple[RedactedDepartmentSummaryOut, ...] = ()


@dataclass(frozen=True, slots=True)
class ResourceConflictOut:
    work_a: str
    work_b: str
    person_id: str
    week_start: date
    combined_load_percent: int | None
    cap_percent: int | None
    overloaded: bool


@dataclass(frozen=True, slots=True)
class ResourceConflictChainOut:
    person_id: str
    week_start: date
    work_ids: tuple[str, ...]
    combined_load_percent: int | None
    cap_percent: int | None
    overloaded: bool


@dataclass(frozen=True, slots=True)
class ImpactDiffOut:
    work_impacts: tuple[sc.WorkImpact, ...]
    goal_impacts: tuple[sc.GoalImpact, ...]
    max_cascade_delay_days: int
    new_logic_blocking_chains: tuple[tuple[str, ...], ...]
    new_resource_conflict_chains: tuple[ResourceConflictChainOut, ...]
    new_overloaded_weeks: tuple[tuple[str, date], ...]
    inactive_assigned_works: tuple[tuple[str, str], ...]
    inverted_dependencies: tuple[str, ...]
    new_dependency_cycles: tuple[tuple[str, ...], ...] = ()
    new_insufficient_data_weeks: tuple[tuple[str, date], ...] = ()


@dataclass(frozen=True, slots=True)
class DependencyOutput:
    visibility_mode: cp.VisibilityMode
    has_redacted_cross_department: bool = False
    person_names: dict[str, str] = field(default_factory=dict)
    goal_titles: dict[str, str] = field(default_factory=dict)
    work_titles: dict[str, str] = field(default_factory=dict)
    work_dependencies: tuple[sc.RelationEdge, ...] = ()
    person_collaborations: tuple[sc.RelationEdge, ...] = ()
    resource_conflicts: tuple[ResourceConflictOut, ...] = ()
    logic_critical_path: tuple[str, ...] = ()
    logic_critical_path_days: int = 0
    resource_constrained_critical_path: tuple[str, ...] = ()
    resource_constrained_critical_path_days: int = 0
    has_cycle: bool = False
    diff_impact: ImpactDiffOut | None = None
    work_goal_ids: dict[str, str] = field(default_factory=dict)
    project_critical_paths: dict[str, tuple[str, ...]] = field(default_factory=dict)


class CapabilityRequirementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=200)
    minimum_level: str = Field(default="", max_length=200)
    required: StrictBool = True


class FeasibilityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_start: date
    window_end: date
    required_capabilities: list[CapabilityRequirementIn] = Field(
        default_factory=list, max_length=10
    )
    headcount: int = Field(default=1, strict=True, ge=1, le=50)
    allocation_percent: int = Field(
        default=sc.DEFAULT_WORK_ALLOCATION_PERCENT, strict=True, ge=1, le=100
    )
    allow_elastic: StrictBool = False
    label: str = Field(default="", max_length=200)


@dataclass(frozen=True, slots=True)
class CollabSchedulePhase:
    start_date: date
    end_date: date
    label: str = ""


@dataclass(frozen=True, slots=True)
class FeasibilityOutput:
    withheld: bool
    conclusion: str | None
    schedule_phases: tuple[CollabSchedulePhase, ...] = ()
    visible_people: tuple[cp.VisiblePersonDetail, ...] = ()
    matched_count: int | None = None
    has_redacted_cross_department: bool = False


def _opt_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _setup(
    p: Principal, db: Session
) -> tuple[cp.VisibilityMode, dict[UUID, om.Employee]]:
    require_enabled(p, db)
    CS, E = CapacitySetting, om.Employee
    row = db.exec(select(CS).where(CS.org_id == p.org_id)).one_or_none()
    vis = (
        cp.VisibilityMode(row.visibility_mode)
        if row
        else cp.VisibilityMode.DEPARTMENT_SCOPED
    )
    emps = {e.id: e for e in db.exec(select(E).where(E.org_id == p.org_id)).all()}
    return vis, emps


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
    exclude_patch_id: UUID | None = None,
    load_window: bool = False,
) -> tuple[
    cp.VisibilityMode,
    dict[UUID, om.Employee],
    dict[tuple[UUID, str], set[str]],
    sc.WorldGraph,
    sc.ProjectionScope,
]:
    # Enforce tenant guard before parameter validation (C6 contract).
    if org_id is not None and org_id != p.org_id:
        raise cp.CollabForbidden("跨租户访问被拒绝")
    if ws is not None and we is not None and we < ws:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    vis, emps = _setup(p, db)
    cap_srcs: dict[tuple[UUID, str], set[str]] = {}
    gt = tuple(gids) if gids is not None else None
    g = graph_store.load_world_graph(
        db,
        p.org_id,
        goal_ids=gt,
        window_start=ws if load_window else None,
        window_end=we if load_window else None,
        exclude_patch_id=exclude_patch_id,
        now=now,
        cap_sources_out=cap_srcs if with_src else None,
        include_draft_goals=False,
    )
    # Filter person_ids upfront so callers cannot probe invisible employees via totals.
    gf = frozenset(str(x) for x in gids) if gids is not None else None
    pf = (
        frozenset(str(x) for x in pids if _can_view(p, vis, emps.get(x), gp))
        if pids is not None
        else None
    )
    return vis, emps, cap_srcs, g, sc.ProjectionScope(gf, pf, ws, we, el)


def _k_ok(
    hidden: Sequence[UUID], ck: str, srcs: Mapping[tuple[UUID, str], set[str]]
) -> bool:
    d = set(hidden)
    sourced = {e for e in d if srcs.get((e, ck))}
    all_s = {s for e in d for s in srcs.get((e, ck), ())}
    return len(d) >= 2 and len(sourced) >= 2 and len(all_s) >= 2


def _schedule_stages_and_conflicts(
    principal: Principal,
    session: Session,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    g: sc.WorldGraph,
    goals_out: Sequence[sc.GoalSchedule],
    window_start: date | None,
    window_end: date | None,
    today: date,
    *,
    scope: sc.ProjectionScope | None = None,
    goal_ids: Collection[UUID] | None = None,
) -> tuple[
    dict[str, tuple[ScheduleStageOut, ...]], tuple[ScheduleConflictAlertOut, ...]
]:
    from app.domains.collab import queries

    oid = principal.org_id
    CG, CW, CR, CC = (
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabRelation,
        cm.CollabCommitment,
    )
    gids = [uid for gs in goals_out if (uid := _opt_uuid(gs.goal_id)) is not None]
    draft_q = select(CG).where(CG.org_id == oid, col(CG.status) == cm.GoalStatus.DRAFT)
    if goal_ids is not None:
        g_list = list(goal_ids)
        if not g_list:
            return {}, ()
        draft_q = draft_q.where(col(CG.id).in_(g_list))
    if window_start is not None:
        draft_q = draft_q.where(col(CG.target_end) >= window_start)
    if window_end is not None:
        draft_q = draft_q.where(col(CG.target_start) <= window_end)
    base_rows = (
        list(
            session.exec(select(CG).where(CG.org_id == oid, col(CG.id).in_(gids))).all()
        )
        if gids
        else []
    )
    draft_rows = list(session.exec(draft_q).all())
    merged: dict[UUID, cm.CollabGoal] = {r.id: r for r in base_rows}
    for r in draft_rows:
        merged.setdefault(r.id, r)
    g_rows = list(merged.values())
    if not g_rows:
        return {}, ()
    _, u_map = queries._people(session, oid)
    pub_drafts = graph_store.published_draft_goal_ids(
        session, oid, [r.id for r in g_rows if r.status == cm.GoalStatus.DRAFT]
    )
    scoped_rows = [
        r
        for r in g_rows
        if r.status != cm.GoalStatus.DRAFT
        or r.id in pub_drafts
        or gp
        or queries._can_access_draft_goal(principal, r, vis, emps, u_map)
    ]
    pb = queries._load_patch_bundle(
        session, oid, {r.id: r for r in scoped_rows}, utc_now(), viewer=principal
    )
    vis_goals = (
        queries._filter_plan_scope_goals(
            principal, session, scoped_rows, pub_drafts, emps, u_map, gp, pb
        )
        if principal.actor_type == ActorKind.USER and principal.user_id is not None
        else (scoped_rows if gp or principal.actor_type != ActorKind.USER else [])
    )
    vis_gids = [gr.id for gr in vis_goals]
    w_by_g: dict[UUID, list[cm.CollabWork]] = defaultdict(list)
    r_by_g: dict[UUID, list[cm.CollabRelation]] = defaultdict(list)
    c_by_g: dict[UUID, list[cm.CollabCommitment]] = defaultdict(list)
    if vis_gids:
        for w in session.exec(
            select(CW)
            .where(CW.org_id == oid, col(CW.goal_id).in_(vis_gids))
            .order_by(col(CW.sort_order), col(CW.window_start), col(CW.id))
        ).all():
            w_by_g[w.goal_id].append(w)
        for rel in session.exec(
            select(CR).where(CR.org_id == oid, col(CR.goal_id).in_(vis_gids))
        ).all():
            r_by_g[rel.goal_id].append(rel)
        for cmt in session.exec(
            select(CC).where(CC.org_id == oid, col(CC.goal_id).in_(vis_gids))
        ).all():
            c_by_g[cmt.goal_id].append(cmt)

    stages_map: dict[str, tuple[ScheduleStageOut, ...]] = {}
    vis_w_info: dict[str, tuple[cm.CollabGoal, cm.CollabWork, bool]] = {}
    for gr in vis_goals:
        ws, rs, cs = w_by_g[gr.id], r_by_g[gr.id], c_by_g[gr.id]
        st_out, w_meta, *_ = queries._active_progress(
            gr, ws, rs, cs, (), today, principal=principal, vis=vis, emps=emps, gp=gp
        )
        can_mgr = queries._can_edit_goal_target(
            principal, gr, vis, emps, u_map, published=gr.id in pub_drafts
        )
        for w in ws:
            if (
                not w.is_stage
                and w.status != cm.WorkStatus.CANCELLED
                and w_meta.get(w.id, {}).get("display_status") != "completed"
            ):
                vis_w_info[str(w.id)] = (gr, w, can_mgr)
        if st_out:
            stages_map[str(gr.id)] = tuple(
                ScheduleStageOut(
                    str(st.id) if st.id else None,
                    st.title,
                    st.window_start,
                    st.window_end,
                    "stuck"
                    if any(
                        w_meta.get(wid, {}).get("display_status") == "stuck"
                        for wid in st.work_ids
                    )
                    else st.status,
                )
                for st in st_out
            )
        else:
            fb: Literal["completed", "in_progress", "not_started"] = (
                "completed"
                if gr.status == cm.GoalStatus.COMPLETED
                else (
                    "in_progress"
                    if gr.status == cm.GoalStatus.ACTIVE
                    else "not_started"
                )
            )
            stages_map[str(gr.id)] = (
                ScheduleStageOut(None, gr.title, gr.target_start, gr.target_end, fb),
            )

    vis_pids = frozenset(
        str(eid) for eid, emp in emps.items() if _can_view(principal, vis, emp, gp)
    )
    eff_pids = (
        vis_pids & scope.person_ids
        if scope is not None and scope.person_ids is not None
        else vis_pids
    )
    if not eff_pids:
        return stages_map, ()
    w_goal_all = {w.work_id: w.goal_id for w in g.works}
    wk_s = window_start or today - timedelta(days=today.weekday())
    wk_e = window_end or wk_s + timedelta(days=34)
    wk_proj = sc.project_workload(
        g,
        sc.ProjectionScope(
            person_ids=eff_pids, window_start=wk_s, window_end=wk_e, allow_elastic=True
        ),
    )
    alerts, seen_p = [], set[str]()
    for pw in sorted(wk_proj.person_weeks, key=lambda x: (x.week_start, x.person_id)):
        if pw.person_id in seen_p or pw.is_insufficient_data:
            continue
        if (
            pw.total_load_percent < (pw.elastic_cap_percent or 100)
            and not pw.is_overloaded
        ):
            continue
        wids = [wid for wid, pct in pw.work_loads if pct > 0]
        if len({w_goal_all[wid] for wid in wids if wid in w_goal_all}) < 2:
            continue
        if (pid_u := _opt_uuid(pw.person_id)) is None or (
            emp := emps.get(pid_u)
        ) is None:
            continue
        seen_p.add(pw.person_id)
        hits = [vis_w_info[wid] for wid in wids if wid in vis_w_info]
        pick = next(
            (
                (gr, w)
                for gr, w, mgr in hits
                if mgr and gr.status == cm.GoalStatus.ACTIVE
            ),
            None,
        )
        alerts.append(
            ScheduleConflictAlertOut(
                person_id=pw.person_id,
                person_name=emp.display_name,
                week_start=pw.week_start,
                total_load_percent=pw.total_load_percent,
                project_count=len({gr.id for gr, _, _ in hits}),
                target_goal_id=str(pick[0].id) if pick else None,
                target_goal_title=pick[0].title if pick else None,
                target_work_id=str(pick[1].id) if pick else None,
                target_work_title=pick[1].title if pick else None,
            )
        )
        if len(alerts) >= 5:
            break
    return stages_map, tuple(alerts)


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
    eff_today = (now or utc_now()).date()
    goal_stages, conflict_alerts = _schedule_stages_and_conflicts(
        principal,
        session,
        vis,
        emps,
        gp,
        g,
        goals_out,
        window_start,
        window_end,
        eff_today,
        scope=scope,
        goal_ids=goal_ids,
    )
    return ScheduleOutput(
        vis,
        redacted,
        tpw,
        tap,
        names,
        gt,
        wt,
        tuple(goals_out),
        goal_stages,
        conflict_alerts,
    )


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
    vis, emps, cap_srcs, g, scope = _prepare(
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

    scoped, bns = vis == cp.VisibilityMode.DEPARTMENT_SCOPED, []
    for b in proj.capability_bottlenecks:
        ck = b.capability_key
        hd_dem = [s for s in b.demand_contributor_person_ids if s not in vis_pids]
        hd_elig = [s for s in b.supply_eligible_person_ids if s not in vis_pids]
        hd_sup = [
            e
            for s in b.supply_contributor_person_ids
            if s not in vis_pids and (e := _opt_uuid(s)) is not None
        ]
        # Commitments come from a single collab table without independent evidence.
        wh_dem = scoped and bool(hd_dem)
        wh_sup = scoped and bool(hd_elig) and not _k_ok(hd_sup, ck, cap_srcs)
        wh = wh_dem or wh_sup
        redacted = redacted or (scoped and (bool(hd_dem) or bool(hd_elig)))
        v: tuple[int | None, int | None, int | None, bool | None, bool] = (
            (None, None, None, None, wh)
            if wh
            else (
                b.demand_percent_weeks,
                b.available_regular_percent_weeks,
                b.shortage_percent_weeks,
                b.is_bottleneck,
                wh,
            )
        )
        bns.append(CapabilityBottleneckOut(ck, b.nominal_demand_percent_weeks, *v))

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
        wh = scoped and bool(hd) and not _k_ok(hd, ck, cap_srcs)
        idle_sums.append(
            IdleCapabilitySummaryOut(
                ck, wh, None if wh else True, None if wh else sum(f for _, f in items)
            )
        )
    tc = None if redacted else proj.total_committed_work_percent_weeks
    tp = None if redacted else proj.total_platform_load_percent_weeks
    pws = tuple(r for r in proj.person_weeks if r.person_id in vis_pids)
    psums = tuple(s for s in proj.person_summaries if s.person_id in vis_pids)
    dhier = _dept_hierarchy(
        list(
            session.exec(
                select(om.Department).where(om.Department.org_id == principal.org_id)
            ).all()
        )
    )
    p_dids, p_dpaths, d_pars = (
        dict[str, str](),
        dict[str, tuple[str, ...]](),
        dict[str, str | None](),
    )
    for ps in vis_pids:
        if (
            (pu := _opt_uuid(ps))
            and (emp := emps.get(pu))
            and emp.department_id in dhier
        ):
            dept, path = dhier[emp.department_id]
            p_dids[ps], p_dpaths[ps] = str(dept.id), path
            d_pars[str(dept.id)] = (
                str(dept.parent_department_id) if dept.parent_department_id else None
            )
    red_depts: list[RedactedDepartmentSummaryOut] = []
    if scoped and not principal.is_org_admin and not gp and person_ids is None:
        target_wk = (
            sc.week_start(window_start)
            if window_start is not None
            else (
                min(w.week_start for w in proj.person_weeks)
                if proj.person_weeks
                else sc.week_start((now or utc_now()).date())
            )
        )
        pw_by_p: dict[str, sc.PersonWeekLoad] = {
            pw.person_id: pw
            for pw in proj.person_weeks
            if pw.week_start == target_wk
            and not pw.is_insufficient_data
            and not pw.used_forecast
        }
        by_dept: dict[UUID, list[om.Employee]] = defaultdict(list)
        for emp_item in emps.values():
            if (
                emp_item.employment_status == om.EmploymentStatus.ACTIVE
                and emp_item.department_id in dhier
                and str(emp_item.id) not in vis_pids
            ):
                by_dept[emp_item.department_id].append(emp_item)
        for did, demps in sorted(
            by_dept.items(), key=lambda kv: (dhier[kv[0]][1], str(kv[0]))
        ):
            dept, path = dhier[did]
            aligned = [
                pw for emp_item in demps if (pw := pw_by_p.get(str(emp_item.id)))
            ]
            tots = [w.total_load_percent for w in aligned]
            safe = len(tots) >= 2
            red_depts.append(
                RedactedDepartmentSummaryOut(
                    department_id=dept.id,
                    department_name=dept.name,
                    department_path=path,
                    employee_count=len(demps),
                    load_min_percent=min(tots) if safe else None,
                    load_max_percent=max(tots) if safe else None,
                    available_borrow_count=(
                        sum(1 for w in aligned if w.free_regular_percent > 0)
                        if safe
                        else 0
                    ),
                    manager_approval_required=True,
                )
            )
            d_pars[str(dept.id)] = (
                str(dept.parent_department_id) if dept.parent_department_id else None
            )
    WO, bt, it, vt = WorkloadOutput, tuple(bns), tuple(idle_sums), tuple(vis_idle)
    return WO(
        vis,
        redacted,
        tc,
        tp,
        names,
        pws,
        psums,
        bt,
        it,
        vt,
        p_dids,
        p_dpaths,
        d_pars,
        tuple(red_depts),
    )


def _person_out(
    raw: str,
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    names: dict[str, str],
) -> str | None:
    if hit := _vis(raw, p, vis, emps, gp):
        names[raw] = hit[1].display_name
        return raw
    return None


def _redact_pairs[T](
    pairs: Sequence[tuple[str, T]],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    names: dict[str, str],
) -> tuple[tuple[tuple[str, T], ...], bool]:
    out: list[tuple[str, T]] = []
    seen: set[tuple[str, T]] = set()
    red = False
    for raw, val in pairs:
        pid = _person_out(raw, p, vis, emps, gp, names)
        if pid is None:
            red = True
        pair: tuple[str, T] = (pid or REDACTED_PERSON_ID, val)
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return tuple(out), red


def _decode_sandbox(raw_ops: object) -> sc.GraphPatch:
    try:
        return (
            raw_ops
            if isinstance(raw_ops, sc.GraphPatch)
            else patch_codec.decode_patch(raw_ops)
        )
    except patch_codec.PatchInvalid as exc:
        raise HTTPException(422, detail="沙盒变更无法应用，请核对后重试") from exc


def _resolve_sandbox_patch(
    db: Session,
    org_id: UUID,
    patch_id: UUID | None,
    ops: object | None,
    delay_work_id: UUID | str | None,
    delay_days: int | None,
) -> sc.GraphPatch | None:
    has_pid, has_ops = patch_id is not None, ops is not None
    has_delay = delay_work_id is not None or delay_days is not None
    if (has_pid + has_ops + has_delay) > 1:
        raise HTTPException(status_code=422, detail="Only one sandbox mode allowed")
    if has_delay:
        if delay_work_id is None or delay_days is None:
            raise HTTPException(422, detail="delay_work_id and delay_days are required")
        if delay_days < 0:
            raise HTTPException(status_code=422, detail="delay_days must be >= 0")
        op = {
            "op": "inject_rt_feedback",
            "kind": "work_delay",
            "work_id": str(delay_work_id),
            "delay_days": delay_days,
            "shift_commitments": True,
        }
        return _decode_sandbox([op])
    if patch_id is not None:
        q = select(cm.CollabPatch).where(
            cm.CollabPatch.org_id == org_id, cm.CollabPatch.id == patch_id
        )
        if (row := db.exec(q).one_or_none()) is None:
            raise CollabNotFound()
        if row.status != cm.PatchStatus.PENDING:
            raise HTTPException(status_code=422, detail="仅待确认提议支持沙盒推演")
        return _decode_sandbox(row.ops)
    if ops is not None:
        return _decode_sandbox(ops)
    return None


@dataclass(frozen=True, slots=True)
class _DepVis:
    gt: dict[str, str]
    wt: dict[str, str]
    wg: dict[str, str]
    vis_g: frozenset[str] | None
    vis_w: frozenset[str] | None
    rels: dict[str, tuple[str, str]]
    red: bool


def _redact_diff(
    diff: sc.ImpactDiff,
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    names: dict[str, str],
    *,
    db: Session | None = None,
    dv: _DepVis | None = None,
    draft_goals: Mapping[UUID, tuple[UUID | None, UUID | None]] | None = None,
    extra_rels: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[ImpactDiffOut, bool]:
    if dv is None and db is not None:
        dv = _dep_vis(
            p,
            db,
            vis,
            emps,
            gp,
            raw_diff=diff,
            draft_goals=draft_goals,
            extra_rels=extra_rels,
        )
    vis_w, vis_g = (dv.vis_w, dv.vis_g) if dv else (None, None)
    rel_edges = dv.rels if dv else (extra_rels or {})
    RCC, red, chains, seen_rc = (
        ResourceConflictChainOut,
        dv.red if dv else False,
        [],
        set(),
    )

    def _rw(wid: str) -> str:
        nonlocal red
        if vis_w is None or wid in vis_w:
            return wid
        red = True
        return REDACTED_WORK_ID

    def _rc(src: tuple[tuple[str, ...], ...]) -> tuple[tuple[str, ...], ...]:
        return (
            src
            if vis_w is None
            else tuple(dict.fromkeys(tuple(_rw(w) for w in c) for c in src))
        )

    for c in diff.new_resource_conflict_chains:
        wids = tuple(_rw(w) for w in c.work_ids)
        pid = _person_out(c.person_id, p, vis, emps, gp, names)
        red = red or pid is None
        po = pid or REDACTED_PERSON_ID
        if (k := (po, c.week_start, wids, c.overloaded)) not in seen_rc:
            seen_rc.add(k)
            cb, cp_ = (c.combined_load_percent, c.cap_percent) if pid else (None, None)
            chains.append(RCC(po, c.week_start, wids, cb, cp_, c.overloaded))
    over, r_o = _redact_pairs(diff.new_overloaded_weeks, p, vis, emps, gp, names)
    inact_in = (
        diff.inactive_assigned_works
        if vis_w is None
        else tuple((pid, _rw(wid)) for pid, wid in diff.inactive_assigned_works)
    )
    inact, r_ia = _redact_pairs(inact_in, p, vis, emps, gp, names)
    ins, r_in = _redact_pairs(diff.new_insufficient_data_weeks, p, vis, emps, gp, names)
    d = diff
    wi = tuple(
        replace(
            x,
            blocked_by_work_ids=tuple(
                dict.fromkeys(_rw(bw) for bw in x.blocked_by_work_ids)
            ),
        )
        if vis_w is not None
        else x
        for x in d.work_impacts
        if vis_w is None or x.work_id in vis_w
    )
    gi = tuple(x for x in d.goal_impacts if vis_g is None or x.goal_id in vis_g)
    inv = (
        d.inverted_dependencies
        if vis_w is None
        else tuple(
            rid
            for rid in d.inverted_dependencies
            if (pr := rel_edges.get(rid)) is not None
            and pr[0] in vis_w
            and pr[1] in vis_w
        )
    )
    red = (
        red
        or len(wi) != len(d.work_impacts)
        or len(gi) != len(d.goal_impacts)
        or len(inv) != len(d.inverted_dependencies)
    )
    out = ImpactDiffOut(
        wi,
        gi,
        d.max_cascade_delay_days,
        _rc(d.new_logic_blocking_chains),
        tuple(chains),
        over,
        inact,
        inv,
        _rc(d.new_dependency_cycles),
        ins,
    )
    return out, red or r_o or r_ia or r_in


def _dep_vis(
    p: Principal,
    db: Session,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    *,
    g: sc.WorldGraph | None = None,
    after_g: sc.WorldGraph | None = None,
    proj: sc.DependencyProjection | None = None,
    raw_diff: sc.ImpactDiff | None = None,
    draft_goals: Mapping[UUID, tuple[UUID | None, UUID | None]] | None = None,
    extra_rels: Mapping[str, tuple[str, str]] | None = None,
    extra_goal_ids: Collection[UUID] = (),
) -> _DepVis:
    ws_all = (*(g.works if g else ()), *(after_g.works if after_g else ()))
    gs_all = (*(g.goals if g else ()), *(after_g.goals if after_g else ()))
    rs_all = (*(g.relations if g else ()), *(after_g.relations if after_g else ()))
    kw = {w.work_id: (w.goal_id, w.title) for w in ws_all}
    kg = {x.goal_id: x.title for x in gs_all}
    for xg in extra_goal_ids:
        kg.setdefault(str(xg), "")
    rels = {
        r.relation_id: (r.source_id, r.target_id)
        for r in rs_all
        if r.relation_type == "work_dependency"
    }
    if extra_rels:
        rels |= extra_rels
    ref_w = {*kw}
    if proj:
        ref_w.update(
            w for rc in proj.resource_conflicts for w in (rc.work_a, rc.work_b)
        )
        ref_w.update(proj.resource_constrained_critical_path)
    if rd := raw_diff:
        for wi in rd.work_impacts:
            kw.setdefault(wi.work_id, (wi.goal_id, ""))
            ref_w.update((wi.work_id, *wi.blocked_by_work_ids))
        for gi in rd.goal_impacts:
            kg.setdefault(gi.goal_id, "")
        ref_w.update(w for c in rd.new_resource_conflict_chains for w in c.work_ids)
        ref_w.update(
            w
            for ch in (*rd.new_logic_blocking_chains, *rd.new_dependency_cycles)
            for w in ch
        )
        ref_w.update(wid for _, wid in rd.inactive_assigned_works)
        if x_inv := [
            u for r in rd.inverted_dependencies if r not in rels and (u := _opt_uuid(r))
        ]:
            CR = cm.CollabRelation
            for ru, sw, tw in db.exec(
                select(CR.id, CR.source_work_id, CR.target_work_id).where(
                    CR.org_id == p.org_id, col(CR.id).in_(x_inv)
                )
            ).all():
                if sw and tw:
                    rels[str(ru)] = (str(sw), str(tw))
                    ref_w.update((str(sw), str(tw)))
    if xw := [u for w in ref_w if w not in kw and (u := _opt_uuid(w))]:
        CW = cm.CollabWork
        for wu, gu, ttl in db.exec(
            select(CW.id, CW.goal_id, CW.title).where(
                CW.org_id == p.org_id, col(CW.id).in_(xw)
            )
        ).all():
            kw[str(wu)] = (str(gu), ttl)
    all_gs = set(kg) | {gid for gid, _ in kw.values()}
    CG = cm.CollabGoal
    g_rows: dict[UUID, tuple[UUID | None, UUID | None]] = dict(draft_goals or {})
    if all_gu := [u for gs in all_gs if (u := _opt_uuid(gs))]:
        for gu, ttl, ouid, cdid in db.exec(
            select(CG.id, CG.title, CG.owner_user_id, CG.context_department_id).where(
                CG.org_id == p.org_id, col(CG.id).in_(all_gu)
            )
        ).all():
            g_rows[gu] = (ouid, cdid)
            kg.setdefault(str(gu), ttl)
    if vis == cp.VisibilityMode.OPEN or p.is_org_admin or gp:
        return _DepVis(
            kg,
            {w: t for w, (_, t) in kw.items()},
            {w: gid for w, (gid, _) in kw.items()},
            None,
            None,
            rels,
            False,
        )
    om_rows: list[tuple[UUID, UUID | None]] = []
    if ouids := {ouid for ouid, _ in g_rows.values() if ouid is not None}:
        OM = om.OrgMembership
        q_om = select(OM.user_id, OM.employee_id).where(
            OM.org_id == p.org_id, col(OM.user_id).in_(ouids)
        )
        om_rows = list(db.exec(q_om).all())
    miss_e = {eid for _, eid in om_rows if eid and eid not in emps}
    if p.employee_id and p.employee_id not in emps:
        miss_e.add(p.employee_id)
    q_ed = select(om.Employee.id, om.Employee.department_id).where(
        om.Employee.org_id == p.org_id, col(om.Employee.id).in_(sorted(miss_e))
    )
    ex_d: dict[UUID, UUID | None] = dict(db.exec(q_ed).all()) if miss_e else {}

    def _dept(eid: UUID | None) -> UUID | None:
        if not eid:
            return None
        return emps[eid].department_id if eid in emps else ex_d.get(eid)

    o_depts: dict[UUID, UUID | None] = {uid: _dept(eid) for uid, eid in om_rows}
    v_dept = _dept(p.employee_id)
    if g is not None and p.employee_id:
        v_cg = {
            c_gu
            for c in g.all_commitments(str(p.employee_id))
            if (wk := kw.get(c.work_id)) and (c_gu := _opt_uuid(wk[0]))
        }
    elif p.employee_id and all_gu:
        CC = cm.CollabCommitment
        v_cg = set(
            db.exec(
                select(CC.goal_id).where(
                    CC.org_id == p.org_id,
                    CC.employee_id == p.employee_id,
                    col(CC.goal_id).in_(all_gu),
                    CC.status == cm.CommitmentStatus.ACTIVE,
                )
            ).all()
        )
    else:
        v_cg = set()
    vis_g: set[str] = set()
    for gs in all_gs:
        if (g_id := _opt_uuid(gs)) is not None and (gr := g_rows.get(g_id)) is not None:
            owner_uid, ctx_did = gr
            gd = (
                ctx_did
                if ctx_did is not None
                else (o_depts.get(owner_uid) if owner_uid else None)
            )
            if (
                (p.user_id is not None and owner_uid == p.user_id)
                or (gd is not None and gd in p.managed_department_ids)
                or (
                    p.employee_id is not None
                    and g_id in v_cg
                    and (gd is None or v_dept is None or gd == v_dept)
                )
            ):
                vis_g.add(gs)
    vis_w = frozenset(wid for wid, (gid_s, _) in kw.items() if gid_s in vis_g)
    red_m = len(vis_g) != len(all_gs) or len(vis_w) != len(kw)
    return _DepVis(
        {k: v for k, v in kg.items() if k in vis_g and v},
        {k: t for k, (_, t) in kw.items() if k in vis_w},
        {k: gs for k, (gs, _) in kw.items() if k in vis_w},
        frozenset(vis_g),
        vis_w,
        rels,
        red_m,
    )


def visible_goal_ids(
    p: Principal,
    db: Session,
    goal_ids: Collection[UUID],
    *,
    vis: cp.VisibilityMode,
    gp: bool = False,
) -> set[UUID]:
    """Return the subset of ``goal_ids`` the principal can currently see (same rule as
    ``_redact_diff``)."""
    if not goal_ids:
        return set()
    dv = _dep_vis(p, db, vis, {}, gp, extra_goal_ids=goal_ids)
    if dv.vis_g is None:
        return set(goal_ids)
    return {g for g in goal_ids if str(g) in dv.vis_g}


def get_dependency_output(
    principal: Principal,
    session: Session,
    *,
    goal_ids: Collection[UUID] | None = None,
    person_ids: Collection[UUID] | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    allow_elastic: bool = False,
    sandbox_patch_id: UUID | None = None,
    sandbox_ops: object | None = None,
    delay_work_id: UUID | str | None = None,
    delay_days: int | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> DependencyOutput:
    """Return VisibilityPolicy-redacted Dependency projection and optional sandbox diff."""
    gp = is_authorized_global_planner
    args = (goal_ids, person_ids, window_start, window_end, allow_elastic, gp, org_id)
    vis, emps, _, g, scope = _prepare(
        principal, session, *args, now=now, exclude_patch_id=sandbox_patch_id
    )
    sb = (sandbox_patch_id, sandbox_ops, delay_work_id, delay_days)
    patch = _resolve_sandbox_patch(session, principal.org_id, *sb)
    after_g = g
    if patch is not None:
        try:
            after_g = sc.apply_patch(g, patch)
        except (sc.PatchError, ValueError) as exc:
            raise HTTPException(422, detail="沙盒变更无法应用，请核对后重试") from exc

    proj = sc.project_dependency(after_g, scope)
    raw_d = sc.diff_impact(g, after_g, scope) if patch is not None else None
    dv = _dep_vis(
        principal,
        session,
        vis,
        emps,
        gp,
        g=g,
        after_g=after_g,
        proj=proj,
        raw_diff=raw_d,
    )
    gt, wt, w_gids, vis_wids, redacted = dv.gt, dv.wt, dv.wg, dv.vis_w, dv.red

    names: dict[str, str] = {}

    def _rw_id(wid: str) -> str:
        nonlocal redacted
        if vis_wids is None or wid in vis_wids:
            return wid
        redacted = True
        return REDACTED_WORK_ID

    wdeps = proj.work_dependencies
    if vis_wids is not None:
        wdeps = tuple(
            r for r in wdeps if r.source_id in vis_wids and r.target_id in vis_wids
        )
        if len(wdeps) != len(proj.work_dependencies):
            redacted = True

    pcoll, seen_coll = [], set()
    for r in proj.person_collaborations:
        sv = _person_out(r.source_id, principal, vis, emps, gp, names)
        tv = _person_out(r.target_id, principal, vis, emps, gp, names)
        wid_out = _rw_id(r.work_id) if r.work_id is not None else None
        if sv and tv and wid_out == r.work_id:
            pcoll.append(r)
            continue
        redacted = True
        src, dst = sv or REDACTED_PERSON_ID, tv or REDACTED_PERSON_ID
        if (kc := (wid_out, src, dst, r.kind)) not in seen_coll:
            seen_coll.add(kc)
            pcoll.append(replace(r, source_id=src, target_id=dst, work_id=wid_out))

    RC, confs, seen_rc = ResourceConflictOut, [], set()
    for rc in proj.resource_conflicts:
        wa, wb = _rw_id(rc.work_a), _rw_id(rc.work_b)
        pid = _person_out(rc.person_id, principal, vis, emps, gp, names)
        redacted = redacted or pid is None
        po = pid or REDACTED_PERSON_ID
        if (kr := (wa, wb, po, rc.week_start, rc.overloaded)) not in seen_rc:
            seen_rc.add(kr)
            comb = rc.combined_load_percent if pid else None
            cap = rc.cap_percent if pid else None
            confs.append(RC(wa, wb, po, rc.week_start, comb, cap, rc.overloaded))

    lcp = tuple(_rw_id(w) for w in proj.logic_critical_path)
    rcp = tuple(_rw_id(w) for w in proj.resource_constrained_critical_path)

    vis_g = dv.vis_g
    cand_gids = sorted(
        {
            x.goal_id
            for x in after_g.goals
            if (scope.goal_ids is None or x.goal_id in scope.goal_ids)
            and (vis_g is None or x.goal_id in vis_g)
        }
    )
    project_critical_paths: dict[str, tuple[str, ...]] = {}
    if (
        len(cand_gids) == 1
        and scope.goal_ids is not None
        and set(cand_gids) == set(scope.goal_ids)
    ):
        project_critical_paths[cand_gids[0]] = lcp
    else:
        for gid_s in cand_gids:
            sub_proj = sc.project_dependency(
                after_g, replace(scope, goal_ids=frozenset({gid_s}))
            )
            project_critical_paths[gid_s] = tuple(
                _rw_id(w) for w in sub_proj.logic_critical_path
            )

    diff_out: ImpactDiffOut | None = None
    if raw_d is not None:
        diff_out, rd = _redact_diff(raw_d, principal, vis, emps, gp, names, dv=dv)
        redacted = redacted or rd

    return DependencyOutput(
        vis,
        redacted,
        names,
        gt,
        wt,
        wdeps,
        tuple(pcoll),
        tuple(confs),
        lcp,
        proj.logic_critical_path_days,
        rcp,
        proj.resource_constrained_critical_path_days,
        proj.has_cycle,
        diff_out,
        w_gids,
        project_critical_paths,
    )


def _has_ev(
    p: sc.PersonNode, reqs: Sequence[sc.CapabilityRequirement], mv: int
) -> bool:
    if mv <= 0:
        return True
    caps = [
        c for c in p.capabilities if c.status != "unverified" and c.evidence_count >= mv
    ]
    chk = [r for r in reqs if r.required] or list(reqs)
    return all(any(c.key == r.key for c in caps) for r in chk) if chk else bool(caps)


def evaluate_feasibility(
    principal: Principal,
    session: Session,
    body: FeasibilityInput,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
    min_evidence_count: int = 0,
) -> FeasibilityOutput:
    """Evaluate read-only cross-department feasibility with VisibilityPolicy redaction."""
    gp = is_authorized_global_planner
    args = (
        (),
        None,
        body.window_start,
        body.window_end,
        body.allow_elastic,
        gp,
        org_id,
    )
    vis, emps, cap_srcs, g, _ = _prepare(
        principal, session, *args, with_src=True, now=now, load_window=True
    )
    reqs = tuple(
        sc.CapabilityRequirement(r.key, r.minimum_level, r.required)
        for r in body.required_capabilities
    )
    req_only = tuple(r for r in reqs if r.required)
    matched = [
        (p, eid, emp)
        for p in g.people
        if p.active
        and all(g.person_satisfies_requirement(p, r) for r in req_only)
        and _has_ev(p, reqs, min_evidence_count)
        and (eid := _opt_uuid(p.person_id)) is not None
        and (emp := emps.get(eid)) is not None
    ]
    ws = sc.ProjectionScope(
        person_ids=frozenset(p.person_id for p, _, _ in matched),
        window_start=body.window_start,
        window_end=body.window_end,
        allow_elastic=body.allow_elastic,
    )
    wk = sc.project_workload(g, ws) if matched else None
    sums = {s.person_id: s for s in wk.person_summaries} if wk else {}

    cands, ok_cnt, unk_cnt = [], 0, 0
    for p, eid, emp in matched:
        weeks = sums[p.person_id].weeks if p.person_id in sums else ()
        over = any(
            r.total_load_percent + body.allocation_percent
            > (r.elastic_cap_percent if body.allow_elastic else r.regular_cap_percent)
            for r in weeks
        )
        if not over:
            if any(r.is_insufficient_data for r in weeks):
                unk_cnt += 1
            elif weeks:
                ok_cnt += 1
        verified = [c.key for c in p.capabilities if c.status != "unverified"]
        mc = tuple(
            sorted(
                {r.key for r in reqs if g.person_satisfies_requirement(p, r)}
                if reqs
                else verified
            )
        )
        sks = [r.key for r in req_only] if req_only else verified
        srcs = tuple(sorted({s for ck in sks for s in cap_srcs.get((eid, ck), ())}))
        wloads = tuple(
            (r.week_start, r.total_load_percent)
            for r in weeks
            if not r.is_insufficient_data
        )
        cands.append(
            cp.CandidatePersonInput(
                employee_id=eid,
                employee_org_id=principal.org_id,
                employee_department_id=emp.department_id,
                display_name=emp.display_name,
                matched_capabilities=mc,
                weekly_loads=wloads,
                independent_sources=srcs,
            )
        )

    ph: tuple[cp.SchedulePhase, ...] = ()
    if ok_cnt >= body.headcount:
        conclusion = "feasible"
        ph = (
            cp.SchedulePhase(
                start_date=body.window_start,
                end_date=body.window_end,
                label=body.label or "feasible",
            ),
        )
    else:
        conclusion = (
            "insufficient_data" if ok_cnt + unk_cnt >= body.headcount else "infeasible"
        )

    proj = cp.VisibilityPolicy.project_feasibility_for_viewer(
        principal,
        org_id=principal.org_id,
        mode=vis,
        conclusion=conclusion,
        schedule_phases=ph,
        candidates=cands,
        is_authorized_global_planner=gp,
    )
    sp = tuple(
        CollabSchedulePhase(p.start_date, p.end_date, p.label)
        for p in proj.schedule_phases
    )
    return FeasibilityOutput(
        proj.withheld,
        proj.conclusion,
        sp,
        proj.visible_people,
        proj.matched_count,
        proj.has_redacted_cross_department,
    )
