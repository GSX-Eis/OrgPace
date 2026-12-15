"""Pure-function output projections and cascading impact diff for scheduling_core."""

from collections import defaultdict, deque
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, NamedTuple

from .types import (
    DEFAULT_WORK_ALLOCATION_PERCENT,
    CommitmentEdge,
    GoalNode,
    PersonNode,
    RelationEdge,
    WorkNode,
    WorldGraph,
    iter_weeks,
    week_start,
)
from .validator import _tarjan_cycles


@dataclass(frozen=True, slots=True)
class ProjectionScope:
    goal_ids: frozenset[str] | None = None
    person_ids: frozenset[str] | None = None
    window_start: date | None = None
    window_end: date | None = None
    allow_elastic: bool = False


@dataclass(frozen=True, slots=True)
class ScheduleSegment:
    commitment_id: str
    start_date: date
    end_date: date
    allocation_percent: int
    weeks: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class WorkPersonSchedule:
    person_id: str
    role_in_work: str
    segments: tuple[ScheduleSegment, ...]


@dataclass(frozen=True, slots=True)
class WorkSchedule:
    work_id: str
    goal_id: str
    milestone_start: date
    milestone_end: date
    people: tuple[WorkPersonSchedule, ...]


@dataclass(frozen=True, slots=True)
class GoalSchedule:
    goal_id: str
    target_start: date
    target_end: date
    milestone_start: date
    milestone_end: date
    projected_delivery_date: date
    works: tuple[WorkSchedule, ...]


@dataclass(frozen=True, slots=True)
class ScheduleProjection:
    goals: tuple[GoalSchedule, ...]
    total_person_weeks: int
    total_allocated_percent_weeks: int


@dataclass(frozen=True, slots=True)
class PersonWeekLoad:
    person_id: str
    week_start: date
    regular_used_percent: int
    elastic_used_percent: int
    total_load_percent: int
    regular_cap_percent: int
    elastic_cap_percent: int
    free_regular_percent: int
    is_overloaded: bool
    is_insufficient_data: bool
    used_forecast: bool
    committed_work_percent: int
    work_loads: tuple[tuple[str, int], ...]
    load_state: Literal["unconfirmed", "regular", "elastic", "over_limit"] = "regular"
    hold_percent: int = 0


@dataclass(frozen=True, slots=True)
class PersonWorkloadSummary:
    person_id: str
    active: bool
    weeks: tuple[PersonWeekLoad, ...]
    free_windows: tuple[tuple[date, int], ...]


@dataclass(frozen=True, slots=True)
class CapabilityBottleneck:
    capability_key: str
    demand_percent_weeks: int
    available_regular_percent_weeks: int
    shortage_percent_weeks: int
    is_bottleneck: bool
    nominal_demand_percent_weeks: int = 0
    demand_contributor_person_ids: tuple[str, ...] = ()
    supply_eligible_person_ids: tuple[str, ...] = ()
    supply_contributor_person_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IdleCapabilityPerson:
    person_id: str
    capability_keys: tuple[str, ...]
    free_windows: tuple[tuple[date, int], ...]
    total_free_regular_percent_weeks: int
    capability_statuses: tuple[tuple[str, Literal["confirmed", "tentative"]], ...] = ()


@dataclass(frozen=True, slots=True)
class WorkloadProjection:
    person_weeks: tuple[PersonWeekLoad, ...]
    person_summaries: tuple[PersonWorkloadSummary, ...]
    capability_bottlenecks: tuple[CapabilityBottleneck, ...]
    idle_capabilities: tuple[IdleCapabilityPerson, ...]
    total_committed_work_percent_weeks: int
    total_platform_load_percent_weeks: int


@dataclass(frozen=True, slots=True)
class ResourceConflictEdge:
    work_a: str
    work_b: str
    person_id: str
    week_start: date
    combined_load_percent: int
    cap_percent: int
    overloaded: bool


@dataclass(frozen=True, slots=True)
class DependencyProjection:
    work_dependencies: tuple[RelationEdge, ...]
    person_collaborations: tuple[RelationEdge, ...]
    resource_conflicts: tuple[ResourceConflictEdge, ...]
    logic_critical_path: tuple[str, ...]
    logic_critical_path_days: int
    resource_constrained_critical_path: tuple[str, ...]
    resource_constrained_critical_path_days: int
    has_cycle: bool


@dataclass(frozen=True, slots=True)
class WorkImpact:
    work_id: str
    goal_id: str
    direct_delay_days: int
    cascade_delay_days: int
    after_effective_end: date
    blocked_by_work_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GoalImpact:
    goal_id: str
    before_delivery_date: date
    after_effective_delivery_date: date
    delay_days: int


@dataclass(frozen=True, slots=True)
class ResourceConflictChain:
    person_id: str
    week_start: date
    work_ids: tuple[str, ...]
    combined_load_percent: int
    cap_percent: int
    overloaded: bool


@dataclass(frozen=True, slots=True)
class ImpactDiff:
    work_impacts: tuple[WorkImpact, ...]
    goal_impacts: tuple[GoalImpact, ...]
    max_cascade_delay_days: int
    new_logic_blocking_chains: tuple[tuple[str, ...], ...]
    new_resource_conflict_chains: tuple[ResourceConflictChain, ...]
    new_overloaded_weeks: tuple[tuple[str, date], ...]
    inactive_assigned_works: tuple[tuple[str, str], ...]
    inverted_dependencies: tuple[str, ...]
    new_dependency_cycles: tuple[tuple[str, ...], ...] = ()
    new_insufficient_data_weeks: tuple[tuple[str, date], ...] = ()


class _Ctx(NamedTuple):
    graph: WorldGraph
    sc: ProjectionScope
    goals: tuple[GoalNode, ...]
    works: tuple[WorkNode, ...]
    people: tuple[PersonNode, ...]
    comms: tuple[CommitmentEdge, ...]
    rows: tuple[PersonWeekLoad, ...]
    by_pw: dict[tuple[str, date], PersonWeekLoad]
    hroom: dict[tuple[str, date], int]
    occ_ins: frozenset[tuple[str, date]]
    ext_works_pw: Mapping[tuple[str, date], frozenset[str]]
    full_ext: bool = False


