"""Pure in-memory CP-SAT graph solver adapter for scheduling_core."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import partial
from time import perf_counter
from typing import Any, Protocol

from . import types as st
from .validator import ValidationFinding, validate


class SolverIncompleteError(RuntimeError):
    """Raised when CP-SAT times out or fails to prove optimality."""


@dataclass(frozen=True, slots=True)
class SolveResult:
    graph: st.WorldGraph
    filled_work_ids: tuple[str, ...]
    unfilled_work_ids: tuple[str, ...]
    total_delay_weeks: int

    def filled_subgraph(self) -> st.WorldGraph:
        """Return a WorldGraph restricted to filled works, edges, and commitments."""
        filled = set(self.filled_work_ids)
        g = self.graph
        g_by_id = {c.commitment_id: c for c in g.commitments}
        seen = set(g_by_id)
        sub_people = []
        for p in g.people:
            kept = []
            for c in p.active_commitments:
                if c.commitment_id in seen:
                    continue
                seen.add(c.commitment_id)
                if c.work_id in filled:
                    kept.append(c)
            sub_people.append(replace(p, active_commitments=tuple(kept)))
        return st.WorldGraph(
            people=tuple(sub_people),
            goals=g.goals,
            works=tuple(w for w in g.works if w.work_id in filled),
            relations=tuple(
                r
                for r in g.relations
                if (
                    r.relation_type == "work_dependency"
                    and r.source_id in filled
                    and r.target_id in filled
                )
                or (r.relation_type == "person_collaboration" and r.work_id in filled)
            ),
            commitments=tuple(c for c in g_by_id.values() if c.work_id in filled),
            capability_levels=g.capability_levels,
        )


class GraphSolverPort(Protocol):
    def solve(
        self,
        graph: st.WorldGraph,
        *,
        allow_elastic: bool = False,
        max_delay_weeks: int = 8,
        current_week: date | None = None,
        timeout_seconds: float = 10.0,
    ) -> SolveResult: ...


def _check_deadline(deadline: float) -> None:
    if perf_counter() >= deadline:
        raise SolverIncompleteError("CP-SAT time budget exhausted")


def _meets_level(g: st.WorldGraph, caps: list[st.CapabilityRecord], lvl: str) -> bool:
    if not caps:
        return False
    if not lvl:
        return any(g.capability_rank(c.level) >= 0 for c in caps)
    mr = g.capability_rank(lvl)
    return mr >= 0 and any(g.capability_rank(c.level) >= mr for c in caps)


def _match_caps(g: st.WorldGraph, p: st.PersonNode, w: st.WorkNode) -> int | None:
    if not p.active:
        return None
    by_key: dict[str, list[st.CapabilityRecord]] = defaultdict(list)
    for c in p.capabilities:
        if c.status != "unverified":
            by_key[c.key].append(c)
    opt = 0
    for r in w.required_capabilities:
        ok = _meets_level(g, by_key.get(r.key, []), r.minimum_level)
        if r.required and not ok:
            return None
        if not r.required and ok:
            opt += 1
    return opt


def _blocked_by_cycles(graph: st.WorldGraph) -> set[str]:
    wids = {w.work_id for w in graph.works}
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = dict.fromkeys(wids, 0)
    blocked: set[str] = set()
    for r in graph.relations:
        if r.relation_type != "work_dependency":
            continue
        if r.source_id not in wids and r.target_id in wids:
            blocked.add(r.target_id)
        elif r.source_id in wids and r.target_id in wids:
            adj[r.source_id].append(r.target_id)
            indeg[r.target_id] += 1
    q = [w for w, d in indeg.items() if d == 0 and w not in blocked]
    seen: set[str] = set()
    while q:
        cur = q.pop()
        seen.add(cur)
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0 and nxt not in blocked:
                q.append(nxt)
    return wids - seen


def _periods(start: date, end: date) -> tuple[tuple[date, date], ...]:
    ws_s, ws_e = st.week_start(start), st.week_start(end)
    span = (ws_e - ws_s).days // 7 + 1
    if span >= 2:
        mid = ws_s + timedelta(weeks=span // 2)
        return ((start, mid - timedelta(days=1)), (mid, end))
    return ((start, end),)


def _headroom(
    g: st.WorldGraph, pid: str, wk: date, pre: dict[tuple[str, date], int], el: bool
) -> tuple[int, int] | None:
    wa = g.availability_for_week(pid, wk)
    other = None if wa is None else wa.effective_other()[0]
    if wa is None or other is None:
        return None
    fixed = other + wa.external_committed_percent + pre[(pid, wk)]
    reg = wa.effective_regular_cap()
    return ((wa.effective_elastic_cap() if el else reg) - fixed, reg - fixed)


def _existing_segs(
    g: st.WorldGraph,
    w: st.WorkNode,
    comms: list[st.CommitmentEdge],
    alloc: int,
    pre: dict[tuple[str, date], int],
    el: bool,
) -> tuple[tuple[date, date, frozenset[str]], ...] | None:
    by_p: dict[str, list[tuple[date, date]]] = defaultdict(list)
    for c in comms:
        p = g.person(c.person_id)
        if p is None or _match_caps(g, p, w) is None or c.allocation_percent < alloc:
            return None
        if not (w.window_start <= c.start_date <= c.end_date <= w.window_end):
            return None
        for wk in st.iter_weeks(c.start_date, c.end_date):
            if (hr := _headroom(g, c.person_id, wk, pre, el)) is None or hr[0] < 0:
                return None
        by_p[c.person_id].append((c.start_date, c.end_date))
    merged: dict[str, list[tuple[date, date]]] = {}
    for pid, spans in by_p.items():
        acc: list[tuple[date, date]] = []
        for s, e in sorted(spans):
            if acc and s <= acc[-1][1] + timedelta(days=1):
                acc[-1] = (acc[-1][0], max(acc[-1][1], e))
            else:
                acc.append((s, e))
        merged[pid] = acc
    slots: list[tuple[date, date, frozenset[str]]] = []
    for wk in st.iter_weeks(w.window_start, w.window_end):
        ss, se = max(w.window_start, wk), min(w.window_end, wk + timedelta(days=6))
        pids: set[str] = set()
        for pid, spans in merged.items():
            for ms, me in spans:
                if ms <= se and me >= ss:
                    if ms > ss or me < se:
                        return None
                    pids.add(pid)
        if len(pids) > w.headcount:
            return None
        fs = frozenset(pids)
        if slots and slots[-1][2] == fs:
            slots[-1] = (slots[-1][0], se, fs)
        else:
            slots.append((ss, se, fs))
    out: list[tuple[date, date, frozenset[str]]] = []
    for rs, re_, fs in slots:
        parts = _periods(rs, re_) if len(fs) < w.headcount else ((rs, re_),)
        out.extend((ps, pe, fs) for ps, pe in parts)
    return tuple(out)


def _touches_filled(
    f: ValidationFinding, filled: set[str], filled_pw: set[tuple[str, date]]
) -> bool:
    if f.code == "work_decomposition_limit_exceeded":
        return False
    if f.work_id in filled or (f.person_id, f.week_start) in filled_pw:
        return True
    det = dict(f.details)
    if det.get("source_work_id") in filled or det.get("target_work_id") in filled:
        return True
    cyc = det.get("cycle_work_ids")
    return isinstance(cyc, str) and any(w in filled for w in cyc.split(","))


def _merge_commitments(
    rows: list[tuple[str, str, int, date, date, str]], existing_ids: set[str]
) -> list[st.CommitmentEdge]:
    merged: list[tuple[str, str, int, date, date, str]] = []
    prev_idx: dict[tuple[str, str], int] = {}
    for row in sorted(rows, key=lambda r: (r[0], r[3], r[1])):
        wid, pid, alloc, start, end, role = row
        idx = prev_idx.get((wid, pid))
        if (
            idx is not None
            and merged[idx][2] == alloc
            and merged[idx][5] == role
            and merged[idx][4] + timedelta(days=1) == start
        ):
            merged[idx] = (*merged[idx][:4], end, role)
        else:
            prev_idx[(wid, pid)] = len(merged)
            merged.append(row)
    out: list[st.CommitmentEdge] = []
    for wid, pid, alloc, start, end, role in merged:
        base = f"sol:{wid}:{pid}:{start.isoformat()}:{end.isoformat()}"
        cid, seq = base, 1
        while cid in existing_ids:
            seq += 1
            cid = f"{base}:{seq}"
        existing_ids.add(cid)
        out.append(st.CommitmentEdge(cid, pid, wid, alloc, start, end, role))
    return out


class CpSatGraphSolver:
    """Deterministic CP-SAT joint solver operating purely on WorldGraph."""

    def solve(
        self,
        graph: st.WorldGraph,
        *,
        allow_elastic: bool = False,
        max_delay_weeks: int = 8,
        current_week: date | None = None,
        timeout_seconds: float = 10.0,
    ) -> SolveResult:
        from ortools.sat.python import cp_model

        deadline = perf_counter() + timeout_seconds
        check = partial(_check_deadline, deadline)
        check()
        if not graph.works:
            return SolveResult(graph, (), (), 0)

        cur_ws = st.week_start(current_week) if current_week is not None else None
        existing = graph.all_commitments()
        existing_ids = {c.commitment_id for c in existing}
        pre_load: dict[tuple[str, date], int] = defaultdict(int)
        by_wid: dict[str, list[st.CommitmentEdge]] = defaultdict(list)
        for c in existing:
            by_wid[c.work_id].append(c)
            for ws in st.iter_weeks(c.start_date, c.end_date):
                pre_load[(c.person_id, ws)] += c.allocation_percent

        blocked_wids = _blocked_by_cycles(graph)
        model = cp_model.CpModel()
        sel: dict[str, list[Any]] = defaultdict(list)
        offs: dict[str, list[tuple[Any, int]]] = defaultdict(list)
        crows: dict[str, list[tuple[Any, Any]]] = defaultdict(list)
        starts: dict[str, list[Any]] = defaultdict(list)
        ends: dict[str, list[Any]] = defaultdict(list)
        loads: dict[tuple[str, date], list[Any]] = defaultdict(list)
        limits, rlim = dict[tuple[str, date], int](), dict[tuple[str, date], int]()
        delays, stays, prefs = list[Any](), list[Any](), list[Any]()
        max_stays = max_pref = 0

        def _off_vars(
            w: st.WorkNode,
            off: int,
            segs: tuple[tuple[date, date, frozenset[str]], ...],
            elig: list[tuple[st.PersonNode, int]],
            alloc: int,
            avail_w: int,
        ) -> int:
            if cur_ws and any(
                len(p) < w.headcount and st.week_start(f) < cur_ws for f, _, p in segs
            ):
                return 0
            delta = timedelta(weeks=off)
            ws_d, we_d = w.window_start + delta, w.window_end + delta
            picked = model.new_bool_var(f"{w.work_id}:{off}")
            sel[w.work_id].append(picked)
            offs[w.work_id].append((picked, off))
            starts[w.work_id].append(ws_d.toordinal() * picked)
            ends[w.work_id].append(we_d.toordinal() * picked)
            delays.append(off * picked)
            prev_p: dict[str, Any] = {}
            prev_pre: frozenset[str] = frozenset()
            off_pref = 0
            for idx, (first, last, pre_pids) in enumerate(segs):
                check()
                rem_hc = w.headcount - len(pre_pids)
                weeks = st.iter_weeks(first, last)
                p_vars: dict[str, Any] = {}
                p_pref = 0
                for person, opt in elig if rem_hc > 0 else ():
                    check()
                    pid = person.person_id
                    if pid in pre_pids:
                        continue
                    w_rows: list[tuple[date, int, int]] = []
                    min_free: int | None = None
                    for wk in weeks:
                        hr = _headroom(graph, pid, wk, pre_load, allow_elastic)
                        if hr is None or hr[0] < alloc:
                            min_free = None
                            break
                        min_free = hr[0] if min_free is None else min(min_free, hr[0])
                        w_rows.append((wk, hr[0], hr[1]))
                    if min_free is None:
                        continue
                    take = model.new_bool_var(f"{w.work_id}:{off}:{first}:{pid}")
                    p_vars[pid] = take
                    score = (min_free - alloc) * avail_w + opt
                    if score:
                        prefs.append(score * take)
                        p_pref = max(p_pref, score)
                    if pid in prev_pre:
                        stays.append(take)
                    elif (prev := prev_p.get(pid)) is not None:
                        stay = model.new_bool_var(f"stay:{w.work_id}:{off}:{idx}:{pid}")
                        model.add(stay <= prev)
                        model.add(stay <= take)
                        stays.append(stay)
                    crows[w.work_id].append(
                        (take, (w.work_id, pid, alloc, first, last, w.work_kind))
                    )
                    for wk, avail, reg_av in w_rows:
                        k = (pid, wk)
                        limits[k] = min(limits.get(k, avail), avail)
                        rlim[k] = min(rlim.get(k, reg_av), reg_av)
                        loads[k].append(alloc * take)
                for pid in pre_pids:
                    if (prev := prev_p.get(pid)) is not None:
                        stays.append(prev)
                check()
                model.add(sum(p_vars.values()) == rem_hc * picked)
                prev_p, prev_pre = p_vars, pre_pids
                off_pref += rem_hc * p_pref
            return off_pref

        for w in graph.works:
            check()
            wid = w.work_id
            alloc = 100 if w.allocation_percent is None else w.allocation_percent
            bad = wid in blocked_wids or w.window_end < w.window_start
            if bad or w.headcount <= 0 or alloc <= 0:
                continue
            w_comms = by_wid.get(wid, [])
            base: tuple[tuple[date, date, frozenset[str]], ...]
            if w_comms:
                segs = _existing_segs(graph, w, w_comms, alloc, pre_load, allow_elastic)
                if segs is None:
                    continue
                base = segs
            else:
                base = tuple(
                    (s, e, frozenset[str]())
                    for s, e in _periods(w.window_start, w.window_end)
                )
            avail_w = 1 + sum(not r.required for r in w.required_capabilities)
            elig = [
                (p, m)
                for p in graph.people
                if (m := _match_caps(graph, p, w)) is not None
            ]
            w_pref = w_stay = 0
            for off in (0,) if w_comms else range(max_delay_weeks + 1):
                check()
                dt = timedelta(weeks=off)
                cur_s = tuple((s + dt, e + dt, fs) for s, e, fs in base)
                w_pref = max(w_pref, _off_vars(w, off, cur_s, elig, alloc, avail_w))
                w_stay = max(w_stay, max(0, len(cur_s) - 1) * w.headcount)
            if sel[wid]:
                max_pref += w_pref
                max_stays += w_stay
            model.add(sum(sel[wid]) <= 1)

        wmap = {w.work_id: w for w in graph.works}
        for rel in graph.relations:
            check()
            if rel.relation_type != "work_dependency":
                continue
            src, dst = rel.source_id, rel.target_id
            if src in sel and sel[src] and dst in wmap:
                dst_node = wmap[dst]
                src_node = wmap[src]
                dst_sel: Any = sum(sel[dst]) if dst in sel and sel[dst] else 0
                for v_src, off_src in offs[src]:
                    dt = timedelta(weeks=off_src)
                    inv = (
                        src_node.window_end + dt >= dst_node.window_start
                        if rel.kind == "finish_to_start"
                        else src_node.window_start + dt > dst_node.window_start
                    )
                    if inv:
                        model.add(v_src <= dst_sel)
            if dst not in sel:
                continue
            if src not in sel:
                model.add(sum(sel[dst]) == 0)
                continue
            model.add(sum(sel[src]) >= sum(sel[dst]))
            for picked in sel[dst]:
                if rel.kind == "finish_to_start":
                    model.add(sum(starts[dst]) > sum(ends[src])).only_enforce_if(picked)
                elif rel.kind == "start_to_start":
                    model.add(sum(starts[dst]) >= sum(starts[src])).only_enforce_if(
                        picked
                    )

        overs: list[Any] = []
        max_el = 0
        for k, terms in loads.items():
            check()
            model.add(sum(terms) <= limits[k])
            if allow_elastic and limits[k] > rlim[k]:
                if rlim[k] >= 0:
                    max_over = limits[k] - rlim[k]
                    over = model.new_int_var(0, max_over, f"elastic:{k[0]}:{k[1]}")
                    model.add(over >= sum(terms) - rlim[k])
                    overs.append(over)
                    max_el += max_over
                else:
                    overs.append(sum(terms))
                    max_el += limits[k]

        check()
        stay_w = max_pref + 1
        elastic_w = (max_stays + 1) * stay_w
        delay_w = (max_el + 1) * elastic_w
        fill_w = (max_delay_weeks * len(graph.works) + 1) * delay_w
        model.maximize(
            fill_w * sum(v for g in sel.values() for v in g)
            - delay_w * sum(delays)
            - elastic_w * sum(overs)
            + stay_w * sum(stays)
            + sum(prefs)
        )

        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        rem = deadline - perf_counter()
        if rem <= 0:
            raise SolverIncompleteError("CP-SAT time budget exhausted")
        solver.parameters.max_time_in_seconds = rem
        status = solver.solve(model)
        if status != cp_model.OPTIMAL:
            raise SolverIncompleteError(
                f"CP-SAT did not prove optimality: {solver.status_name(status)}"
            )
        check()

        delays_by_wid: dict[str, int] = {}
        new_rows: list[tuple[str, str, int, date, date, str]] = []
        filled_ids, unfilled_ids = list[str](), list[str]()
        for w in graph.works:
            check()
            wid = w.work_id
            picked_off = next(
                (o for v, o in offs.get(wid, ()) if solver.boolean_value(v)), None
            )
            if picked_off is None:
                unfilled_ids.append(wid)
                continue
            filled_ids.append(wid)
            delays_by_wid[wid] = picked_off
            new_rows.extend(r for t, r in crows[wid] if solver.boolean_value(t))

        new_comms = _merge_commitments(new_rows, existing_ids)
        check()

        def _shift(w: st.WorkNode) -> st.WorkNode:
            if (d := delays_by_wid.get(w.work_id, 0)) <= 0:
                return w
            dt = timedelta(weeks=d)
            return replace(
                w, window_start=w.window_start + dt, window_end=w.window_end + dt
            )

        out = replace(
            graph,
            works=tuple(_shift(w) for w in graph.works),
            commitments=graph.commitments + tuple(new_comms),
        )
        check()
        filled_set = set(filled_ids)
        filled_pw = {
            (c.person_id, ws)
            for c in out.all_commitments()
            if c.work_id in filled_set
            for ws in st.iter_weeks(c.start_date, c.end_date)
        }
        rep = validate(out, allow_elastic=allow_elastic)
        bad_findings = [
            f for f in rep.hard_findings if _touches_filled(f, filled_set, filled_pw)
        ]
        if bad_findings:
            codes = ", ".join(sorted({f.code for f in bad_findings}))
            raise SolverIncompleteError(
                f"Solver output failed post-solve validate: {codes}"
            )
        return SolveResult(
            out, tuple(filled_ids), tuple(unfilled_ids), sum(delays_by_wid.values())
        )
