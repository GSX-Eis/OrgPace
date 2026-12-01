"""On-demand read-only Schedule, Workload, Dependency, and Feasibility output projections."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import graph_store, patch_codec
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.collab.commit_gate import CollabNotFound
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
    WO, bt, it, vt = WorkloadOutput, tuple(bns), tuple(idle_sums), tuple(vis_idle)
    return WO(vis, redacted, tc, tp, names, pws, psums, bt, it, vt)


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


def _redact_diff(
    diff: sc.ImpactDiff,
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    names: dict[str, str],
) -> tuple[ImpactDiffOut, bool]:
    RCC, red, chains, seen_rc = ResourceConflictChainOut, False, [], set()
    for c in diff.new_resource_conflict_chains:
        if _person_out(c.person_id, p, vis, emps, gp, names):
            hd = (c.person_id, c.week_start, c.work_ids)
            chains.append(
                RCC(*hd, c.combined_load_percent, c.cap_percent, c.overloaded)
            )
        else:
            red = True
            if (k := (c.week_start, c.work_ids, c.overloaded)) not in seen_rc:
                seen_rc.add(k)
                hd = (REDACTED_PERSON_ID, c.week_start, c.work_ids)
                chains.append(RCC(*hd, None, None, c.overloaded))
    over, r_over = _redact_pairs(diff.new_overloaded_weeks, p, vis, emps, gp, names)
    inact, r_inact = _redact_pairs(
        diff.inactive_assigned_works, p, vis, emps, gp, names
    )
    ins, r_ins = _redact_pairs(
        diff.new_insufficient_data_weeks, p, vis, emps, gp, names
    )
    d = diff
    out = ImpactDiffOut(
        d.work_impacts,
        d.goal_impacts,
        d.max_cascade_delay_days,
        d.new_logic_blocking_chains,
        tuple(chains),
        over,
        inact,
        d.inverted_dependencies,
        d.new_dependency_cycles,
        ins,
    )
    return out, red or r_over or r_inact or r_ins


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
    names: dict[str, str] = {}
    redacted, pcoll, seen_coll = False, [], set()
    for r in proj.person_collaborations:
        sv = _person_out(r.source_id, principal, vis, emps, gp, names)
        tv = _person_out(r.target_id, principal, vis, emps, gp, names)
        if sv and tv:
            pcoll.append(r)
            continue
        redacted = True
        src, dst = sv or REDACTED_PERSON_ID, tv or REDACTED_PERSON_ID
        if (kc := (r.work_id, src, dst, r.kind)) not in seen_coll:
            seen_coll.add(kc)
            pcoll.append(replace(r, source_id=src, target_id=dst))

    RC, confs, seen_rc = ResourceConflictOut, [], set()
    for rc in proj.resource_conflicts:
        if _person_out(rc.person_id, principal, vis, emps, gp, names):
            ab = (rc.work_a, rc.work_b, rc.person_id, rc.week_start)
            confs.append(
                RC(*ab, rc.combined_load_percent, rc.cap_percent, rc.overloaded)
            )
        else:
            redacted = True
            if (
                kr := (rc.work_a, rc.work_b, rc.week_start, rc.overloaded)
            ) not in seen_rc:
                seen_rc.add(kr)
                ab = (rc.work_a, rc.work_b, REDACTED_PERSON_ID, rc.week_start)
                confs.append(RC(*ab, None, None, rc.overloaded))

    diff_out: ImpactDiffOut | None = None
    if patch is not None:
        raw_d = sc.diff_impact(g, after_g, scope)
        diff_out, rd = _redact_diff(raw_d, principal, vis, emps, gp, names)
        redacted = redacted or rd

    gt = {x.goal_id: x.title for x in (*g.goals, *after_g.goals)}
    wt = {w.work_id: w.title for w in (*g.works, *after_g.works)}
    return DependencyOutput(
        vis,
        redacted,
        names,
        gt,
        wt,
        proj.work_dependencies,
        tuple(pcoll),
        tuple(confs),
        proj.logic_critical_path,
        proj.logic_critical_path_days,
        proj.resource_constrained_critical_path,
        proj.resource_constrained_critical_path_days,
        proj.has_cycle,
        diff_out,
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