def _in_w(s: date, e: date, sc: ProjectionScope) -> bool:
    ws, we = sc.window_start, sc.window_end
    return (ws is None or e >= ws) and (we is None or s <= we)


def _clip(s: date, e: date, sc: ProjectionScope) -> tuple[date, ...]:
    cs = max(s, sc.window_start) if sc.window_start else s
    ce = min(e, sc.window_end) if sc.window_end else e
    return iter_weeks(cs, ce)


def _week_load_rows(
    graph: WorldGraph,
    people: tuple[PersonNode, ...],
    comms: tuple[CommitmentEdge, ...],
    sc: ProjectionScope,
    unclipped_wids: frozenset[str] = frozenset(),
    extra_pw: frozenset[tuple[str, date]] = frozenset(),
    include_clipped_ext: bool = False,
) -> tuple[
    tuple[PersonWeekLoad, ...],
    dict[tuple[str, date], PersonWeekLoad],
    dict[tuple[str, date], int],
    frozenset[tuple[str, date]],
    dict[tuple[str, date], frozenset[str]],
]:
    all_c = graph.all_commitments()
    in_pw: dict[tuple[str, date], dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    ext_pw: dict[tuple[str, date], int] = defaultdict(int)
    ext_works_pw: dict[tuple[str, date], set[str]] = defaultdict(set)
    hold_pw: dict[tuple[str, date], int] = defaultdict(int)
    in_cids = {c.commitment_id for c in comms}
    for c in comms:
        full_wks = iter_weeks(c.start_date, c.end_date)
        wks = (
            full_wks
            if c.work_id in unclipped_wids
            else _clip(c.start_date, c.end_date, sc)
        )
        pct = max(0, c.allocation_percent)
        for w in wks:
            in_pw[(c.person_id, w)][c.work_id] += pct
            if c.is_hold:
                hold_pw[(c.person_id, w)] += pct
        if include_clipped_ext and c.work_id not in unclipped_wids:
            wks_set = set(wks)
            for w in full_wks:
                if w not in wks_set:
                    ext_pw[(c.person_id, w)] += pct
                    hold_pw[(c.person_id, w)] += pct if c.is_hold else 0
                    if pct > 0:
                        ext_works_pw[(c.person_id, w)].add(c.work_id)
    for c in all_c:
        if c.commitment_id not in in_cids:
            pct = max(0, c.allocation_percent)
            for w in iter_weeks(c.start_date, c.end_date):
                ext_pw[(c.person_id, w)] += pct
                hold_pw[(c.person_id, w)] += pct if c.is_hold else 0
                if pct > 0:
                    ext_works_pw[(c.person_id, w)].add(c.work_id)
    sws = week_start(sc.window_start) if sc.window_start else None
    swe = week_start(sc.window_end) if sc.window_end else None
    rows, by_pw, hroom = [], {}, {}
    for p in people:
        amap = {wa.week_start: wa for wa in reversed(p.weekly_availability)}
        cands = {
            w for w in amap if (sws is None or w >= sws) and (swe is None or w <= swe)
        }
        cands.update(w for pid, w in in_pw if pid == p.person_id)
        cands.update(w for pid, w in extra_pw if pid == p.person_id)
        cands.update(
            w
            for pid, w in ext_pw
            if pid == p.person_id
            and (sws is None or w >= sws)
            and (swe is None or w <= swe)
        )
        if sc.window_start and sc.window_end:
            cands.update(iter_weeks(sc.window_start, sc.window_end))
        for w in sorted(cands):
            wl = tuple(sorted(in_pw.get((p.person_id, w), {}).items()))
            cw, ext = sum(v for _, v in wl), ext_pw.get((p.person_id, w), 0)
            wa = amap.get(w)
            other, fc = wa.effective_other() if wa else (None, False)
            rc, ec = (
                (wa.effective_regular_cap(), wa.effective_elastic_cap())
                if wa
                else (0, 0)
            )
            ext_a = ext + (wa.external_committed_percent if wa else 0)
            tot = cw + ext_a + (other or 0)
            cap = ec if sc.allow_elastic else rc
            ru, eu = (
                (min(tot, rc), max(0, min(tot, ec) - rc) if sc.allow_elastic else 0)
                if wa
                else (0, 0)
            )
            fr, ins = max(0, rc - tot) if other is not None else 0, other is None
            ufc = fc if not ins else False
            ov = (tot > cap) if wa else (tot > 100)
            lim = ec if wa else 100
            reg = rc if wa else 70
            lstate: Literal["unconfirmed", "regular", "elastic", "over_limit"] = (
                "unconfirmed"
                if (ins or ufc)
                else "over_limit"
                if tot > lim
                else "elastic"
                if tot > reg
                else "regular"
            )
            hp = hold_pw.get((p.person_id, w), 0)
            row = PersonWeekLoad(
                p.person_id,
                w,
                ru,
                eu,
                tot,
                rc,
                ec,
                fr,
                ov,
                ins,
                ufc,
                cw,
                wl,
                lstate,
                hp,
            )
            if wa and not ins and other is not None:
                hroom[(p.person_id, w)] = max(0, rc - other - ext_a)
            rows.append(row)
            by_pw[(p.person_id, w)] = row
    occ_ins = frozenset(
        (r.person_id, r.week_start)
        for r in rows
        if r.is_insufficient_data
        and (
            bool(r.work_loads)
            or (r.person_id, r.week_start) in ext_pw
            or r.total_load_percent > 0
        )
    )
    return (
        tuple(rows),
        by_pw,
        hroom,
        occ_ins,
        {k: frozenset(v) for k, v in ext_works_pw.items()},
    )


def _ctx(
    graph: WorldGraph,
    scope: ProjectionScope | None,
    track_wids: frozenset[str] = frozenset(),
    track_gids: frozenset[str] = frozenset(),
    include_clipped_ext: bool = False,
) -> _Ctx:
    sc = scope or ProjectionScope()
    gf, pf = sc.goal_ids, sc.person_ids
    g_cand = [g for g in graph.goals if gf is None or g.goal_id in gf]
    gids_c = {g.goal_id for g in g_cand}
    w_l = [
        w
        for w in graph.works
        if w.goal_id in gids_c
        and (_in_w(w.window_start, w.window_end, sc) or w.work_id in track_wids)
    ]
    works = tuple(sorted(w_l, key=lambda w: (w.goal_id, w.window_start, w.work_id)))
    wids, act_gids = {w.work_id for w in works}, {w.goal_id for w in works}
    g_l = [
        g
        for g in g_cand
        if _in_w(g.target_start, g.target_end, sc)
        or g.goal_id in act_gids
        or g.goal_id in track_gids
    ]
    goals = tuple(sorted(g_l, key=lambda g: (-g.priority, g.goal_id)))
    people = tuple(
        sorted(
            (p for p in graph.people if pf is None or p.person_id in pf),
            key=lambda p: p.person_id,
        )
    )
    pids = {p.person_id for p in people}
    c_l = [
        c
        for c in graph.all_commitments()
        if c.work_id in wids
        and c.person_id in pids
        and (_in_w(c.start_date, c.end_date, sc) or c.work_id in track_wids)
    ]
    comms = tuple(
        sorted(
            c_l, key=lambda c: (c.work_id, c.person_id, c.start_date, c.commitment_id)
        )
    )
    rows, by_pw, hroom, occ_ins, ext_works_pw = _week_load_rows(
        graph, people, comms, sc, track_wids, include_clipped_ext=include_clipped_ext
    )
    return _Ctx(
        graph,
        sc,
        goals,
        works,
        people,
        comms,
        rows,
        by_pw,
        hroom,
        occ_ins,
        ext_works_pw,
        include_clipped_ext,
    )


def _sched(ctx: _Ctx, unclipped: frozenset[str] = frozenset()) -> ScheduleProjection:
    cbw: dict[str, list[CommitmentEdge]] = defaultdict(list)
    for c in ctx.comms:
        cbw[c.work_id].append(c)
    wbg: dict[str, list[WorkSchedule]] = defaultdict(list)
    tpw = tap = 0
    for w in ctx.works:
        wc = cbw.get(w.work_id, [])
        grp: dict[tuple[str, str], list[ScheduleSegment]] = defaultdict(list)
        for c in wc:
            wks = (
                iter_weeks(c.start_date, c.end_date)
                if c.work_id in unclipped
                else _clip(c.start_date, c.end_date, ctx.sc)
            )
            grp[(c.person_id, c.role_in_work)].append(
                ScheduleSegment(
                    c.commitment_id, c.start_date, c.end_date, c.allocation_percent, wks
                )
            )
            tpw, tap = tpw + len(wks), tap + len(wks) * c.allocation_percent
        wps = tuple(
            WorkPersonSchedule(pid, role, tuple(s))
            for (pid, role), s in sorted(grp.items())
        )
        me = max([w.window_end, *(c.end_date for c in wc)])
        wbg[w.goal_id].append(
            WorkSchedule(w.work_id, w.goal_id, w.window_start, me, wps)
        )
    gs = []
    for g in ctx.goals:
        gw = tuple(wbg.get(g.goal_id, ()))
        ms, me = (
            min((x.milestone_start for x in gw), default=g.target_start),
            max((x.milestone_end for x in gw), default=g.target_end),
        )
        gs.append(GoalSchedule(g.goal_id, g.target_start, g.target_end, ms, me, me, gw))
    return ScheduleProjection(tuple(gs), tpw, tap)


def _req_rank(graph: WorldGraph, level: str) -> int:
    min_rank = graph.requirement_min_rank(level)
    return min_rank if min_rank is not None else len(graph.capability_levels)


def _work(ctx: _Ctx) -> WorkloadProjection:
    by_p: dict[str, list[PersonWeekLoad]] = defaultdict(list)
    for r in ctx.rows:
        by_p[r.person_id].append(r)
    sums, idles = [], []
    for p in ctx.people:
        pr = tuple(by_p.get(p.person_id, ()))
        fws = tuple(
            (r.week_start, r.free_regular_percent)
            for r in pr
            if p.active and not r.is_insufficient_data and r.free_regular_percent > 0
        )
        sums.append(PersonWorkloadSummary(p.person_id, p.active, pr, fws))
        cap_st: dict[str, Literal["confirmed", "tentative"]] = {}
        for cap_rec in p.capabilities:
            if cap_rec.status == "confirmed":
                cap_st[cap_rec.key] = "confirmed"
            elif cap_rec.status == "tentative" and cap_rec.key not in cap_st:
                cap_st[cap_rec.key] = "tentative"
        if p.active and fws and cap_st:
            sorted_st = tuple(sorted(cap_st.items()))
            vk = tuple(k for k, _ in sorted_st)
            idles.append(
                IdleCapabilityPerson(
                    p.person_id, vk, fws, sum(f[1] for f in fws), sorted_st
                )
            )

    dem_rw: dict[str, dict[date, dict[int, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    nom_d: dict[str, int] = defaultdict(int)
    dem_p: dict[str, set[str]] = defaultdict(set)
    req_wids: dict[tuple[str, date], set[str]] = defaultdict(set)
    cbw: dict[str, list[CommitmentEdge]] = defaultdict(list)
    for c in ctx.comms:
        cbw[c.work_id].append(c)
    for w in ctx.works:
        req_max: dict[str, int] = {}
        for req in w.required_capabilities:
            if req.required:
                rk = _req_rank(ctx.graph, req.minimum_level)
                req_max[req.key] = max(req_max.get(req.key, -1), rk)
        if not req_max or not (ww := _clip(w.window_start, w.window_end, ctx.sc)):
            continue
        wc = cbw.get(w.work_id, [])
        effective_alloc = (
            w.allocation_percent
            if w.allocation_percent is not None
            else DEFAULT_WORK_ALLOCATION_PERCENT
        )
        nominal_demand = max(0, w.headcount) * max(0, effective_alloc)
        for ck in req_max:
            nom_d[ck] += len(ww) * nominal_demand
        for ws in ww:
            wcs = [
                c
                for c in wc
                if c.allocation_percent > 0
                and ws in _clip(c.start_date, c.end_date, ctx.sc)
            ]
            actual_week_committed = sum(c.allocation_percent for c in wcs)
            wd = max(nominal_demand, actual_week_committed)
            if wd > 0:
                for ck, rk in req_max.items():
                    dem_rw[ck][ws][rk] += wd
                    dem_p[ck].update(c.person_id for c in wcs)
                    req_wids[(ck, ws)].add(w.work_id)

    bns = []
    for ck in sorted(dem_rw):
        vp = sorted(
            (
                max(
                    ctx.graph.capability_rank(c.level)
                    for c in p.capabilities
                    if c.key == ck and c.status != "unverified"
                ),
                p.person_id,
            )
            for p in ctx.people
            if p.active
            and any(c.key == ck and c.status != "unverified" for c in p.capabilities)
        )
        tot_dem = matched = shortage = extra_av = 0
        sup_elig: set[str] = set()
        sup_used: set[str] = set()
        for ws, rank_map in dem_rw[ck].items():
            ck_wids = req_wids[(ck, ws)]
            rem: dict[str, int] = {}
            for _, pid in vp:
                base_hroom = ctx.hroom.get((pid, ws), 0)
                if base_hroom <= 0:
                    rem[pid] = 0
                    continue
                row = ctx.by_pw.get((pid, ws))
                non_ck_used = (
                    sum(pct for wid, pct in row.work_loads if wid not in ck_wids)
                    if row is not None
                    else 0
                )
                rem[pid] = max(0, base_hroom - non_ck_used)
            min_rk, max_rk = min(rank_map), max(rank_map)
            sup_elig.update(pid for p_rk, pid in vp if p_rk >= min_rk)
            for rk in sorted(rank_map, reverse=True):
                need = rank_map[rk]
                tot_dem += need
                for p_rk, pid in vp:
                    if p_rk >= rk and rem[pid] > 0 and need > 0:
                        take = min(need, rem[pid])
                        need -= take
                        rem[pid] -= take
                        matched += take
                        sup_used.add(pid)
                shortage += need
            for p_rk, pid in vp:
                if p_rk >= max_rk and rem[pid] > 0:
                    extra_av += rem[pid]
                    sup_used.add(pid)
        bns.append(
            CapabilityBottleneck(
                ck,
                tot_dem,
                matched + extra_av,
                shortage,
                shortage > 0,
                nom_d[ck],
                tuple(sorted(dem_p[ck])),
                tuple(sorted(sup_elig)),
                tuple(sorted(sup_used)),
            )
        )
    return WorkloadProjection(
        ctx.rows,
        tuple(sums),
        tuple(bns),
        tuple(idles),
        sum(r.committed_work_percent for r in ctx.rows),
        sum(r.total_load_percent for r in ctx.rows),
    )


def _topo(
    nids: dict[str, WorkNode], edges: Sequence[tuple[str, str, str]]
) -> tuple[list[str], dict[str, list[tuple[str, str]]]]:
    indeg, adj = dict.fromkeys(nids, 0), defaultdict(list)
    for s, d, k in sorted(set(edges)):
        if s in nids and d in nids and s != d:
            adj[s].append((d, k))
            indeg[d] += 1
    q, topo = deque(sorted(w for w, d in indeg.items() if d == 0)), []
    while q:
        topo.append(u := q.popleft())
        for v, _ in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    return topo, adj


def _reaches(adj: dict[str, list[str]], src: str, dst: str) -> bool:
    seen, stk = {src}, [src]
    while stk:
        if (u := stk.pop()) == dst:
            return True
        for v in adj.get(u, ()):
            if v not in seen:
                seen.add(v)
                stk.append(v)
    return False


def _merge_acyclic(
    wmap: dict[str, WorkNode],
    base: Sequence[tuple[str, str, str]],
    extra: Sequence[tuple[str, str, bool]],
    extra_kind: str = "finish_to_start",
) -> list[tuple[str, str, str]]:
    comb, adj = list(base), defaultdict(list)
    for s, d, _ in base:
        adj[s].append(d)
    for u, v, rev in extra:
        if u not in wmap or v not in wmap or u == v:
            continue
        if not _reaches(adj, v, u):
            comb.append((u, v, extra_kind))
            adj[u].append(v)
        elif rev and not _reaches(adj, u, v):
            comb.append((v, u, extra_kind))
            adj[v].append(u)
    return comb


def _dur(w: WorkNode) -> int:
    return max(1, (w.window_end - w.window_start).days + 1)


def _cpm(
    wmap: dict[str, WorkNode],
    edges: Sequence[tuple[str, str, str]],
    required_nodes: Collection[str] | None = None,
) -> tuple[tuple[str, ...], int, bool]:
    if not wmap:
        return (), 0, False
    if any(s == d for s, d, _ in edges if s in wmap):
        return (), 0, True
    topo, adj = _topo(wmap, edges)
    if len(topo) != len(wmap):
        return (), 0, True
    req = set(wmap if required_nodes is None else required_nodes)
    es, ef, pred, has_req = (
        dict.fromkeys(wmap, 0),
        {w: _dur(x) for w, x in wmap.items()},
        dict.fromkeys(wmap),
        {w: w in req for w in wmap},
    )
    for u in topo:
        for v, k in adj[u]:
            cand = ef[u] if k == "finish_to_start" else es[u]
            u_req = has_req[u]
            if cand > es[v] or (cand == es[v] and u_req and not has_req[v]):
                es[v], ef[v], pred[v] = cand, cand + _dur(wmap[v]), u
                has_req[v] = (v in req) or u_req
            elif cand == es[v] and u_req:
                has_req[v] = True
    eligible = [w for w in wmap if has_req[w]] or list(wmap)
    mef = max(ef[w] for w in eligible)
    cur: str | None = min(w for w in eligible if ef[w] == mef)
    path: list[str] = []
    while cur is not None:
        path.append(cur)
        cur = pred[cur]
    return tuple(reversed(path)), mef, False


def _res_pairs(
    wmap: dict[str, WorkNode],
    comms: tuple[CommitmentEdge, ...],
    rcs: tuple[ResourceConflictEdge, ...],
) -> list[tuple[str, str, bool]]:
    ov_p = {(rc.work_a, rc.work_b) for rc in rcs if rc.overloaded}
    by_pw: dict[str, dict[str, tuple[date, date]]] = defaultdict(dict)
    for c in comms:
        if c.work_id in wmap:
            cur = by_pw[c.person_id].get(c.work_id)
            by_pw[c.person_id][c.work_id] = (
                (c.start_date, c.end_date)
                if cur is None
                else (min(cur[0], c.start_date), max(cur[1], c.end_date))
            )
    pairs: list[tuple[str, str, bool]] = []
    for pid in sorted(by_pw):
        sp = by_pw[pid]
        ord_w = sorted(
            sp, key=lambda w: (sp[w][0], wmap[w].window_start, wmap[w].window_end, w)
        )
        for i, u in enumerate(ord_w):
            for v in ord_w[i + 1 :]:
                is_ov = ((u, v) if u < v else (v, u)) in ov_p
                if is_ov or sp[u][1] < sp[v][0]:
                    pairs.append((u, v, is_ov))
    return pairs


def _wa_keys(people: Sequence[PersonNode]) -> frozenset[tuple[str, date]]:
    return frozenset(
        (p.person_id, wa.week_start) for p in people for wa in p.weekly_availability
    )


def _conflicts_from_rows(
    rows: Sequence[PersonWeekLoad],
    allow_elastic: bool,
    has_wa: frozenset[tuple[str, date]],
    ext_works_pw: Mapping[tuple[str, date], Collection[str]] | None = None,
) -> tuple[ResourceConflictEdge, ...]:
    out = []
    for r in sorted(rows, key=lambda x: (x.person_id, x.week_start)):
        in_wids = [wid for wid, _ in r.work_loads]
        in_set = set(in_wids)
        ext_wids = (
            sorted(
                wid
                for wid in ext_works_pw.get((r.person_id, r.week_start), ())
                if wid not in in_set
            )
            if ext_works_pw
            else []
        )
        if not in_wids or (len(in_wids) + len(ext_wids)) < 2:
            continue
        cap = (
            (r.elastic_cap_percent if allow_elastic else r.regular_cap_percent)
            if (r.person_id, r.week_start) in has_wa
            else 100
        )
        pairs = [
            (in_wids[i], in_wids[j])
            for i in range(len(in_wids))
            for j in range(i + 1, len(in_wids))
        ]
        for wid in in_wids:
            for ewid in ext_wids:
                pairs.append((wid, ewid) if wid < ewid else (ewid, wid))
        for wa_id, wb_id in sorted(set(pairs)):
            out.append(
                ResourceConflictEdge(
                    wa_id,
                    wb_id,
                    r.person_id,
                    r.week_start,
                    r.total_load_percent,
                    cap,
                    r.is_overloaded,
                )
            )
    return tuple(out)


def _dep(graph: WorldGraph, ctx: _Ctx) -> DependencyProjection:
    wmap, pids = {w.work_id: w for w in ctx.works}, {p.person_id for p in ctx.people}
    wdeps = tuple(
        sorted(
            (
                r
                for r in graph.relations
                if r.relation_type == "work_dependency"
                and r.source_id in wmap
                and r.target_id in wmap
            ),
            key=lambda r: (r.source_id, r.target_id, r.relation_id),
        )
    )
    pcoll = tuple(
        sorted(
            (
                r
                for r in graph.relations
                if r.relation_type == "person_collaboration"
                and r.work_id in wmap
                and r.source_id in pids
                and r.target_id in pids
            ),
            key=lambda r: (r.work_id or "", r.source_id, r.target_id, r.relation_id),
        )
    )
    confs = _conflicts_from_rows(
        ctx.rows, ctx.sc.allow_elastic, _wa_keys(ctx.people), ctx.ext_works_pw
    )
    ledges: list[tuple[str, str, str]] = [
        (r.source_id, r.target_id, r.kind) for r in wdeps
    ]
    lp, ld, cyc = _cpm(wmap, ledges)
    if cyc:
        return DependencyProjection(wdeps, pcoll, confs, lp, ld, (), 0, True)
    all_wmap = {
        **{w.work_id: w for w in graph.external_works},
        **{w.work_id: w for w in graph.works},
    }
    ov_ext_wpw = {
        (wid, rc.person_id, rc.week_start)
        for rc in confs
        if rc.overloaded
        for wid in (rc.work_a, rc.work_b)
        if wid not in wmap and wid in all_wmap
    }
    if ov_ext_wpw:
        rcp_wmap = {**wmap, **{wid: all_wmap[wid] for wid, _, _ in ov_ext_wpw}}
        ext_comms = tuple(
            sorted(
                (
                    c
                    for c in graph.all_commitments()
                    if c.allocation_percent > 0
                    and any(
                        (c.work_id, c.person_id, ws) in ov_ext_wpw
                        for ws in iter_weeks(c.start_date, c.end_date)
                    )
                ),
                key=lambda c: (c.work_id, c.person_id, c.start_date, c.commitment_id),
            )
        )
        res_pairs = [
            (u, v, rev)
            for u, v, rev in _res_pairs(rcp_wmap, (*ctx.comms, *ext_comms), confs)
            if u in wmap or v in wmap
        ]
    else:
        rcp_wmap = wmap
        res_pairs = _res_pairs(wmap, ctx.comms, confs)
    rp, rd, rcyc = _cpm(
        rcp_wmap,
        _merge_acyclic(rcp_wmap, ledges, res_pairs),
        required_nodes=wmap,
    )
    return DependencyProjection(wdeps, pcoll, confs, lp, ld, rp, rd, cyc or rcyc)


def project_schedule(
    graph: WorldGraph, scope: ProjectionScope | None = None
) -> ScheduleProjection:
    """Project Goal -> Work -> Person schedule, milestones, and delivery dates."""
    return _sched(_ctx(graph, scope))


def project_workload(
    graph: WorldGraph, scope: ProjectionScope | None = None
) -> WorkloadProjection:
    """Project weekly loads, free windows, capability bottlenecks, and idle talent."""
    return _work(_ctx(graph, scope))


def project_dependency(
    graph: WorldGraph, scope: ProjectionScope | None = None
) -> DependencyProjection:
    """Project work dependencies, collaborations, live resource conflicts, and CPM."""
    return _dep(graph, _ctx(graph, scope))


def _is_inv(r: RelationEdge, works: dict[str, WorkNode]) -> bool:
    s, d = works.get(r.source_id), works.get(r.target_id)
    if s is None or d is None:
        return False
    return (
        d.window_start <= s.window_end
        if r.kind == "finish_to_start"
        else d.window_start < s.window_start
    )


def _cyclic_sccs(
    wmap: dict[str, WorkNode], wdeps: tuple[RelationEdge, ...]
) -> tuple[tuple[str, ...], ...]:
    adj_s: dict[str, set[str]] = defaultdict(set)
    for r in wdeps:
        if r.source_id in wmap and r.target_id in wmap:
            adj_s[r.source_id].add(r.target_id)
    adj = {k: sorted(v) for k, v in adj_s.items()}
    return tuple(_tarjan_cycles(sorted(wmap), adj))


def _record_rcs(
    acc: dict[tuple[str, date, str, str], ResourceConflictEdge],
    rcs: Sequence[ResourceConflictEdge],
) -> None:
    for rc in rcs:
        k_rc = (rc.person_id, rc.week_start, rc.work_a, rc.work_b)
        prev = acc.get(k_rc)
        if prev is None or (rc.overloaded and not prev.overloaded):
            acc[k_rc] = rc


def _propagate_schedule(
    ctx: _Ctx,
    m_ends: dict[str, date],
    wdeps: tuple[RelationEdge, ...],
    unclipped: frozenset[str] = frozenset(),
    orig_starts: Mapping[str, date] | None = None,
) -> tuple[
    dict[str, date],
    dict[str, list[str]],
    tuple[ResourceConflictEdge, ...],
    frozenset[tuple[str, date]],
    tuple[dict[str, timedelta], ...],
]:
    wmap = {w.work_id: w for w in ctx.works}
    all_wmap = {
        **{w.work_id: w for w in ctx.graph.external_works},
        **{w.work_id: w for w in ctx.graph.works},
    }
    ext_ends = {wid: w.window_end for wid, w in all_wmap.items()}
    for c in ctx.graph.all_commitments():
        if c.work_id in ext_ends and c.end_date > ext_ends[c.work_id]:
            ext_ends[c.work_id] = c.end_date
    eff_s = {wid: w.window_start for wid, w in wmap.items()}
    eff_e = {
        wid: max(w.window_end, m_ends.get(wid, w.window_end)) for wid, w in wmap.items()
    }
    blks: dict[str, set[str]] = defaultdict(set)
    base_edges = [(r.source_id, r.target_id, r.kind) for r in wdeps]
    res_edges: list[tuple[str, str, bool]] = []
    seen_res: set[tuple[str, str]] = set()
    ext_blocks: dict[tuple[str, str], date] = {}
    has_wa = _wa_keys(ctx.people)
    all_rc: dict[tuple[str, date, str, str], ResourceConflictEdge] = {}
    obs_pw: set[tuple[str, date]] = {(r.person_id, r.week_start) for r in ctx.rows}
    step_shifts: list[dict[str, timedelta]] = [{}]
    _record_rcs(
        all_rc,
        _conflicts_from_rows(ctx.rows, ctx.sc.allow_elastic, has_wa, ctx.ext_works_pw),
    )

    for _ in range(max(len(wmap), len(all_wmap)) * 2 + len(ctx.comms) + 4):
        prev_s, prev_e = dict(eff_s), dict(eff_e)
        for (ext_w, in_w), req_s in ext_blocks.items():
            if req_s > eff_s[in_w]:
                eff_e[in_w] = req_s + timedelta(days=(eff_e[in_w] - eff_s[in_w]).days)
                eff_s[in_w] = req_s
                blks[in_w].add(ext_w)
        topo, adj = _topo(
            wmap, _merge_acyclic(wmap, base_edges, res_edges, "resource_week")
        )
        for u in topo:
            for v, k in adj[u]:
                if k == "resource_week":
                    req_s = week_start(eff_e[u]) + timedelta(days=7)
                elif k == "finish_to_start":
                    req_s = eff_e[u] + timedelta(days=1)
                else:
                    req_s = eff_s[u]
                if req_s > eff_s[v]:
                    eff_e[v] = req_s + timedelta(days=(eff_e[v] - eff_s[v]).days)
                    eff_s[v] = req_s
                    blks[v].add(u)
        shifts = {
            wid: d for wid, w in wmap.items() if (d := eff_s[wid] - w.window_start)
        }
        if shifts != step_shifts[-1]:
            step_shifts.append(shifts)
        eff_comms = tuple(
            CommitmentEdge(
                c.commitment_id,
                c.person_id,
                c.work_id,
                c.allocation_percent,
                c.start_date + (eff_s[c.work_id] - wmap[c.work_id].window_start),
                c.end_date + (eff_s[c.work_id] - wmap[c.work_id].window_start),
                c.role_in_work,
            )
            for c in ctx.comms
        )
        rows, _, _, _, step_ext_works = _week_load_rows(
            ctx.graph,
            ctx.people,
            eff_comms,
            ctx.sc,
            unclipped,
            include_clipped_ext=ctx.full_ext,
        )
        obs_pw.update((r.person_id, r.week_start) for r in rows)
        rcs = _conflicts_from_rows(rows, ctx.sc.allow_elastic, has_wa, step_ext_works)
        _record_rcs(all_rc, rcs)
        added = False
        for rc in rcs:
            if not rc.overloaded:
                continue
            a_in, b_in = rc.work_a in wmap, rc.work_b in wmap
            if a_in and b_in:
                wa, wb = wmap[rc.work_a], wmap[rc.work_b]
                ka = (eff_s[rc.work_a], wa.window_start, rc.work_a)
                kb = (eff_s[rc.work_b], wb.window_start, rc.work_b)
                u, v = (rc.work_a, rc.work_b) if ka <= kb else (rc.work_b, rc.work_a)
                if (u, v) not in seen_res and (v, u) not in seen_res:
                    seen_res.add((u, v))
                    res_edges.append((u, v, True))
                    added = True
            elif a_in or b_in:
                in_w, ext_w = (rc.work_a, rc.work_b) if a_in else (rc.work_b, rc.work_a)
                if (ext_node := all_wmap.get(ext_w)) is None:
                    continue
                in_node = wmap[in_w]
                k_ext = (ext_node.window_start, ext_node.window_start, ext_w)
                k_in = (eff_s[in_w], in_node.window_start, in_w)
                in_moved = eff_s[in_w] > in_node.window_start or (
                    orig_starts is not None
                    and (in_w not in orig_starts or eff_s[in_w] != orig_starts[in_w])
                )
                if k_ext <= k_in or in_moved:
                    # Compensate negative commitment-to-window offsets so the
                    # shifted commitment itself clears the fixed external week.
                    min_offset = min(
                        (
                            ec.start_date - eff_s[in_w]
                            for ec in eff_comms
                            if ec.work_id == in_w
                            and ec.person_id == rc.person_id
                            and ec.allocation_percent > 0
                            and rc.week_start in iter_weeks(ec.start_date, ec.end_date)
                        ),
                        default=timedelta(0),
                    )
                    req_s = (
                        week_start(ext_ends[ext_w])
                        + timedelta(days=7)
                        - min(timedelta(0), min_offset)
                    )
                    prev_req = ext_blocks.get((ext_w, in_w))
                    if req_s > eff_s[in_w] and (prev_req is None or req_s > prev_req):
                        ext_blocks[(ext_w, in_w)] = req_s
                        added = True
        if not added and eff_s == prev_s and eff_e == prev_e:
            break
    return (
        eff_e,
        {k: sorted(v) for k, v in blks.items()},
        tuple(all_rc.values()),
        frozenset(obs_pw),
        tuple(step_shifts),
    )


def _chains(edges: list[tuple[str, str]]) -> tuple[tuple[str, ...], ...]:
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = defaultdict(int)
    nodes: set[str] = set()
    for u, v in sorted(set(edges)):
        adj[u].append(v)
        indeg[v] += 1
        nodes.update((u, v))
    out: list[tuple[str, ...]] = []

    def _dfs(cur: str, path: list[str]) -> None:
        nxts = [nxt for nxt in adj.get(cur, ()) if nxt not in path]
        if not nxts and len(path) >= 2:
            out.append(tuple(path))
        for nxt in nxts:
            _dfs(nxt, [*path, nxt])

    for s in sorted(n for n in nodes if indeg[n] == 0) or sorted(nodes):
        _dfs(s, [s])
    return tuple(sorted(set(out)))


def _eval_common_risks(
    ctx: _Ctx,
    step_shifts: tuple[dict[str, timedelta], ...],
    common_pw: frozenset[tuple[str, date]],
    unclipped: frozenset[str],
) -> tuple[frozenset[tuple[str, date]], frozenset[tuple[str, date]]]:
    if not common_pw:
        return frozenset(), frozenset()
    wids = {w.work_id for w in ctx.works}
    pids = {p.person_id for p in ctx.people}
    base_comms = tuple(
        sorted(
            (
                c
                for c in ctx.graph.all_commitments()
                if c.work_id in wids and c.person_id in pids
            ),
            key=lambda c: (c.work_id, c.person_id, c.start_date, c.commitment_id),
        )
    )
    ov: set[tuple[str, date]] = set()
    ins: set[tuple[str, date]] = set()
    for shifts in step_shifts:
        shifted = (
            tuple(
                CommitmentEdge(
                    c.commitment_id,
                    c.person_id,
                    c.work_id,
                    c.allocation_percent,
                    c.start_date + d,
                    c.end_date + d,
                    c.role_in_work,
                )
                if (d := shifts.get(c.work_id))
                else c
                for c in base_comms
            )
            if shifts
            else base_comms
        )
        rows, _, _, step_ins, _ = _week_load_rows(
            ctx.graph,
            ctx.people,
            shifted,
            ctx.sc,
            unclipped,
            extra_pw=common_pw,
            include_clipped_ext=ctx.full_ext,
        )
        ov.update(
            (r.person_id, r.week_start)
            for r in rows
            if r.is_overloaded and (r.person_id, r.week_start) in common_pw
        )
        ins.update(pw for pw in step_ins if pw in common_pw)
    return frozenset(ov), frozenset(ins)


def diff_impact(
    before_graph: WorldGraph,
    after_graph: WorldGraph,
    scope: ProjectionScope | None = None,
) -> ImpactDiff:
    """Compare before/after graphs and compute cascading delays and new blockers."""
    seed_bc = _ctx(before_graph, scope)
    t_wids = frozenset(w.work_id for w in seed_bc.works)
    t_gids = frozenset(g.goal_id for g in seed_bc.goals)
    bc = _ctx(before_graph, scope, t_wids, t_gids, include_clipped_ext=True)
    ac = _ctx(after_graph, scope, t_wids, t_gids, include_clipped_ext=True)
    bs, bd = _sched(bc, t_wids), _dep(before_graph, bc)
    as_, ad = _sched(ac, t_wids), _dep(after_graph, ac)
    bwm, awm = {w.work_id: w for w in bc.works}, {w.work_id: w for w in ac.works}
    be_map = {ws.work_id: ws.milestone_end for gs in bs.goals for ws in gs.works}
    ae_map = {ws.work_id: ws.milestone_end for gs in as_.goals for ws in gs.works}

    b_eff, b_blk, b_rcs, obs_b, b_shifts = _propagate_schedule(
        bc, be_map, bd.work_dependencies, t_wids
    )
    a_eff, a_blk, a_rcs, obs_a, a_shifts = _propagate_schedule(
        ac,
        ae_map,
        ad.work_dependencies,
        t_wids,
        orig_starts={wid: w.window_start for wid, w in bwm.items()},
    )
    common_pw = obs_b | obs_a
    ov_b, ins_b = _eval_common_risks(bc, b_shifts, common_pw, t_wids)
    ov_a, ins_a = _eval_common_risks(ac, a_shifts, common_pw, t_wids)
    new_over = tuple(sorted(ov_a - ov_b))
    new_ins = tuple(sorted(ins_a - ins_b))
    b_act, a_act = (
        {p.person_id for p in bc.people if p.active},
        {p.person_id for p in ac.people if p.active},
    )
    in_b = {(c.person_id, c.work_id) for c in bc.comms if c.person_id not in b_act}
    in_a = {(c.person_id, c.work_id) for c in ac.comms if c.person_id not in a_act}
    new_inact = tuple(sorted(in_a - in_b))
    inv_b = {r.relation_id for r in bd.work_dependencies if _is_inv(r, bwm)}
    inv_a = {r.relation_id for r in ad.work_dependencies if _is_inv(r, awm)}
    new_inv = tuple(sorted(inv_a - inv_b))
    new_cyc = tuple(
        sorted(
            set(_cyclic_sccs(awm, ad.work_dependencies))
            - set(_cyclic_sccs(bwm, bd.work_dependencies))
        )
    )

    b_rc = {
        (rc.person_id, rc.week_start, rc.work_a, rc.work_b): rc.overloaded
        for rc in b_rcs
    }
    new_rc_pw: dict[tuple[str, date], list[ResourceConflictEdge]] = defaultdict(list)
    for rc in a_rcs:
        prev = b_rc.get((rc.person_id, rc.week_start, rc.work_a, rc.work_b))
        if prev is None or (rc.overloaded and not prev):
            new_rc_pw[(rc.person_id, rc.week_start)].append(rc)

    w_impacts, new_aff = [], set()
    for wid, wn in sorted(awm.items()):
        be, bef = be_map.get(wid), b_eff.get(wid)
        ae, aef = ae_map.get(wid, wn.window_end), a_eff.get(wid, wn.window_end)
        direct = max(0, (ae - be).days) if be is not None else 0
        cascade = max(direct, (aef - bef).days) if bef is not None else 0
        if cascade > 0:
            new_aff.add(wid)
        w_impacts.append(
            WorkImpact(
                wid,
                wn.goal_id,
                direct,
                cascade,
                aef,
                tuple(sorted(set(a_blk.get(wid, ())))),
            )
        )

    bg_map = {g.goal_id: g for g in bs.goals}
    b_eff_g: dict[str, list[date]] = defaultdict(list)
    for wid, wn in bwm.items():
        b_eff_g[wn.goal_id].append(b_eff.get(wid, wn.window_end))
    eff_g: dict[str, list[date]] = defaultdict(list)
    for wi in w_impacts:
        eff_g[wi.goal_id].append(wi.after_effective_end)
    g_impacts = []
    for ag in as_.goals:
        bg = bg_map.get(ag.goal_id)
        bd_d = (
            max([bg.projected_delivery_date, *b_eff_g.get(ag.goal_id, ())])
            if bg is not None
            else ag.target_end
        )
        aed = max([ag.projected_delivery_date, *eff_g.get(ag.goal_id, ())])
        g_impacts.append(GoalImpact(ag.goal_id, bd_d, aed, max(0, (aed - bd_d).days)))

    b_blk_e = {(u, v) for v, us in b_blk.items() for u in us} | {
        (r.source_id, r.target_id)
        for r in bd.work_dependencies
        if r.relation_id in inv_b
    }
    inv_set = set(new_inv)
    l_edges = [
        (r.source_id, r.target_id)
        for r in ad.work_dependencies
        if r.relation_id in inv_set
        or (
            r.source_id in a_blk.get(r.target_id, ())
            and (r.target_id in new_aff or (r.source_id, r.target_id) not in b_blk_e)
        )
    ]
    l_chains = tuple(sorted(set(_chains(l_edges)) | set(new_cyc)))
    rc_chains = [
        ResourceConflictChain(
            pid,
            ws,
            tuple(sorted({rc.work_a for rc in rcs} | {rc.work_b for rc in rcs})),
            max(rc.combined_load_percent for rc in rcs),
            min(rc.cap_percent for rc in rcs),
            any(rc.overloaded for rc in rcs),
        )
        for (pid, ws), rcs in sorted(new_rc_pw.items())
    ]
    return ImpactDiff(
        tuple(w_impacts),
        tuple(g_impacts),
        max((wi.cascade_delay_days for wi in w_impacts), default=0),
        l_chains,
        tuple(rc_chains),
        new_over,
        new_inact,
        new_inv,
        new_cyc,
        new_ins,
    )
