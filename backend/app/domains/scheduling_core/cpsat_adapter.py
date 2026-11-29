"""Pure in-memory CP-SAT graph solver adapter for scheduling_core."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import partial
from time import perf_counter
from typing import Any, Protocol

from .types import (
    CapabilityRecord,
    CommitmentEdge,
    PersonNode,
    WorkNode,
    WorldGraph,
    iter_weeks,
    week_start,
)


class SolverIncompleteError(RuntimeError):
    """Raised when CP-SAT times out or fails to prove optimality."""


@dataclass(frozen=True, slots=True)
class SolveResult:
    graph: WorldGraph
    filled_work_ids: tuple[str, ...]
    unfilled_work_ids: tuple[str, ...]
    total_delay_weeks: int


class GraphSolverPort(Protocol):
    def solve(
        self,
        graph: WorldGraph,
        *,
        allow_elastic: bool = False,
        max_delay_weeks: int = 8,
        current_week: date | None = None,
        timeout_seconds: float = 10.0,
    ) -> SolveResult: ...


def _check_deadline(deadline: float) -> None:
    if perf_counter() >= deadline:
        raise SolverIncompleteError("CP-SAT time budget exhausted")


def _meets_level(g: WorldGraph, caps: list[CapabilityRecord], min_lvl: str) -> bool:
    if not caps:
        return False
    if not min_lvl:
        return any(g.capability_rank(c.level) >= 0 for c in caps)
    mr = g.capability_rank(min_lvl)
    return mr >= 0 and any(g.capability_rank(c.level) >= mr for c in caps)


def _match_capabilities(g: WorldGraph, p: PersonNode, w: WorkNode) -> int | None:
    if not p.active:
        return None
    by_key: dict[str, list[CapabilityRecord]] = defaultdict(list)
    for cap in p.capabilities:
        if cap.status != "unverified":
            by_key[cap.key].append(cap)
    opt = 0
    for req in w.required_capabilities:
        ok = _meets_level(g, by_key.get(req.key, []), req.minimum_level)
        if req.required and not ok:
            return None
        if not req.required and ok:
            opt += 1
    return opt


def _blocked_by_cycles(graph: WorldGraph) -> set[str]:
    wids = {w.work_id for w in graph.works}
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = dict.fromkeys(wids, 0)
    blocked: set[str] = set()
    for r in graph.relations:
        if r.relation_type != "work_dependency":
            continue
        if r.source_id not in wids:
            if r.target_id in wids:
                blocked.add(r.target_id)
        elif r.target_id in wids:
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
    ws_s, ws_e = week_start(start), week_start(end)
    span = (ws_e - ws_s).days // 7 + 1
    if span >= 2:
        mid = ws_s + timedelta(weeks=span // 2)
        return ((start, mid - timedelta(days=1)), (mid, end))
    return ((start, end),)


def _merge_commitments(
    rows: list[tuple[str, str, int, date, date, str]], existing_ids: set[str]
) -> list[CommitmentEdge]:
    merged: list[tuple[str, str, int, date, date, str]] = []
    prev_idx: dict[tuple[str, str], int] = {}
    for row in sorted(rows, key=lambda r: (r[0], r[3], r[1])):
        wid, pid, alloc, start, end, role = row
        key = (wid, pid)
        idx = prev_idx.get(key)
        if (
            idx is not None
            and merged[idx][2] == alloc
            and merged[idx][5] == role
            and merged[idx][4] + timedelta(days=1) == start
        ):
            merged[idx] = (*merged[idx][:4], end, role)
        else:
            prev_idx[key] = len(merged)
            merged.append(row)
    out: list[CommitmentEdge] = []
    for wid, pid, alloc, start, end, role in merged:
        base = f"sol:{wid}:{pid}:{start.isoformat()}:{end.isoformat()}"
        cid, seq = base, 1
        while cid in existing_ids:
            seq += 1
            cid = f"{base}:{seq}"
        existing_ids.add(cid)
        out.append(CommitmentEdge(cid, pid, wid, alloc, start, end, role))
    return out


class CpSatGraphSolver:
    """Deterministic CP-SAT joint solver operating purely on WorldGraph."""

    def solve(
        self,
        graph: WorldGraph,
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

        cur_ws = week_start(current_week) if current_week is not None else None
        existing = graph.all_commitments()
        existing_ids = {c.commitment_id for c in existing}
        pre_load: dict[tuple[str, date], int] = defaultdict(int)
        pre_wids = {c.work_id for c in existing}
        for c in existing:
            for ws in iter_weeks(c.start_date, c.end_date):
                pre_load[(c.person_id, ws)] += c.allocation_percent

        blocked_wids = _blocked_by_cycles(graph)
        model = cp_model.CpModel()
        selected: dict[str, list[Any]] = defaultdict(list)
        offsets: dict[str, list[tuple[Any, int]]] = defaultdict(list)
        cand_rows: dict[
            str, list[tuple[Any, tuple[str, str, int, date, date, str]]]
        ] = defaultdict(list)
        starts: dict[str, list[Any]] = defaultdict(list)
        ends: dict[str, list[Any]] = defaultdict(list)
        loads: dict[tuple[str, date], list[Any]] = defaultdict(list)
        limits: dict[tuple[str, date], int] = {}
        reg_limits: dict[tuple[str, date], int] = {}
        delays: list[Any] = []
        stays: list[Any] = []
        prefs: list[Any] = []
        max_stays = max_pref = 0

        for w in graph.works:
            check()
            wid = w.work_id
            if wid in blocked_wids:
                continue
            if wid in pre_wids:
                selected[wid].append(model.new_constant(1))
                starts[wid].append(w.window_start.toordinal())
                ends[wid].append(w.window_end.toordinal())
                continue
            alloc = 100 if w.allocation_percent is None else w.allocation_percent
            if w.window_end < w.window_start or w.headcount <= 0 or alloc <= 0:
                continue
            avail_w = 1 + sum(not r.required for r in w.required_capabilities)
            eligible = [
                (p, m)
                for p in graph.people
                if (m := _match_capabilities(graph, p, w)) is not None
            ]
            prior_stays, work_max_pref = len(stays), 0

            for off in range(max_delay_weeks + 1):
                check()
                delta = timedelta(weeks=off)
                ws_d, we_d = w.window_start + delta, w.window_end + delta
                if cur_ws is not None and week_start(ws_d) < cur_ws:
                    continue
                picked = model.new_bool_var(f"{wid}:{off}")
                selected[wid].append(picked)
                offsets[wid].append((picked, off))
                starts[wid].append(ws_d.toordinal() * picked)
                ends[wid].append(we_d.toordinal() * picked)
                delays.append(off * picked)
                prev_people: dict[str, Any] = {}
                off_max_pref = 0
                for first, last in _periods(ws_d, we_d):
                    check()
                    weeks = iter_weeks(first, last)
                    p_vars: dict[str, Any] = {}
                    p_max_pref = 0
                    for person, opt in eligible:
                        check()
                        pid = person.person_id
                        w_rows: list[tuple[date, int, int]] = []
                        min_free: int | None = None
                        for wk in weeks:
                            wa = graph.availability_for_week(pid, wk)
                            other = None if wa is None else wa.effective_other()[0]
                            if wa is None or other is None:
                                min_free = None
                                break
                            fixed = (
                                other
                                + wa.external_committed_percent
                                + pre_load[(pid, wk)]
                            )
                            reg_cap = wa.effective_regular_cap()
                            cap = (
                                wa.effective_elastic_cap() if allow_elastic else reg_cap
                            )
                            avail = cap - fixed
                            if avail < alloc:
                                min_free = None
                                break
                            min_free = (
                                avail if min_free is None else min(min_free, avail)
                            )
                            w_rows.append((wk, avail, reg_cap - fixed))
                        if min_free is None:
                            continue
                        take = model.new_bool_var(f"{wid}:{off}:{first}:{pid}")
                        p_vars[pid] = take
                        score = (min_free - alloc) * avail_w + opt
                        if score:
                            prefs.append(score * take)
                            p_max_pref = max(p_max_pref, score)
                        if (prev := prev_people.get(pid)) is not None:
                            stay = model.new_bool_var(f"stay:{wid}:{off}:{pid}")
                            model.add(stay <= prev)
                            model.add(stay <= take)
                            stays.append(stay)
                        cand_rows[wid].append(
                            (take, (wid, pid, alloc, first, last, w.work_kind))
                        )
                        for wk, avail, reg_avail in w_rows:
                            k = (pid, wk)
                            limits[k] = min(limits.get(k, avail), avail)
                            reg_limits[k] = min(reg_limits.get(k, reg_avail), reg_avail)
                            loads[k].append(alloc * take)
                    check()
                    model.add(sum(p_vars.values()) == w.headcount * picked)
                    prev_people = p_vars
                    off_max_pref += w.headcount * p_max_pref
                work_max_pref = max(work_max_pref, off_max_pref)
            max_pref += work_max_pref
            if len(stays) > prior_stays:
                max_stays += w.headcount
            model.add(sum(selected[wid]) <= 1)

        for rel in graph.relations:
            check()
            if rel.relation_type != "work_dependency":
                continue
            src, dst = rel.source_id, rel.target_id
            if dst not in selected or dst in pre_wids:
                continue
            if src not in selected:
                model.add(sum(selected[dst]) == 0)
                continue
            model.add(sum(selected[src]) >= sum(selected[dst]))
            for picked in selected[dst]:
                if rel.kind == "finish_to_start":
                    model.add(sum(starts[dst]) > sum(ends[src])).only_enforce_if(picked)
                elif rel.kind == "start_to_start":
                    model.add(sum(starts[dst]) >= sum(starts[src])).only_enforce_if(
                        picked
                    )

        elastic_overs: list[Any] = []
        max_elastic = 0
        for k, terms in loads.items():
            check()
            model.add(sum(terms) <= limits[k])
            if allow_elastic and limits[k] > reg_limits[k]:
                max_over = limits[k] - reg_limits[k]
                over = model.new_int_var(0, max_over, f"elastic:{k[0]}:{k[1]}")
                if reg_limits[k] >= 0:
                    model.add(over >= sum(terms) - reg_limits[k])
                else:
                    active = model.new_bool_var(f"elastic_active:{k[0]}:{k[1]}")
                    model.add(sum(terms) == 0).only_enforce_if(active.Not())
                    model.add(over >= sum(terms) - reg_limits[k]).only_enforce_if(
                        active
                    )
                elastic_overs.append(over)
                max_elastic += max_over

        check()
        stay_w = max_pref + 1
        elastic_w = (max_stays + 1) * stay_w
        delay_w = (max_elastic + 1) * elastic_w
        fill_w = (max_delay_weeks * len(graph.works) + 1) * delay_w
        model.maximize(
            fill_w * sum(v for g in selected.values() for v in g)
            - delay_w * sum(delays)
            - elastic_w * sum(elastic_overs)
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
        filled_ids: list[str] = []
        unfilled_ids: list[str] = []
        for w in graph.works:
            wid = w.work_id
            if wid in pre_wids and wid not in blocked_wids:
                filled_ids.append(wid)
                continue
            picked_off = next(
                (o for v, o in offsets.get(wid, ()) if solver.boolean_value(v)), None
            )
            if picked_off is None:
                unfilled_ids.append(wid)
                continue
            filled_ids.append(wid)
            delays_by_wid[wid] = picked_off
            new_rows.extend(r for t, r in cand_rows[wid] if solver.boolean_value(t))

        new_comms = _merge_commitments(new_rows, existing_ids)
        works = tuple(
            replace(
                w,
                window_start=w.window_start + timedelta(weeks=delays_by_wid[w.work_id]),
                window_end=w.window_end + timedelta(weeks=delays_by_wid[w.work_id]),
            )
            if delays_by_wid.get(w.work_id, 0) > 0
            else w
            for w in graph.works
        )
        out = replace(
            graph, works=works, commitments=graph.commitments + tuple(new_comms)
        )
        return SolveResult(
            out, tuple(filled_ids), tuple(unfilled_ids), sum(delays_by_wid.values())
        )
