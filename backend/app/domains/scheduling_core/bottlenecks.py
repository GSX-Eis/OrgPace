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


def _cap_record_satisfies(
    graph: WorldGraph,
    cap: CapabilityRecord,
    req: CapabilityRequirement,
) -> bool:
    if cap.key != req.key or cap.status == "unverified" or cap.level == "needs_support":
        return False
    if cap.evidence_count <= 0:
        return False
    min_rank = graph.requirement_min_rank(req.minimum_level)
    if min_rank is None:
        return False
    return graph.capability_rank(cap.level) >= min_rank


def _best_cap_record(
    graph: WorldGraph, person: PersonNode, key: str
) -> CapabilityRecord | None:
    matches = [c for c in person.capabilities if c.key == key]
    if not matches:
        return None
    return max(
        matches,
        key=lambda c: (
            c.status != "unverified",
            c.level != "needs_support",
            graph.capability_rank(c.level),
            c.evidence_count,
            c.level,
        ),
    )


def _needs_mentoring_for_reqs(
    graph: WorldGraph,
    person: PersonNode,
    reqs: list[CapabilityRequirement],
) -> tuple[bool, CapabilityRecord | None]:
    """Return ``(is_deficient, best_record)`` across ``reqs`` for one capability key."""
    key = reqs[0].key
    matching = [c for c in person.capabilities if c.key == key]
    if not matching:
        return False, None
    for req in reqs:
        if not any(_cap_record_satisfies(graph, c, req) for c in matching):
            return True, _best_cap_record(graph, person, key)
    return False, None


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
        pct = c.allocation_percent if c.allocation_percent > 0 else 0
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
    bn_reqs_by_week_key: dict[tuple[date, str], list[CapabilityRequirement]] = (
        defaultdict(list)
    )

    for (pid, ws), wids in sorted(target_pw_works.items()):
        wa = avail[pid].get(ws)
        other_val, _ = wa.effective_other() if wa is not None else (None, False)
        if wa is None or other_val is None:
            total_load = assigned[(pid, ws)] + (
                wa.external_committed_percent if wa is not None else 0
            )
            reg_cap = wa.effective_regular_cap() if wa is not None else 100
            el_cap = wa.effective_elastic_cap() if wa is not None else 100
        else:
            total_load = assigned[(pid, ws)] + other_val + wa.external_committed_percent
            reg_cap = wa.effective_regular_cap()
            el_cap = wa.effective_elastic_cap()

        hard_cap = el_cap if allow_elastic else reg_cap
        if total_load > hard_cap:
            reason: BottleneckReason = "over_capacity"
            hard_excess = total_load - hard_cap
        elif allow_elastic and total_load > reg_cap:
            reason = "over_regular_cap"
            hard_excess = 0
        else:
            continue

        reg_excess = max(0, total_load - reg_cap)
        overloaded.append(
            OverloadedPersonWeek(
                person_id=pid,
                week_start=ws,
                total_load=total_load,
                regular_cap=reg_cap,
                elastic_cap=el_cap,
                regular_excess_percent=reg_excess,
                hard_excess_percent=hard_excess,
                reason=reason,
                work_ids=tuple(sorted(wids)),
            )
        )
        overloaded_pw.add((pid, ws))
        overloaded_weeks_by_p[pid].add(ws)
        for wid in wids:
            work = wmap.get(wid)
            if work is None:
                continue
            for req in work.required_capabilities:
                if req.required:
                    bn_reqs_by_week_key[(ws, req.key)].append(req)

    if not overloaded:
        return BottleneckDiagnosis(target_goal_id=target_goal_id)

    bn_reqs_by_key: dict[str, dict[date, list[CapabilityRequirement]]] = defaultdict(
        dict
    )
    for (ws, key), reqs in bn_reqs_by_week_key.items():
        bn_reqs_by_key[key][ws] = reqs

    goal_other_caps = {
        req.key
        for wid in target_wids
        for req in wmap[wid].required_capabilities
        if req.required
    }

    def _free_percent(pid: str, ws: date) -> int:
        if (pid, ws) in overloaded_pw:
            return 0
        wa = avail[pid].get(ws)
        if wa is None:
            return 0
        other_val, _ = wa.effective_other()
        if other_val is None:
            return 0
        load = assigned.get((pid, ws), 0) + other_val + wa.external_committed_percent
        return max(0, wa.effective_regular_cap() - load)

    active_people = sorted(
        (p for p in pmap.values() if p.active), key=lambda p: p.person_id
    )
    mentees: list[MenteeCandidate] = []
    for req_key in sorted(bn_reqs_by_key):
        week_reqs = bn_reqs_by_key[req_key]
        adj_keys = (
            set(adjacent_capabilities.get(req_key, ()))
            if adjacent_capabilities
            else set()
        )
        adj_keys.update(goal_other_caps)
        adj_keys.discard(req_key)

        for p in active_people:
            verified_caps = {
                c.key
                for c in p.capabilities
                if c.status != "unverified" and c.level != "needs_support"
            }
            has_same_record = any(c.key == req_key for c in p.capabilities)
            same_windows: list[tuple[date, int]] = []
            adj_windows: list[tuple[date, int]] = []
            best_rec: CapabilityRecord | None = None

            for ws in sorted(week_reqs):
                free_pct = _free_percent(p.person_id, ws)
                if free_pct <= 0:
                    continue
                reqs = week_reqs[ws]
                if has_same_record:
                    deficient, rec = _needs_mentoring_for_reqs(graph, p, reqs)
                    if deficient:
                        same_windows.append((ws, free_pct))
                        best_rec = rec
                elif verified_caps & adj_keys:
                    adj_windows.append((ws, free_pct))

            if same_windows and best_rec is not None:
                mentees.append(
                    MenteeCandidate(
                        person_id=p.person_id,
                        required_capability=req_key,
                        match_kind="same_capability",
                        current_level=best_rec.level,
                        capability_status=best_rec.status,
                        evidence_count=best_rec.evidence_count,
                        available_weeks=tuple(same_windows),
                    )
                )
            elif adj_windows:
                mentees.append(
                    MenteeCandidate(
                        person_id=p.person_id,
                        required_capability=req_key,
                        match_kind="adjacent_capability",
                        current_level=None,
                        capability_status=None,
                        evidence_count=0,
                        available_weeks=tuple(adj_windows),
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
        if not overlap:
            continue
        displaceable.append(
            DisplaceableCommitment(
                person_id=c.person_id,
                commitment_id=c.commitment_id,
                goal_id=other_goal.goal_id,
                goal_priority=other_goal.priority,
                work_id=c.work_id,
                allocation_percent=c.allocation_percent,
                overlap_weeks=overlap,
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
