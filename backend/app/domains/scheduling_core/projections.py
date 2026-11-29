"""Pure-function output projections and cascading impact diff for scheduling_core."""

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

from .types import (
    CommitmentEdge,
    GoalNode,
    PersonNode,
    RelationEdge,
    WorkNode,
    WorldGraph,
    iter_weeks,
    week_start,
)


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


@dataclass(frozen=True, slots=True)
class IdleCapabilityPerson:
    person_id: str
    capability_keys: tuple[str, ...]
    free_windows: tuple[tuple[date, int], ...]
    total_free_regular_percent_weeks: int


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


class _Ctx(NamedTuple):
    sc: ProjectionScope
    goals: tuple[GoalNode, ...]
    works: tuple[WorkNode, ...]
    people: tuple[PersonNode, ...]
    comms: tuple[CommitmentEdge, ...]
    rows: tuple[PersonWeekLoad, ...]
    by_pw: dict[tuple[str, date], PersonWeekLoad]
    hroom: dict[tuple[str, date], int]


def _in_w(s: date, e: date, sc: ProjectionScope) -> bool:
    ws, we = sc.window_start, sc.window_end
    return (ws is None or e >= ws) and (we is None or s <= we)


def _clip(s: date, e: date, sc: ProjectionScope) -> tuple[date, ...]:
    cs = max(s, sc.window_start) if sc.window_start else s
    ce = min(e, sc.window_end) if sc.window_end else e
    return iter_weeks(cs, ce)


def _ctx(graph: WorldGraph, scope: ProjectionScope | None) -> _Ctx:
    sc = scope or ProjectionScope()
    gf, pf, pw_f = sc.goal_ids, sc.person_ids, PersonWeekLoad
    g_cand = [g for g in graph.goals if gf is None or g.goal_id in gf]
    gids_c = {g.goal_id for g in g_cand}
    ws = [
        w
        for w in graph.works
        if w.goal_id in gids_c and _in_w(w.window_start, w.window_end, sc)
    ]
    works = tuple(sorted(ws, key=lambda w: (w.goal_id, w.window_start, w.work_id)))
    wids = {w.work_id for w in works}
    active_gids = {w.goal_id for w in works}
    gs = [
        g
        for g in g_cand
        if _in_w(g.target_start, g.target_end, sc) or g.goal_id in active_gids
    ]
    goals = tuple(sorted(gs, key=lambda g: (-g.priority, g.goal_id)))
    ps = [p for p in graph.people if pf is None or p.person_id in pf]
    people = tuple(sorted(ps, key=lambda p: p.person_id))
    pids, all_c = {p.person_id for p in people}, graph.all_commitments()
    cs = [
        c
        for c in all_c
        if c.work_id in wids
        and c.person_id in pids
        and _in_w(c.start_date, c.end_date, sc)
    ]
    comms = tuple(
        sorted(
            cs, key=lambda c: (c.work_id, c.person_id, c.start_date, c.commitment_id)
        )
    )
    in_pw: dict[tuple[str, date], dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    ext_pw: dict[tuple[str, date], int] = defaultdict(int)
    in_cids = {c.commitment_id for c in comms}
    for c in all_c:
        for w in _clip(c.start_date, c.end_date, sc):
            if c.commitment_id in in_cids:
                in_pw[(c.person_id, w)][c.work_id] += c.allocation_percent
            else:
                ext_pw[(c.person_id, w)] += c.allocation_percent
    sws = week_start(sc.window_start) if sc.window_start else None
    swe = week_start(sc.window_end) if sc.window_end else None
    rows, by_pw, hroom = [], {}, {}
    for p in people:
        amap = {wa.week_start: wa for wa in p.weekly_availability}
        cands = {
            w for w in amap if (sws is None or w >= sws) and (swe is None or w <= swe)
        }
        cands.update(w for pid, w in in_pw if pid == p.person_id)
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
            ufc, ov = fc if not ins else False, (tot > cap) if wa else False
            row = pw_f(p.person_id, w, ru, eu, tot, rc, ec, fr, ov, ins, ufc, cw, wl)
            if wa and not ins and other is not None:
                hroom[(p.person_id, w)] = max(0, rc - other - ext_a)
            rows.append(row)
            by_pw[(p.person_id, w)] = row
    return _Ctx(sc, goals, works, people, comms, tuple(rows), by_pw, hroom)


def _sched(ctx: _Ctx) -> ScheduleProjection:
    cbw: dict[str, list[CommitmentEdge]] = defaultdict(list)
    for c in ctx.comms:
        cbw[c.work_id].append(c)
    wbg: dict[str, list[WorkSchedule]] = defaultdict(list)
    tpw = tap = 0
    for w in ctx.works:
        wc = cbw.get(w.work_id, [])
        grp: dict[tuple[str, str], list[ScheduleSegment]] = defaultdict(list)
        for c in wc:
            wks = _clip(c.start_date, c.end_date, ctx.sc)
            seg = ScheduleSegment(
                c.commitment_id, c.start_date, c.end_date, c.allocation_percent, wks
            )
            grp[(c.person_id, c.role_in_work)].append(seg)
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
        ms = min((x.milestone_start for x in gw), default=g.target_start)
        me = max((x.milestone_end for x in gw), default=g.target_end)
        gs.append(GoalSchedule(g.goal_id, g.target_start, g.target_end, ms, me, me, gw))
    return ScheduleProjection(tuple(gs), tpw, tap)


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
        vk = tuple(sorted({c.key for c in p.capabilities if c.status != "unverified"}))
        if p.active and fws and vk:
            idles.append(
                IdleCapabilityPerson(p.person_id, vk, fws, sum(f[1] for f in fws))
            )
    dem_cap: dict[str, int] = defaultdict(int)
    dem_wks: dict[str, set[date]] = defaultdict(set)
    cbw: dict[str, list[CommitmentEdge]] = defaultdict(list)
    for c in ctx.comms:
        cbw[c.work_id].append(c)
    for w in ctx.works:
        if not (ww := _clip(w.window_start, w.window_end, ctx.sc)):
            continue
        if w.allocation_percent is not None:
            wd = w.headcount * w.allocation_percent * len(ww)
        elif wc := cbw.get(w.work_id):
            wd = sum(
                c.allocation_percent * len(_clip(c.start_date, c.end_date, ctx.sc))
                for c in wc
            )
        else:
            wd = w.headcount * 70 * len(ww)
        for req in w.required_capabilities:
            if req.required:
                dem_cap[req.key] += wd
                dem_wks[req.key].update(ww)
    bns = []
    for ck in sorted(dem_cap):
        vp = [
            p
            for p in ctx.people
            if p.active
            and any(c.key == ck and c.status != "unverified" for c in p.capabilities)
        ]
        sup = sum(ctx.hroom.get((p.person_id, ws), 0) for p in vp for ws in dem_wks[ck])
        dem = dem_cap[ck]
        bns.append(CapabilityBottleneck(ck, dem, sup, sh := max(0, dem - sup), sh > 0))
    tc = sum(r.committed_work_percent for r in ctx.rows)
    tp = sum(r.total_load_percent for r in ctx.rows)
    return WorkloadProjection(ctx.rows, tuple(sums), tuple(bns), tuple(idles), tc, tp)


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
    extra: list[tuple[str, str]],
) -> list[tuple[str, str, str]]:
    comb, adj = list(base), defaultdict(list)
    for s, d, _ in base:
        adj[s].append(d)
    for u, v in extra:
        if u in wmap and v in wmap and u != v and not _reaches(adj, v, u):
            comb.append((u, v, "finish_to_start"))
            adj[u].append(v)
    return comb


