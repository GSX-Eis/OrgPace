"""Deterministic constraint validator for the pure in-memory scheduling microkernel."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Literal

from .types import (
    CapabilityRequirement,
    CommitmentEdge,
    PersonNode,
    RelationEdge,
    WorkNode,
    WorldGraph,
    iter_weeks,
)

Verdict = Literal["feasible", "infeasible", "insufficient_data"]
FindingSeverity = Literal["hard_infeasible", "hard_insufficient_data", "soft_risk"]
DetailValue = str | int | float | bool
_Details = tuple[tuple[str, DetailValue], ...]
_MENTOR_KINDS = frozenset({"mentor_review", "co_create"})
_HI: FindingSeverity = "hard_infeasible"
_HD: FindingSeverity = "hard_insufficient_data"
_SR: FindingSeverity = "soft_risk"


@dataclass(frozen=True, slots=True)
class ValidationFinding:
    code: str
    severity: FindingSeverity
    message: str
    person_id: str | None = None
    work_id: str | None = None
    goal_id: str | None = None
    week_start: date | None = None
    details: _Details = ()


@dataclass(frozen=True, slots=True)
class ValidationReport:
    verdict: Verdict
    hard_findings: tuple[ValidationFinding, ...] = ()
    soft_risks: tuple[ValidationFinding, ...] = ()

    @property
    def is_feasible(self) -> bool:
        return self.verdict == "feasible"

    @property
    def hard_violation_count(self) -> int:
        return len(self.hard_findings)


_VF = ValidationFinding


def _tarjan_cycles(
    nodes: list[str], adj: dict[str, list[str]]
) -> list[tuple[str, ...]]:
    idx, indices, low, on_stk, stk, out = 0, {}, {}, set(), [], []
    for start in nodes:
        if start in indices:
            continue
        call: list[tuple[str, int]] = [(start, 0)]
        indices[start] = low[start] = idx
        idx += 1
        stk.append(start)
        on_stk.add(start)
        while call:
            v, ni = call[-1]
            nbrs = adj.get(v, [])
            if ni < len(nbrs):
                call[-1] = (v, ni + 1)
                w = nbrs[ni]
                if w not in indices:
                    indices[w] = low[w] = idx
                    idx += 1
                    stk.append(w)
                    on_stk.add(w)
                    call.append((w, 0))
                elif w in on_stk:
                    low[v] = min(low[v], indices[w])
            else:
                call.pop()
                if call:
                    low[call[-1][0]] = min(low[call[-1][0]], low[v])
                if low[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        u = stk.pop()
                        on_stk.remove(u)
                        comp.append(u)
                        if u == v:
                            break
                    if len(comp) >= 2 or v in adj.get(v, []):
                        out.append(tuple(sorted(comp)))
    return sorted(out)


def _satisfies_cap(g: WorldGraph, p: PersonNode, req: CapabilityRequirement) -> bool:
    return g.person_satisfies_requirement(p, req)


def _kv(**kw: DetailValue) -> _Details:
    return tuple(kw.items())


def _check_deps_and_windows(
    g: WorldGraph,
    wmap: dict[str, WorkNode],
    comms: tuple[CommitmentEdge, ...],
    hard: list[ValidationFinding],
) -> None:
    for w in g.works:
        if w.window_end < w.window_start:
            d = _kv(ws=w.window_start.isoformat(), we=w.window_end.isoformat())
            cd, m = "invalid_time_window", f"Work '{w.work_id}' inverted"
            hard.append(_VF(cd, _HI, m, None, w.work_id, w.goal_id, None, d))
    for c in comms:
        cid, pid, wid = c.commitment_id, c.person_id, c.work_id
        if c.end_date < c.start_date:
            d = _kv(
                commitment_id=cid,
                start=c.start_date.isoformat(),
                end=c.end_date.isoformat(),
            )
            cd, m = "invalid_time_window", f"Comm '{cid}' inverted"
            hard.append(_VF(cd, _HI, m, pid, wid, None, None, d))
        if c.allocation_percent <= 0:
            d = _kv(commitment_id=cid, allocation_percent=c.allocation_percent)
            cd, m = "invalid_allocation", f"Comm '{cid}' <= 0"
            hard.append(_VF(cd, _HI, m, pid, wid, None, None, d))

    nodes: set[str] = set(wmap)
    adj_s: dict[str, set[str]] = defaultdict(set)
    for r in g.relations:
        if r.relation_type != "work_dependency":
            continue
        nodes.update((r.source_id, r.target_id))
        adj_s[r.source_id].add(r.target_id)
        src, dst = wmap.get(r.source_id), wmap.get(r.target_id)
        if src is None or dst is None:
            continue
        fs_bad = r.kind == "finish_to_start" and dst.window_start <= src.window_end
        ss_bad = r.kind == "start_to_start" and dst.window_start < src.window_start
        if fs_bad or ss_bad:
            d = _kv(
                relation_id=r.relation_id,
                kind=r.kind,
                source_work_id=src.work_id,
                target_work_id=dst.work_id,
                source_end=src.window_end.isoformat(),
                target_start=dst.window_start.isoformat(),
            )
            cd, m = (
                "dependency_time_inversion",
                f"{r.kind} '{src.work_id}'->'{dst.work_id}'",
            )
            hard.append(_VF(cd, _HI, m, None, dst.work_id, dst.goal_id, None, d))
    adj = {k: sorted(v) for k, v in adj_s.items()}
    for comp in _tarjan_cycles(sorted(nodes), adj):
        d = _kv(cycle_work_ids=",".join(comp))
        cd, m = "dependency_cycle", f"Cycle: {'->'.join(comp)}"
        hard.append(_VF(cd, _HI, m, None, comp[0], None, None, d))


def _check_decomp(
    works: tuple[WorkNode, ...],
    wmap: dict[str, WorkNode],
    max_works: int,
    max_depth: int,
    hard: list[ValidationFinding],
) -> None:
    cd = "work_decomposition_limit_exceeded"
    counts: dict[str, int] = defaultdict(int)
    for w in works:
        counts[w.goal_id] += 1
    for gid in sorted(counts):
        if counts[gid] > max_works:
            d = _kv(
                reason="max_works_per_goal", work_count=counts[gid], limit=max_works
            )
            hard.append(
                _VF(cd, _HI, f"Goal '{gid}' > {max_works}", None, None, gid, None, d)
            )
    for w in works:
        seen, cur, depth, cyc = {w.work_id}, w.parent_work_id, 1, False
        while cur is not None:
            if cur in seen:
                cyc = True
                break
            seen.add(cur)
            depth += 1
            parent = wmap.get(cur)
            if parent is None:
                break
            cur = parent.parent_work_id
        wid, gid = w.work_id, w.goal_id
        if cyc:
            d = _kv(reason="parent_work_cycle")
            hard.append(
                _VF(cd, _HI, f"Work '{wid}' parent cycle", None, wid, gid, None, d)
            )
        elif depth > max_depth:
            d = _kv(reason="max_work_depth", depth=depth, limit=max_depth)
            m = f"Work '{wid}' depth {depth}>{max_depth}"
            hard.append(_VF(cd, _HI, m, None, wid, gid, None, d))


def _check_capacity(
    pmap: dict[str, PersonNode],
    comms: tuple[CommitmentEdge, ...],
    allow_elastic: bool,
    hard: list[ValidationFinding],
    soft: list[ValidationFinding],
) -> None:
    assigned: dict[tuple[str, date], int] = defaultdict(int)
    for c in comms:
        p = pmap.get(c.person_id)
        if p is None or not p.active:
            why = "missing_person" if p is None else "inactive_person"
            d = _kv(commitment_id=c.commitment_id, reason=why)
            cd, m = "inactive_person_assigned", f"Inactive '{c.person_id}'"
            hard.append(_VF(cd, _HI, m, c.person_id, c.work_id, None, None, d))
            continue
        if c.end_date < c.start_date:
            continue
        pct = c.allocation_percent if c.allocation_percent > 0 else 0
        for ws in iter_weeks(c.start_date, c.end_date):
            assigned[(c.person_id, ws)] += pct

    avail = {
        pid: {wa.week_start: wa for wa in reversed(p.weekly_availability)}
        for pid, p in pmap.items()
    }
    for pid, ws in sorted(assigned):
        wa = avail[pid].get(ws)
        other_val, used_fc = wa.effective_other() if wa is not None else (None, False)
        if wa is None or other_val is None:
            why = (
                "missing_weekly_availability"
                if wa is None
                else "unconfirmed_other_percent"
            )
            cd, m = "insufficient_data", f"Insufficient '{pid}' {ws}"
            hard.append(_VF(cd, _HD, m, pid, None, None, ws, _kv(reason=why)))
            known_load = assigned[(pid, ws)] + (
                wa.external_committed_percent if wa is not None else 0
            )
            cap = (
                (
                    wa.effective_elastic_cap()
                    if allow_elastic
                    else wa.effective_regular_cap()
                )
                if wa is not None
                else 100
            )
            if known_load > cap:
                d = _kv(
                    total_load=known_load,
                    cap=cap,
                    excess_percent=known_load - cap,
                    lower_bound=True,
                )
                hard.append(
                    _VF(
                        "over_capacity",
                        _HI,
                        f"Over '{pid}' {ws}",
                        pid,
                        None,
                        None,
                        ws,
                        d,
                    )
                )
            continue
        if used_fc:
            d = _kv(source=wa.source, forecast_other_percent=other_val)
            cd, m = "forecast_basis_used", f"Forecast '{pid}' {ws}"
            soft.append(_VF(cd, _SR, m, pid, None, None, ws, d))
        load = assigned[(pid, ws)] + other_val + wa.external_committed_percent
        reg = wa.effective_regular_cap()
        cap = wa.effective_elastic_cap() if allow_elastic else reg
        if load > cap:
            d = _kv(total_load=load, cap=cap, excess_percent=load - cap)
            hard.append(
                _VF("over_capacity", _HI, f"Over '{pid}' {ws}", pid, None, None, ws, d)
            )
        elif allow_elastic and load > reg:
            d = _kv(
                total_load=load,
                regular_cap=reg,
                elastic_cap=cap,
                elastic_used_percent=load - reg,
            )
            cd, m = "elastic_quota_used", f"Elastic '{pid}' {ws}"
            soft.append(_VF(cd, _SR, m, pid, None, None, ws, d))


def _find_mentor(
    g: WorldGraph,
    pid: str,
    wid: str,
    req: CapabilityRequirement,
    rel_wids: set[str],
    pmap: dict[str, PersonNode],
    collab: dict[str, list[RelationEdge]],
    comms_pw: dict[tuple[str, str], list[CommitmentEdge]],
) -> str | None:
    p_comms = comms_pw.get((pid, wid), ())
    for rw in sorted(rel_wids):
        for edge in collab.get(rw, ()):
            oid = (
                edge.target_id
                if edge.source_id == pid
                else edge.source_id
                if edge.target_id == pid
                else None
            )
            if oid is None or oid == pid:
                continue
            mentor = pmap.get(oid)
            if (
                mentor is None
                or not mentor.active
                or not _satisfies_cap(g, mentor, req)
            ):
                continue
            mentor_wids = rel_wids if rw == wid else {wid, rw}
            for mw in sorted(mentor_wids):
                for mc in comms_pw.get((oid, mw), ()):
                    if any(
                        max(pc.start_date, mc.start_date)
                        <= min(pc.end_date, mc.end_date)
                        for pc in p_comms
                    ):
                        return oid
    return None


def _check_caps(
    g: WorldGraph,
    pmap: dict[str, PersonNode],
    wmap: dict[str, WorkNode],
    comms: tuple[CommitmentEdge, ...],
    soft: list[ValidationFinding],
) -> None:
    children: dict[str, set[str]] = defaultdict(set)
    for w in g.works:
        if w.parent_work_id is not None:
            children[w.parent_work_id].add(w.work_id)
    collab: dict[str, list[RelationEdge]] = defaultdict(list)
    for r in g.relations:
        if (
            r.relation_type == "person_collaboration"
            and r.kind in _MENTOR_KINDS
            and r.work_id
        ):
            collab[r.work_id].append(r)

    comms_pw: dict[tuple[str, str], list[CommitmentEdge]] = defaultdict(list)
    pairs: set[tuple[str, str]] = set()
    for c in comms:
        p = pmap.get(c.person_id)
        if (
            c.end_date >= c.start_date
            and c.allocation_percent > 0
            and p
            and p.active
            and c.work_id in wmap
        ):
            pair = (c.person_id, c.work_id)
            comms_pw[pair].append(c)
            pairs.add(pair)

    for pid, wid in sorted(pairs):
        person, work = pmap[pid], wmap[wid]
        rel_wids = {wid} | children.get(wid, set())
        if work.parent_work_id is not None:
            rel_wids.add(work.parent_work_id)
        for req in work.required_capabilities:
            if not req.required or _satisfies_cap(g, person, req):
                continue
            mid = _find_mentor(g, pid, wid, req, rel_wids, pmap, collab, comms_pw)
            cd = (
                "unverified_capability_with_mentor"
                if mid
                else "unverified_capability_solo"
            )
            d = _kv(capability_key=req.key, minimum_level=req.minimum_level)
            if mid is not None:
                d = (*d, ("mentor_person_id", mid))
            m = f"Unverified '{req.key}' '{pid}' on '{wid}'"
            soft.append(_VF(cd, _SR, m, pid, wid, work.goal_id, None, d))


def validate(
    graph: WorldGraph,
    *,
    allow_elastic: bool = False,
    max_works_per_goal: int = 30,
    max_work_depth: int = 4,
) -> ValidationReport:
    """Validate WorldGraph against 5 hard invariants and 4 soft risk annotations."""
    pmap = {p.person_id: p for p in graph.people}
    wmap = {w.work_id: w for w in graph.works}
    comms = graph.all_commitments()
    hard: list[ValidationFinding] = []
    soft: list[ValidationFinding] = []

    _check_deps_and_windows(graph, wmap, comms, hard)
    _check_decomp(graph.works, wmap, max_works_per_goal, max_work_depth, hard)
    _check_capacity(pmap, comms, allow_elastic, hard, soft)
    _check_caps(graph, pmap, wmap, comms, soft)

    if any(f.severity == _HI for f in hard):
        verdict: Verdict = "infeasible"
    elif any(f.severity == _HD for f in hard):
        verdict = "insufficient_data"
    else:
        verdict = "feasible"
    return ValidationReport(verdict, tuple(hard), tuple(soft))
