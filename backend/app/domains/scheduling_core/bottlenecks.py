"""Deterministic, de-departmentalized bottleneck diagnosis for scheduling_core."""

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal

from .types import (
    CapabilityRecord,
    CapabilityRequirement,
    PersonNode,
    WorldGraph,
    iter_weeks,
)

BottleneckReason = Literal["over_capacity", "over_regular_cap"]
MenteeMatchKind = Literal["same_capability", "adjacent_capability"]


@dataclass(frozen=True, slots=True)
class OverloadedPersonWeek:
    person_id: str
    week_start: date
    total_load: int
    regular_cap: int
    elastic_cap: int
    regular_excess_percent: int
    hard_excess_percent: int
    reason: BottleneckReason
    work_ids: tuple[str, ...]
    lower_bound: bool = False


@dataclass(frozen=True, slots=True)
class MenteeCandidate:
    person_id: str
    required_capability: str
    match_kind: MenteeMatchKind
    current_level: str | None
    capability_status: Literal["confirmed", "tentative", "unverified"] | None
    evidence_count: int
    available_weeks: tuple[tuple[date, int], ...]


@dataclass(frozen=True, slots=True)
class DisplaceableCommitment:
    person_id: str
    commitment_id: str
    goal_id: str
    goal_priority: int
    work_id: str
    allocation_percent: int
    overlap_weeks: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class BottleneckDiagnosis:
    target_goal_id: str
    overloaded_people: tuple[OverloadedPersonWeek, ...] = ()
    mentee_candidates: tuple[MenteeCandidate, ...] = ()
    displaceable_commitments: tuple[DisplaceableCommitment, ...] = ()


def _cap_satisfies(
    graph: WorldGraph, cap: CapabilityRecord, req: CapabilityRequirement
) -> bool:
    if (
        cap.key != req.key
        or cap.status == "unverified"
        or cap.level == "needs_support"
        or cap.evidence_count <= 0
    ):
        return False
    min_rank = graph.requirement_min_rank(req.minimum_level)
    return min_rank is not None and graph.capability_rank(cap.level) >= min_rank


def _needs_mentoring(
    graph: WorldGraph, person: PersonNode, reqs: list[CapabilityRequirement]
) -> CapabilityRecord | None:
    """Return best deficient ``CapabilityRecord`` if ``person`` fails any ``req``."""
    key = reqs[0].key
    matching = [c for c in person.capabilities if c.key == key]
    if not matching or all(
        any(_cap_satisfies(graph, c, req) for c in matching) for req in reqs
    ):
        return None
    return max(
        matching,
        key=lambda c: (
            c.status != "unverified",
            c.level != "needs_support",
            graph.capability_rank(c.level),
            c.evidence_count,
            c.level,
        ),
    )