def _dur(w: WorkNode) -> int:
    return max(1, (w.window_end - w.window_start).days + 1)


def _cpm(
    wmap: dict[str, WorkNode], edges: Sequence[tuple[str, str, str]]
) -> tuple[tuple[str, ...], int, bool]:
    if not wmap:
        return (), 0, False
    if any(s == d for s, d, _ in edges if s in wmap):
        return (), 0, True
    topo, adj = _topo(wmap, edges)
    if len(topo) != len(wmap):
        return (), 0, True
    es, ef, pred = (
        dict.fromkeys(wmap, 0),
        {w: _dur(x) for w, x in wmap.items()},
        dict.fromkeys(wmap),
    )
    for u in topo:
        for v, k in adj[u]:
            if (cand := ef[u] if k == "finish_to_start" else es[u]) > es[v]:
                es[v], ef[v], pred[v] = cand, cand + _dur(wmap[v]), u
    mef = max(ef.values())
    cur: str | None = min(w for w, v in ef.items() if v == mef)
    path: list[str] = []
    while cur is not None:
        path.append(cur)
        cur = pred[cur]
    return tuple(reversed(path)), mef, False


def _res_pairs(
    wmap: dict[str, WorkNode],
    comms: tuple[CommitmentEdge, ...],
    rcs: tuple[ResourceConflictEdge, ...],
) -> list[tuple[str, str]]:
    ov_p = {(rc.work_a, rc.work_b) for rc in rcs if rc.overloaded}
    by_pw: dict[str, dict[str, tuple[date, date]]] = defaultdict(dict)
    for c in comms:
        if c.work_id in wmap:
            cur = by_pw[c.person_id].get(c.work_id)
            sp_c = (
                (c.start_date, c.end_date)
                if cur is None
                else (min(cur[0], c.start_date), max(cur[1], c.end_date))
            )
            by_pw[c.person_id][c.work_id] = sp_c
    pairs: list[tuple[str, str]] = []
    for pid in sorted(by_pw):
        sp = by_pw[pid]
        ord_w = sorted(
            sp, key=lambda w: (sp[w][0], wmap[w].window_start, wmap[w].window_end, w)
        )
        for i, u in enumerate(ord_w):
            for v in ord_w[i + 1 :]:
                if sp[u][1] < sp[v][0] or ((u, v) if u < v else (v, u)) in ov_p:
                    pairs.append((u, v))
    return pairs


