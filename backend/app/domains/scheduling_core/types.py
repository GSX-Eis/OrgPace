"""Pure in-memory domain types for the de-departmentalized scheduling microkernel."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final, Literal

DEFAULT_WORK_ALLOCATION_PERCENT: Final[int] = 70
_WORK_DEP = frozenset({"finish_to_start", "start_to_start"})
_COLLAB = frozenset({"co_create", "mentor_review", "handoff", "parallel"})
_AvailSrc = Literal["confirmed", "manager_override", "agent_auto", "unconfirmed"]
_WorkKind = Literal["execution", "co_design", "review_mentoring", "verification"]
_RelKind = Literal[
    "finish_to_start",
    "start_to_start",
    "co_create",
    "mentor_review",
    "handoff",
    "parallel",
]


def week_start(d: date) -> date:
    """Return the Monday-aligned start date for the week containing ``d``."""
    return d - timedelta(days=d.weekday())


def iter_weeks(start: date, end: date) -> tuple[date, ...]:
    """Return Monday-aligned week start dates overlapping ``[start, end]``."""
    if start > end:
        return ()
    cur, last, out = week_start(start), week_start(end), []
    while True:
        out.append(cur)
        if cur >= last:
            break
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
    source: _AvailSrc = "unconfirmed"
    external_committed_percent: int = 0

    def effective_other(self) -> tuple[int | None, bool]:
        """Resolve baseline load: confirmed > forecast (manager_override / agent_auto)."""
        if self.source == "confirmed" and self.other_percent is not None:
            return (self.other_percent, False)
        if self.forecast_other_percent is not None:
            return (self.forecast_other_percent, True)
        return (None, False)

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
    is_hold: bool = False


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
    work_kind: _WorkKind = "execution"
    parent_work_id: str | None = None
    headcount: int = 1
    allocation_percent: int | None = None


@dataclass(frozen=True, slots=True)
class RelationEdge:
    relation_id: str
    relation_type: Literal["work_dependency", "person_collaboration"]
    source_id: str
    target_id: str
    kind: _RelKind
    work_id: str | None = None

    def __post_init__(self) -> None:
        if self.relation_type == "work_dependency":
            if self.kind not in _WORK_DEP or self.work_id is not None:
                raise ValueError("Invalid work_dependency edge")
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
    external_works: tuple[WorkNode, ...] = ()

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
        """Merge graph and person active commitments deduplicated globally by ID."""
        seen = {c.commitment_id: c for c in self.commitments}
        for p in self.people:
            for c in p.active_commitments:
                seen.setdefault(c.commitment_id, c)
        vals = seen.values()
        return tuple(c for c in vals if pid is None or c.person_id == pid)

    def availability_for_week(self, pid: str, d: date) -> WeeklyAvailability | None:
        if (p := self.person(pid)) is None:
            return None
        ws = week_start(d)
        return next((w for w in p.weekly_availability if w.week_start == ws), None)

    def capability_rank(self, level: str) -> int:
        lvls = self.capability_levels
        return lvls.index(level) if level in lvls else -1

    def requirement_min_rank(self, minimum_level: str) -> int | None:
        """Return minimum rank for ``minimum_level`` (``""`` -> 0), or ``None`` if unregistered."""
        if minimum_level == "":
            return 0
        rank = self.capability_rank(minimum_level)
        return rank if rank >= 0 else None

    def person_satisfies_requirement(
        self, person: PersonNode, req: CapabilityRequirement
    ) -> bool:
        """Return True when ``person`` holds a verified/tentative capability meeting ``req``."""
        min_rank = self.requirement_min_rank(req.minimum_level)
        if min_rank is None:
            return False
        return any(
            c.key == req.key
            and c.status != "unverified"
            and self.capability_rank(c.level) >= min_rank
            for c in person.capabilities
        )