def diagnose_bottlenecks(
    graph: WorldGraph,
    target_goal_id: str,
    *,
    allow_elastic: bool = False,
    adjacent_capabilities: Mapping[str, Collection[str]] | None = None,
) -> BottleneckDiagnosis:
    """Diagnose overloaded people, mentee candidates, and displaceable commitments."""
    gmap = {g.goal_id: g for g in reversed(graph.goals)}
    target_goal = gmap.get(target_goal_id)
    if target_goal is None:
        return BottleneckDiagnosis(target_goal_id=target_goal_id)

    pmap = {p.person_id: p for p in reversed(graph.people)}
    wmap = {w.work_id: w for w in reversed(graph.works)}
    target_wids = {w.work_id for w in wmap.values() if w.goal_id == target_goal_id}
    if not target_wids:
        return BottleneckDiagnosis(target_goal_id=target_goal_id)

    comms = graph.all_commitments()
    assigned: dict[tuple[str, date], int] = defaultdict(int)
    target_pw_works: dict[tuple[str, date], set[str]] = defaultdict(set)
    for c in comms:
        p = pmap.get(c.person_id)
        if p is None or not p.active or c.end_date < c.start_date:
            continue
        pct = max(0, c.allocation_percent)
        for ws in iter_weeks(c.start_date, c.end_date):
            assigned[(c.person_id, ws)] += pct
            if pct > 0 and c.work_id in target_wids:
                target_pw_works[(c.person_id, ws)].add(c.work_id)

    avail = {
        pid: {wa.week_start: wa for wa in reversed(p.weekly_availability)}
        for pid, p in pmap.items()
    }
    overloaded: list[OverloadedPersonWeek] = []
    overloaded_pw: set[tuple[str, date]] = set()
    overloaded_weeks_by_p: dict[str, set[date]] = defaultdict(set)
    bn_reqs: dict[str, dict[date, list[CapabilityRequirement]]] = defaultdict(
        lambda: defaultdict(list)
    )
    bn_req_wids: dict[str, dict[date, set[str]]] = defaultdict(lambda: defaultdict(set))

    for (pid, ws), wids in sorted(target_pw_works.items()):
        wa = avail[pid].get(ws)
        other_val, _ = wa.effective_other() if wa is not None else (None, False)
        is_lb = wa is None or other_val is None
        ext = wa.external_committed_percent if wa is not None else 0
        total_load = assigned[(pid, ws)] + ext + (other_val or 0)
        reg_cap = wa.effective_regular_cap() if wa is not None else 100
        el_cap = wa.effective_elastic_cap() if wa is not None else 100
        hard_cap = el_cap if allow_elastic else reg_cap

        if total_load > hard_cap:
            reason: BottleneckReason = "over_capacity"
            hard_excess = total_load - hard_cap
        elif not is_lb and allow_elastic and total_load > reg_cap:
            reason = "over_regular_cap"
            hard_excess = 0
        else:
            continue

        overloaded.append(
            OverloadedPersonWeek(
                pid,
                ws,
                total_load,
                reg_cap,
                el_cap,
                max(0, total_load - reg_cap),
                hard_excess,
                reason,
                tuple(sorted(wids)),
                is_lb,
            )
        )
        overloaded_pw.add((pid, ws))
        overloaded_weeks_by_p[pid].add(ws)
        for wid in wids:
            if (wk := wmap.get(wid)) is not None:
                for req in wk.required_capabilities:
                    if req.required:
                        bn_reqs[req.key][ws].append(req)
                        bn_req_wids[req.key][ws].add(wid)

    if not overloaded:
        return BottleneckDiagnosis(target_goal_id=target_goal_id)

    active_people = sorted(
        (p for p in pmap.values() if p.active), key=lambda p: p.person_id
    )
    mentees: list[MenteeCandidate] = []

    for req_key in sorted(bn_reqs):
        week_reqs = bn_reqs[req_key]
        explicit_adj = (
            set(adjacent_capabilities.get(req_key, ()))
            if adjacent_capabilities
            else set()
        )
        explicit_adj.discard(req_key)

        for p in active_people:
            verified_caps = {
                c.key
                for c in p.capabilities
                if c.status != "unverified" and c.level != "needs_support"
            }
            has_same = any(c.key == req_key for c in p.capabilities)
            same_w: list[tuple[date, int]] = []
            adj_w: list[tuple[date, int]] = []
            best_rec: CapabilityRecord | None = None

            for ws in sorted(week_reqs):
                if (p.person_id, ws) in overloaded_pw:
                    continue
                wa = avail[p.person_id].get(ws)
                other_val, _ = wa.effective_other() if wa is not None else (None, False)
                if wa is None or other_val is None:
                    continue
                free_pct = wa.effective_regular_cap() - (
                    assigned.get((p.person_id, ws), 0)
                    + other_val
                    + wa.external_committed_percent
                )
                if free_pct <= 0:
                    continue
                if has_same:
                    if (rec := _needs_mentoring(graph, p, week_reqs[ws])) is not None:
                        same_w.append((ws, free_pct))
                        best_rec = rec
                else:
                    src_wids = bn_req_wids[req_key][ws]
                    other_wids = (
                        target_wids if len(src_wids) > 1 else target_wids - src_wids
                    )
                    adj_keys = explicit_adj | {
                        r.key
                        for ow in other_wids
                        for r in wmap[ow].required_capabilities
                        if r.required and r.key != req_key
                    }
                    if verified_caps & adj_keys:
                        adj_w.append((ws, free_pct))

            if same_w and best_rec is not None:
                mentees.append(
                    MenteeCandidate(
                        p.person_id,
                        req_key,
                        "same_capability",
                        best_rec.level,
                        best_rec.status,
                        best_rec.evidence_count,
                        tuple(same_w),
                    )
                )
            elif adj_w:
                mentees.append(
                    MenteeCandidate(
                        p.person_id,
                        req_key,
                        "adjacent_capability",
                        None,
                        None,
                        0,
                        tuple(adj_w),
                    )
                )

    mentees.sort(
        key=lambda m: (
            m.required_capability,
            0 if m.match_kind == "same_capability" else 1,
            m.person_id,
        )
    )

    displaceable: list[DisplaceableCommitment] = []
    for c in comms:
        ov_weeks = overloaded_weeks_by_p.get(c.person_id)
        if not ov_weeks or c.allocation_percent <= 0 or c.end_date < c.start_date:
            continue
        disp_work = wmap.get(c.work_id)
        if disp_work is None or disp_work.goal_id == target_goal_id:
            continue
        other_goal = gmap.get(disp_work.goal_id)
        if other_goal is None or other_goal.priority >= target_goal.priority:
            continue
        overlap = tuple(
            ws for ws in iter_weeks(c.start_date, c.end_date) if ws in ov_weeks
        )
        if overlap:
            displaceable.append(
                DisplaceableCommitment(
                    c.person_id,
                    c.commitment_id,
                    other_goal.goal_id,
                    other_goal.priority,
                    c.work_id,
                    c.allocation_percent,
                    overlap,
                )
            )

    displaceable.sort(
        key=lambda d: (
            d.person_id,
            d.goal_priority,
            d.goal_id,
            d.work_id,
            d.commitment_id,
        )
    )
    return BottleneckDiagnosis(
        target_goal_id=target_goal_id,
        overloaded_people=tuple(overloaded),
        mentee_candidates=tuple(mentees),
        displaceable_commitments=tuple(displaceable),
    )