def _dep(graph: WorldGraph, ctx: _Ctx) -> DependencyProjection:
    wmap, pids = {w.work_id: w for w in ctx.works}, {p.person_id for p in ctx.people}
    wd_l = [
        r
        for r in graph.relations
        if r.relation_type == "work_dependency"
        and r.source_id in wmap
        and r.target_id in wmap
    ]
    wdeps = tuple(sorted(wd_l, key=lambda r: (r.source_id, r.target_id, r.relation_id)))
    pc_l = [
        r
        for r in graph.relations
        if r.relation_type == "person_collaboration"
        and r.work_id in wmap
        and r.source_id in pids
        and r.target_id in pids
    ]
    pcoll = tuple(
        sorted(
            pc_l,
            key=lambda r: (r.work_id or "", r.source_id, r.target_id, r.relation_id),
        )
    )
    confs_l, rc_f = [], ResourceConflictEdge
    for (pid, ws), r in sorted(ctx.by_pw.items()):
        if len(r.work_loads) >= 2:
            cap = (
                r.elastic_cap_percent if ctx.sc.allow_elastic else r.regular_cap_percent
            )
            wids = [wid for wid, _ in r.work_loads]
            for i, wa_id in enumerate(wids):
                for wb_id in wids[i + 1 :]:
                    confs_l.append(
                        rc_f(
                            wa_id,
                            wb_id,
                            pid,
                            ws,
                            r.total_load_percent,
                            cap,
                            r.is_overloaded,
                        )
                    )
    confs = tuple(confs_l)
    ledges: list[tuple[str, str, str]] = [
        (r.source_id, r.target_id, r.kind) for r in wdeps
    ]
    lp, ld, cyc = _cpm(wmap, ledges)
    if cyc:
        return DependencyProjection(wdeps, pcoll, confs, lp, ld, (), 0, True)
    rp, rd, rcyc = _cpm(
        wmap, _merge_acyclic(wmap, ledges, _res_pairs(wmap, ctx.comms, confs))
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


def _eff_dates(
    wmap: dict[str, WorkNode],
    m_ends: dict[str, date],
    wdeps: tuple[RelationEdge, ...],
    rcs: tuple[ResourceConflictEdge, ...],
) -> tuple[dict[str, date], dict[str, list[str]]]:
    eff_s = {wid: w.window_start for wid, w in wmap.items()}
    eff_e = {
        wid: max(w.window_end, m_ends.get(wid, w.window_end)) for wid, w in wmap.items()
    }
    blks: dict[str, list[str]] = defaultdict(list)
    ov_p = [
        (rc.work_a, rc.work_b)
        if (wmap[rc.work_a].window_start, rc.work_a)
        <= (wmap[rc.work_b].window_start, rc.work_b)
        else (rc.work_b, rc.work_a)
        for rc in rcs
        if rc.overloaded
    ]
    topo, adj = _topo(
        wmap,
        _merge_acyclic(wmap, [(r.source_id, r.target_id, r.kind) for r in wdeps], ov_p),
    )
    for u in topo:
        for v, k in adj[u]:
            req_s = eff_e[u] + timedelta(days=1) if k == "finish_to_start" else eff_s[u]
            if req_s > eff_s[v]:
                eff_e[v] = req_s + timedelta(days=(eff_e[v] - eff_s[v]).days)
                eff_s[v] = req_s
                blks[v].append(u)
    return eff_e, blks


def _chains(
    delayed: set[str], edges: list[tuple[str, str]]
) -> tuple[tuple[str, ...], ...]:
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = defaultdict(int)
    nodes: set[str] = set()
    for u, v in sorted(set(edges)):
        if u in delayed or v in delayed:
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


def diff_impact(
    before_graph: WorldGraph,
    after_graph: WorldGraph,
    scope: ProjectionScope | None = None,
) -> ImpactDiff:
    """Compare before/after graphs and compute cascading delays and new blockers."""
    bc, ac = _ctx(before_graph, scope), _ctx(after_graph, scope)
    bs, bw, bd = _sched(bc), _work(bc), _dep(before_graph, bc)
    as_, aw, ad = _sched(ac), _work(ac), _dep(after_graph, ac)
    bwm, awm = {w.work_id: w for w in bc.works}, {w.work_id: w for w in ac.works}
    be_map = {ws.work_id: ws.milestone_end for gs in bs.goals for ws in gs.works}
    ae_map = {ws.work_id: ws.milestone_end for gs in as_.goals for ws in gs.works}

    ov_b = {(r.person_id, r.week_start) for r in bw.person_weeks if r.is_overloaded}
    ov_a = {(r.person_id, r.week_start) for r in aw.person_weeks if r.is_overloaded}
    b_act, a_act = (
        {p.person_id for p in bc.people if p.active},
        {p.person_id for p in ac.people if p.active},
    )
    in_b = {(c.person_id, c.work_id) for c in bc.comms if c.person_id not in b_act}
    in_a = {(c.person_id, c.work_id) for c in ac.comms if c.person_id not in a_act}
    inv_b = {r.relation_id for r in bd.work_dependencies if _is_inv(r, bwm)}
    inv_a = {r.relation_id for r in ad.work_dependencies if _is_inv(r, awm)}
    new_over, new_inact, new_inv = (
        tuple(sorted(ov_a - ov_b)),
        tuple(sorted(in_a - in_b)),
        tuple(sorted(inv_a - inv_b)),
    )

    b_rc = {
        (rc.person_id, rc.week_start, rc.work_a, rc.work_b): rc.overloaded
        for rc in bd.resource_conflicts
    }
    new_rc_pw: dict[tuple[str, date], list[ResourceConflictEdge]] = defaultdict(list)
    for rc in ad.resource_conflicts:
        prev = b_rc.get((rc.person_id, rc.week_start, rc.work_a, rc.work_b))
        if prev is None or (rc.overloaded and not prev):
            new_rc_pw[(rc.person_id, rc.week_start)].append(rc)

    b_eff, _ = _eff_dates(bwm, be_map, bd.work_dependencies, bd.resource_conflicts)
    a_eff, a_blk = _eff_dates(awm, ae_map, ad.work_dependencies, ad.resource_conflicts)
    w_impacts, affected = [], set()
    for wid, wn in sorted(awm.items()):
        be, bef = be_map.get(wid), b_eff.get(wid)
        ae, aef = ae_map.get(wid, wn.window_end), a_eff.get(wid, wn.window_end)
        direct = max(0, (ae - be).days) if be is not None else 0
        cascade = max(direct, (aef - bef).days) if bef is not None else 0
        if cascade > 0 or a_blk.get(wid):
            affected.add(wid)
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
    b_eff_goal: dict[str, list[date]] = defaultdict(list)
    for wid, wn in bwm.items():
        b_eff_goal[wn.goal_id].append(b_eff.get(wid, wn.window_end))
    eff_goal: dict[str, list[date]] = defaultdict(list)
    for wi in w_impacts:
        eff_goal[wi.goal_id].append(wi.after_effective_end)
    g_impacts = []
    for ag in as_.goals:
        bg = bg_map.get(ag.goal_id)
        bd_d = (
            max([bg.projected_delivery_date, *b_eff_goal.get(ag.goal_id, ())])
            if bg is not None
            else ag.target_end
        )
        aed = max([ag.projected_delivery_date, *eff_goal.get(ag.goal_id, ())])
        g_impacts.append(GoalImpact(ag.goal_id, bd_d, aed, max(0, (aed - bd_d).days)))

    inv_set = set(new_inv)
    l_edges = [
        (r.source_id, r.target_id)
        for r in ad.work_dependencies
        if r.relation_id in inv_set or r.source_id in a_blk.get(r.target_id, ())
    ]
    rc_chains = []
    for (pid, ws), rcs in sorted(new_rc_pw.items()):
        wids = tuple(sorted({rc.work_a for rc in rcs} | {rc.work_b for rc in rcs}))
        cm, capm = (
            max(rc.combined_load_percent for rc in rcs),
            min(rc.cap_percent for rc in rcs),
        )
        rc_chains.append(
            ResourceConflictChain(
                pid, ws, wids, cm, capm, any(rc.overloaded for rc in rcs)
            )
        )
    max_d = max((wi.cascade_delay_days for wi in w_impacts), default=0)
    l_ch = _chains(affected, l_edges)
    return ImpactDiff(
        tuple(w_impacts),
        tuple(g_impacts),
        max_d,
        l_ch,
        tuple(rc_chains),
        new_over,
        new_inact,
        new_inv,
    )
