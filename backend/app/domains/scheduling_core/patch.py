"""Immutable GraphPatch sandbox engine and RT Feedback injection."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Literal

from .types import CommitmentEdge, RelationEdge, WorkNode, WorldGraph, week_start


class PatchError(ValueError):
    """Raised when a GraphPatch operation violates WorldGraph invariants."""


@dataclass(frozen=True, slots=True)
class AddWork:
    work: WorkNode


@dataclass(frozen=True, slots=True)
class RemoveWork:
    work_id: str


@dataclass(frozen=True, slots=True)
class SplitWork:
    source_work_id: str
    new_works: tuple[WorkNode, ...]
    new_relations: tuple[RelationEdge, ...] = ()
    new_commitments: tuple[CommitmentEdge, ...] = ()


@dataclass(frozen=True, slots=True)
class MergeWorks:
    source_work_ids: tuple[str, ...]
    merged_work: WorkNode
    new_relations: tuple[RelationEdge, ...] = ()
    new_commitments: tuple[CommitmentEdge, ...] = ()


@dataclass(frozen=True, slots=True)
class ShiftWorkWindow:
    work_id: str
    delta_days: int
    shift_commitments: bool = True


@dataclass(frozen=True, slots=True)
class AddRelation:
    relation: RelationEdge


@dataclass(frozen=True, slots=True)
class RemoveRelation:
    relation_id: str


@dataclass(frozen=True, slots=True)
class UpsertCommitment:
    commitment: CommitmentEdge


@dataclass(frozen=True, slots=True)
class RemoveCommitment:
    commitment_id: str


@dataclass(frozen=True, slots=True)
class InjectRTFeedback:
    kind: Literal["leave", "load_change", "work_delay", "person_offboard"]
    person_id: str | None = None
    work_id: str | None = None
    week_start: date | None = None
    capacity_deduction_percent: int | None = None
    other_percent: int | None = None
    delay_days: int | None = None
    shift_commitments: bool = True


PatchOp = (
    AddWork
    | RemoveWork
    | SplitWork
    | MergeWorks
    | ShiftWorkWindow
    | AddRelation
    | RemoveRelation
    | UpsertCommitment
    | RemoveCommitment
    | InjectRTFeedback
)


@dataclass(frozen=True, slots=True)
class GraphPatch:
    ops: tuple[PatchOp, ...]
    note: str = ""


def _ok(cond: bool, msg: str) -> None:
    if not cond:
        raise PatchError(msg)


def _shift(d: date, delta: timedelta) -> date:
    try:
        return d + delta
    except OverflowError as exc:
        raise PatchError(f"Date overflow: {d}") from exc


def _sc(c: CommitmentEdge, d: timedelta) -> CommitmentEdge:
    sd, ed = _shift(c.start_date, d), _shift(c.end_date, d)
    return replace(c, start_date=sd, end_date=ed)


class _State:
    def __init__(self, g: WorldGraph) -> None:
        self.people = {p.person_id: p for p in g.people}
        self.goals = {x.goal_id: x for x in g.goals}
        self.works = {w.work_id: w for w in g.works}
        self.rels = {r.relation_id: r for r in g.relations}
        self.comms = {c.commitment_id: c for c in g.commitments}
        self.levels = g.capability_levels

    def _canonical_commitments(self) -> dict[str, CommitmentEdge]:
        canon = dict(self.comms)
        for p in self.people.values():
            for c in p.active_commitments:
                canon.setdefault(c.commitment_id, c)
        return canon

    def _filter_active(self, keep: Callable[[CommitmentEdge], bool]) -> bool:
        hit = False
        for pid, p in list(self.people.items()):
            kept = tuple(c for c in p.active_commitments if keep(c))
            if len(kept) != len(p.active_commitments):
                hit = True
                self.people[pid] = replace(p, active_commitments=kept)
        return hit

    def add_work(self, w: WorkNode) -> None:
        wid, pid = w.work_id, w.parent_work_id
        _ok(wid not in self.works and w.goal_id in self.goals, f"Bad work: {wid}")
        _ok(w.window_end >= w.window_start and pid != wid, f"Bad win: {wid}")
        _ok(pid is None or pid in self.works, f"Unknown parent: {pid}")
        self.works[wid] = w

    def remove_works(self, wids: set[str], keep: set[str] | None = None) -> None:
        for wid in wids:
            _ok(wid in self.works, f"Unknown work_id: {wid}")
            del self.works[wid]

        def _keep_rel(r: RelationEdge) -> bool:
            if r.relation_type == "work_dependency":
                return r.source_id not in wids and r.target_id not in wids
            return r.work_id not in wids

        canon = self._canonical_commitments()
        drop_cids = {cid for cid, c in canon.items() if c.work_id in wids}
        self.rels = {k: r for k, r in self.rels.items() if _keep_rel(r)}
        self.comms = {k: c for k, c in self.comms.items() if k not in drop_cids}
        self._filter_active(
            lambda c: c.commitment_id not in drop_cids and c.work_id not in wids
        )
        dangling = wids - (keep or set())
        for wid, w in list(self.works.items()):
            if w.parent_work_id in dangling:
                self.works[wid] = replace(w, parent_work_id=None)

    def add_rel(self, r: RelationEdge) -> None:
        _ok(r.relation_id not in self.rels, f"Dup rel: {r.relation_id}")
        s, t, rw = r.source_id, r.target_id, r.work_id
        if r.relation_type == "work_dependency":
            ok = s in self.works and t in self.works and s != t and rw is None
        else:
            ok = s in self.people and t in self.people and rw in self.works
        _ok(ok, f"Invalid rel: {r.relation_id}")
        self.rels[r.relation_id] = r

    def upsert_comm(self, c: CommitmentEdge) -> None:
        cid = c.commitment_id
        _ok(c.person_id in self.people and c.work_id in self.works, f"Bad end: {cid}")
        _ok(c.allocation_percent > 0 and c.end_date >= c.start_date, f"Bad comm: {cid}")
        self._filter_active(lambda ac: ac.commitment_id != cid)
        self.comms[cid] = c

    def remove_comm(self, cid: str) -> None:
        ok = (self.comms.pop(cid, None) is not None) | self._filter_active(
            lambda c: c.commitment_id != cid
        )
        _ok(ok, f"Unknown commitment_id: {cid}")

    def replace_works(
        self,
        sids: set[str],
        repls: tuple[WorkNode, ...],
        rels: tuple[RelationEdge, ...],
        comms: tuple[CommitmentEdge, ...],
    ) -> None:
        self.remove_works(sids, {w.work_id for w in repls})
        for w in repls:
            self.add_work(w)
        for r in rels:
            self.add_rel(r)
        for c in comms:
            self.upsert_comm(c)

    def shift_work(self, wid: str, days: int, shift_comms: bool) -> None:
        if (w := self.works.get(wid)) is None:
            raise PatchError(f"Unknown work_id: {wid}")
        try:
            d = timedelta(days=days)
        except OverflowError as exc:
            raise PatchError(f"Days overflow: {days}") from exc
        ws, we = _shift(w.window_start, d), _shift(w.window_end, d)
        self.works[wid] = replace(w, window_start=ws, window_end=we)
        if not shift_comms:
            return
        canon = self._canonical_commitments()
        shift_cids = {cid for cid, c in canon.items() if c.work_id == wid}
        self.comms = {
            k: _sc(c, d) if k in shift_cids else c for k, c in self.comms.items()
        }
        for pid, p in list(self.people.items()):
            kept: list[CommitmentEdge] = []
            for c in p.active_commitments:
                cid = c.commitment_id
                if cid in shift_cids:
                    if cid not in self.comms and canon.get(cid) is c:
                        kept.append(_sc(c, d))
                else:
                    kept.append(c)
            ac = tuple(kept)
            if ac != p.active_commitments:
                self.people[pid] = replace(p, active_commitments=ac)

    def update_week(
        self, pid: str, target: date, cut: int | None = None, load: int | None = None
    ) -> None:
        if (p := self.people.get(pid)) is None:
            raise PatchError(f"Unknown person_id: {pid}")
        ws, hit, out = week_start(target), False, []
        for wa in p.weekly_availability:
            if wa.week_start == ws:
                hit = True
                if cut is not None:
                    cap = max(0, min(100, wa.capacity_percent - cut))
                    wa = replace(wa, capacity_percent=cap)
                if load is not None:
                    wa = replace(wa, other_percent=load, source="confirmed")
            out.append(wa)
        _ok(hit, f"Missing week {ws} for {pid}")
        self.people[pid] = replace(p, weekly_availability=tuple(out))


def apply_patch(graph: WorldGraph, patch: GraphPatch) -> WorldGraph:
    """Apply a GraphPatch atomically to an immutable WorldGraph."""
    s = _State(graph)
    rw = s.replace_works
    for op in patch.ops:
        if isinstance(op, AddWork):
            s.add_work(op.work)
        elif isinstance(op, RemoveWork):
            s.remove_works({op.work_id})
        elif isinstance(op, SplitWork) and op.new_works:
            rw({op.source_work_id}, op.new_works, op.new_relations, op.new_commitments)
        elif isinstance(op, MergeWorks):
            sids = op.source_work_ids
            _ok(len(sids) >= 2 and len(set(sids)) == len(sids), "Invalid MergeWorks")
            rw(set(sids), (op.merged_work,), op.new_relations, op.new_commitments)
        elif isinstance(op, ShiftWorkWindow):
            s.shift_work(op.work_id, op.delta_days, op.shift_commitments)
        elif isinstance(op, AddRelation):
            s.add_rel(op.relation)
        elif isinstance(op, RemoveRelation) and op.relation_id in s.rels:
            del s.rels[op.relation_id]
        elif isinstance(op, UpsertCommitment):
            s.upsert_comm(op.commitment)
        elif isinstance(op, RemoveCommitment):
            s.remove_comm(op.commitment_id)
        elif isinstance(op, InjectRTFeedback):
            k, pid, ws, wid = op.kind, op.person_id, op.week_start, op.work_id
            d, o, days = op.capacity_deduction_percent, op.other_percent, op.delay_days
            if k == "leave" and pid and ws and d is not None and d >= 0:
                s.update_week(pid, ws, cut=d)
            elif k == "load_change" and pid and ws and o is not None and 0 <= o <= 200:
                s.update_week(pid, ws, load=o)
            elif k == "work_delay" and wid and days is not None and days >= 0:
                s.shift_work(wid, days, op.shift_commitments)
            elif k == "person_offboard" and pid and pid in s.people:
                s.people[pid] = replace(s.people[pid], active=False)
            else:
                raise PatchError(f"Invalid RT feedback: {op!r}")
        else:
            raise PatchError(f"Invalid patch op: {op!r}")
    p_t, g_t = tuple(s.people.values()), tuple(s.goals.values())
    w_t, r_t = tuple(s.works.values()), tuple(s.rels.values())
    return WorldGraph(
        p_t, g_t, w_t, r_t, tuple(s.comms.values()), s.levels, graph.external_works
    )
