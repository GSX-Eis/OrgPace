"""Pure in-memory domain types for the de-departmentalized scheduling microkernel."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

_WORK_DEP = frozenset({"finish_to_start", "start_to_start"})
_COLLAB = frozenset({"co_create", "mentor_review", "handoff", "parallel"})


def week_start(d: date) -> date:
    """Return the Monday-aligned start date for the week containing ``d``."""
    return d - timedelta(days=d.weekday())


def iter_weeks(start: date, end: date) -> tuple[date, ...]:
    """Return Monday-aligned week start dates overlapping ``[start, end]``."""
    if start > end:
        return ()
    cur, last, out = week_start(start), week_start(end), []
    while cur <= last:
        out.append(cur)
        cur += timedelta(days=7)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class CapabilityRecord:
    key: str
    level: str
    status: Literal["confirmed", "tentative", "unverified"]
    evidence_count: int = 0
    latest_evidence_at: datetime | date | None = None


@dataclass(frozen=True, slots=True)
class WeeklyAvailability:
    week_start: date
    capacity_percent: int
    regular_cap_percent: int = 70
    elastic_cap_percent: int = 100
    other_percent: int | None = None
    forecast_other_percent: int | None = None
    source: Literal["confirmed", "manager_override", "agent_auto", "unconfirmed"] = (
        "unconfirmed"
    )
    external_committed_percent: int = 0

    def effective_other(self) -> tuple[int | None, bool]:
        """Resolve baseline load: confirmed > manager_override > agent_auto."""
        o, f = self.other_percent, self.forecast_other_percent
        if self.source == "confirmed" and o is not None:
            return (o, False)
        if self.source in ("manager_override", "agent_auto") and f is not None:
            return (f, True)
        if o is not None:
            return (o, False)
        return (f, True) if f is not None else (None, False)

    def effective_regular_cap(self) -> int:
        return min(self.capacity_percent, self.regular_cap_percent)

    def effective_elastic_cap(self) -> int:
        return min(self.capacity_percent, self.elastic_cap_percent)


@dataclass(frozen=True, slots=True)
class CommitmentEdge:
    commitment_id: str
    person_id: str
    work_id: str
    allocation_percent: int
    start_date: date
    end_date: date
    role_in_work: str = "execution"


@dataclass(frozen=True, slots=True)
class PersonNode:
    person_id: str
    capabilities: tuple[CapabilityRecord, ...] = ()
    weekly_availability: tuple[WeeklyAvailability, ...] = ()
    active_commitments: tuple[CommitmentEdge, ...] = ()
    collaboration_history: frozenset[str] = frozenset()
    active: bool = True
    organization_meta: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class GoalNode:
    goal_id: str
    title: str
    target_start: date
    target_end: date
    priority: int = 0


@dataclass(frozen=True, slots=True)
class CapabilityRequirement:
    key: str
    minimum_level: str
    required: bool = True


@dataclass(frozen=True, slots=True)
class WorkNode:
    work_id: str
    goal_id: str
    title: str
    deliverable: str
    window_start: date
    window_end: date
    required_capabilities: tuple[CapabilityRequirement, ...] = ()
    work_kind: Literal["execution", "co_design", "review_mentoring", "verification"] = (
        "execution"
    )
    parent_work_id: str | None = None
    headcount: int = 1
    allocation_percent: int | None = None


@dataclass(frozen=True, slots=True)
class RelationEdge:
    relation_id: str
    relation_type: Literal["work_dependency", "person_collaboration"]
    source_id: str
    target_id: str
    kind: Literal[
        "finish_to_start",
        "start_to_start",
        "co_create",
        "mentor_review",
        "handoff",
        "parallel",
    ]
    work_id: str | None = None

    def __post_init__(self) -> None:
        if self.relation_type == "work_dependency":
            if self.kind not in _WORK_DEP:
                raise ValueError(f"Unsupported work_dependency kind: {self.kind}")
        elif self.relation_type == "person_collaboration":
            if self.kind not in _COLLAB or not self.work_id:
                raise ValueError("Invalid person_collaboration edge")
        else:
            raise ValueError(f"Unsupported relation_type: {self.relation_type}")


@dataclass(frozen=True, slots=True)
class WorldGraph:
    people: tuple[PersonNode, ...] = ()
    goals: tuple[GoalNode, ...] = ()
    works: tuple[WorkNode, ...] = ()
    relations: tuple[RelationEdge, ...] = ()
    commitments: tuple[CommitmentEdge, ...] = ()
    capability_levels: tuple[str, ...] = ("junior", "mid", "senior", "expert")

    def person(self, pid: str) -> PersonNode | None:
        return next((p for p in self.people if p.person_id == pid), None)

    def goal(self, gid: str) -> GoalNode | None:
        return next((g for g in self.goals if g.goal_id == gid), None)

    def work(self, wid: str) -> WorkNode | None:
        return next((w for w in self.works if w.work_id == wid), None)

    def relation(self, rid: str) -> RelationEdge | None:
        return next((r for r in self.relations if r.relation_id == rid), None)

    def commitment(self, cid: str) -> CommitmentEdge | None:
        return next((c for c in self.all_commitments() if c.commitment_id == cid), None)

    def all_commitments(self, pid: str | None = None) -> tuple[CommitmentEdge, ...]:
        """Merge graph and person active commitments deduplicated by commitment_id."""
        seen = {
            c.commitment_id: c for c in self.commitments if pid in (None, c.person_id)
        }
        for p in self.people:
            if pid in (None, p.person_id):
                for c in p.active_commitments:
                    seen.setdefault(c.commitment_id, c)
        return tuple(seen.values())

    def availability_for_week(self, pid: str, d: date) -> WeeklyAvailability | None:
        p, ws = self.person(pid), week_start(d)
        return (
            next((w for w in p.weekly_availability if w.week_start == ws), None)
            if p
            else None
        )

    def capability_rank(self, level: str) -> int:
        return (
            self.capability_levels.index(level)
            if level in self.capability_levels
            else -1
        )
