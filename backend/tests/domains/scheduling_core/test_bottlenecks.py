"""Unit, Spec-First counterexample, and invariant tests for diagnose_bottlenecks."""

import copy
import random
from datetime import date, timedelta

import pytest

from app.domains.scheduling_core import (
    BottleneckDiagnosis,
    BottleneckReason,
    CapabilityRecord,
    CapabilityRequirement,
    CommitmentEdge,
    DisplaceableCommitment,
    GoalNode,
    MenteeCandidate,
    OverloadedPersonWeek,
    PersonNode,
    WeeklyAvailability,
    WorkNode,
    WorldGraph,
    diagnose_bottlenecks,
    validate,
)
from tests.domains.scheduling_core.test_purity_gate import (
    CORE_DIR,
    check_scheduling_core_purity,
)

pytestmark = pytest.mark.unit
W1, D5, W2, D13, W3, D20 = (date(2026, 11, d) for d in (2, 6, 9, 13, 16, 20))
CR, REQ, CE, WN, GN = (
    CapabilityRecord,
    CapabilityRequirement,
    CommitmentEdge,
    WorkNode,
    GoalNode,
)
OPW, MC, DC = OverloadedPersonWeek, MenteeCandidate, DisplaceableCommitment


def _wa(
    ws: date = W1,
    cap: int = 100,
    other: int | None = 20,
    fc: int | None = None,
    src: str = "confirmed",
    ext: int = 0,
) -> WeeklyAvailability:
    return WeeklyAvailability(ws, cap, 70, 100, other, fc, src, ext)  # type: ignore[arg-type]


def _p(
    pid: str,
    caps: tuple[CapabilityRecord, ...] = (),
    was: tuple[WeeklyAvailability, ...] = (),
    *,
    active: bool = True,
    ac: tuple[CommitmentEdge, ...] = (),
    dept: str = "dept-a",
) -> PersonNode:
    return PersonNode(
        pid,
        caps,
        was or (_wa(),),
        ac,
        active=active,
        organization_meta=(("department_id", dept),),
    )


def _w(
    wid: str,
    gid: str = "g1",
    ws: date = W1,
    we: date = D5,
    reqs: tuple[CapabilityRequirement, ...] = (),
) -> WorkNode:
    return WN(wid, gid, wid, "Deliverable", ws, we, reqs)


def _c(
    cid: str, pid: str, wid: str, pct: int, sd: date = W1, ed: date = D5
) -> CommitmentEdge:
    return CE(cid, pid, wid, pct, sd, ed)


def test_a1_missing_goal_or_no_overload_returns_empty() -> None:
    g = WorldGraph(
        (_p("p1", was=(_wa(W1, other=20),)),),
        (GN("g1", "T", W1, D13, 5),),
        (_w("w1"),),
        commitments=(_c("c1", "p1", "w1", 40),),
    )
    assert diagnose_bottlenecks(g, "nonexistent") == BottleneckDiagnosis("nonexistent")
    assert diagnose_bottlenecks(g, "g1") == BottleneckDiagnosis("g1")

    g_other = WorldGraph(
        (_p("p1", was=(_wa(W1, other=20),)), _p("p2", was=(_wa(W1, other=40),))),
        (GN("g1", "T", W1, D13, 5), GN("g2", "O", W1, D13, 3)),
        (_w("w1", "g1"), _w("w2", "g2")),
        commitments=(_c("c1", "p1", "w1", 40), _c("c2", "p2", "w2", 50)),
    )
    assert diagnose_bottlenecks(g_other, "g1") == BottleneckDiagnosis("g1")


@pytest.mark.parametrize(
    ("elastic", "other", "allocs", "reason", "load", "reg_ex", "hard_ex", "wids"),
    [
        (False, 30, (("w1", 50),), "over_capacity", 80, 10, 10, ("w1",)),
        (True, 35, (("w1", 50),), "over_regular_cap", 85, 15, 0, ("w1",)),
        (
            True,
            50,
            (("w1", 30), ("w2", 30)),
            "over_capacity",
            110,
            40,
            10,
            ("w1", "w2"),
        ),
    ],
)
def test_a2_a3_regular_vs_elastic_overload(
    elastic: bool,
    other: int,
    allocs: tuple[tuple[str, int], ...],
    reason: BottleneckReason,
    load: int,
    reg_ex: int,
    hard_ex: int,
    wids: tuple[str, ...],
) -> None:
    p = _p("p1", was=(_wa(W1, cap=100, other=other),))
    works = tuple(_w(wid, "g1") for wid, _ in allocs)
    comms = tuple(_c(f"c_{wid}", "p1", wid, pct) for wid, pct in allocs)
    g = WorldGraph((p,), (GN("g1", "T", W1, D5, 5),), works, commitments=comms)
    diag = diagnose_bottlenecks(g, "g1", allow_elastic=elastic)
    assert diag.overloaded_people == (
        OPW("p1", W1, load, 70, 100, reg_ex, hard_ex, reason, wids, False),
    )


@pytest.mark.parametrize(
    "elastic,pct,expected", [(False, 80, 10), (True, 110, 10), (True, 80, None)]
)
def test_unknown_other_is_not_exact(
    elastic: bool, pct: int, expected: int | None
) -> None:
    graph = WorldGraph(
        (_p("bn", was=(_wa(other=None, fc=None, src="unconfirmed"),)),),
        (GN("g1", "T", W1, D5, 5),),
        (_w("w1"),),
        commitments=(_c("c1", "bn", "w1", pct),),
    )
    rows = diagnose_bottlenecks(graph, "g1", allow_elastic=elastic).overloaded_people
    if expected is None:
        assert rows == ()
    else:
        assert len(rows) == 1
        assert rows[0].reason == "over_capacity" and rows[0].lower_bound is True
        assert rows[0].hard_excess_percent == expected


@pytest.mark.parametrize(
    "other_work,mapping,expected",
    [(False, None, ()), (False, {"be": ("qa",)}, ("jr",)), (True, None, ("jr",))],
)
def test_adjacency_requires_other_work_or_mapping(
    other_work: bool,
    mapping: dict[str, tuple[str, ...]] | None,
    expected: tuple[str, ...],
) -> None:
    be, qa = REQ("be", "senior"), REQ("qa", "senior")
    works = (
        (_w("w1", reqs=(be,)), _w("w2", reqs=(qa,)))
        if other_work
        else (_w("w1", reqs=(be, qa)),)
    )
    graph = WorldGraph(
        (
            _p("bn", was=(_wa(other=0),)),
            _p("jr", (CR("qa", "senior", "confirmed", 2),), (_wa(other=0),)),
        ),
        (GN("g1", "T", W1, D5, 5),),
        works,
        commitments=(_c("c1", "bn", "w1", 80),),
    )
    d = diagnose_bottlenecks(graph, "g1", adjacent_capabilities=mapping)
    assert (
        tuple(m.person_id for m in d.mentee_candidates if m.required_capability == "be")
        == expected
    )


def test_a4_a5_mentee_candidates_honesty_filters_and_adjacent() -> None:
    bn = _p(
        "sr_bn",
        (CR("be", "expert", "confirmed", 5),),
        (_wa(W1, other=30), _wa(W2, other=30)),
    )
    zero = _p(
        "zero",
        (CR("be", "junior", "unverified", 0),),
        (_wa(W1, other=None, src="unconfirmed"), _wa(W2, other=20, src="unconfirmed")),
    )
    off = _p(
        "off", (CR("be", "junior", "unverified", 0),), (_wa(W1, other=0),), active=False
    )
    qual = _p(
        "qual",
        (CR("be", "senior", "confirmed", 2), CR("go", "senior", "confirmed", 3)),
        (_wa(W1, other=10),),
    )
    ns = _p(
        "ns",
        (CR("be", "needs_support", "confirmed", 1),),
        (_wa(W1, other=20), _wa(W2, other=None, fc=30, src="agent_auto")),
        dept="dept-b",
    )
    noev = _p("noev", (CR("be", "senior", "confirmed", 0),), (_wa(W1, other=50),))
    adj_m = _p("adj_m", (CR("go", "senior", "confirmed", 3),), (_wa(W1, other=25),))
    adj_g = _p("adj_g", (CR("qa", "mid", "confirmed", 2),), (_wa(W2, other=15),))
    qa_o = _p(
        "qa_o",
        (CR("qa", "senior", "confirmed", 4),),
        (_wa(W1, other=10), _wa(W2, other=10)),
    )
    g = WorldGraph(
        (bn, zero, off, qual, ns, noev, adj_m, adj_g, qa_o),
        (GN("g1", "T", W1, D13, 5),),
        (
            _w("w1", "g1", W1, D13, (REQ("be", "senior"),)),
            _w("w2", "g1", W1, D13, (REQ("qa", "mid"),)),
        ),
        commitments=(
            _c("c1", "sr_bn", "w1", 50, W1, D13),
            _c("c2", "qa_o", "w2", 30, W1, D13),
        ),
    )
    diag = diagnose_bottlenecks(g, "g1", adjacent_capabilities={"be": ("go",)})
    assert diag.mentee_candidates == (
        MC("noev", "be", "same_capability", "senior", "confirmed", 0, ((W1, 20),)),
        MC(
            "ns",
            "be",
            "same_capability",
            "needs_support",
            "confirmed",
            1,
            ((W1, 50), (W2, 40)),
        ),
        MC("adj_g", "be", "adjacent_capability", None, None, 0, ((W2, 55),)),
        MC("adj_m", "be", "adjacent_capability", None, None, 0, ((W1, 45),)),
        MC("qa_o", "be", "adjacent_capability", None, None, 0, ((W1, 30), (W2, 30))),
    )


def test_a6_displaceable_commitments_priority_and_dedup() -> None:
    ct, ch, ce = (
        _c("ct", "bn", "wt", 40, W1, D5),
        _c("ch", "bn", "wh", 15, W1, D13),
        _c("ce", "bn", "we", 15, W1, D13),
    )
    cl, cl2 = _c("cl", "bn", "wl", 20, W1, D13), _c("cl2", "bn", "wl", 10, W3, D20)
    bn = _p(
        "bn", was=(_wa(W1, other=0), _wa(W2, other=0), _wa(W3, other=0)), ac=(cl, ce)
    )
    g = WorldGraph(
        (bn,),
        (
            GN("gh", "H", W1, D20, 10),
            GN("gt", "T", W1, D20, 5),
            GN("ge", "E", W1, D20, 5),
            GN("gl", "L", W1, D20, 2),
        ),
        (
            _w("wt", "gt", W1, D5),
            _w("wh", "gh", W1, D13),
            _w("we", "ge", W1, D13),
            _w("wl", "gl", W1, D20),
        ),
        commitments=(ct, ch, ce, cl, cl2),
    )
    diag = diagnose_bottlenecks(g, "gt")
    assert [o.week_start for o in diag.overloaded_people] == [W1]
    assert diag.displaceable_commitments == (DC("bn", "cl", "gl", 2, "wl", 20, (W1,)),)


def test_a7_a8_determinism_immutability_and_purity_gate() -> None:
    assert check_scheduling_core_purity(CORE_DIR) == []
    rng = random.Random(42)
    people = [
        _p(
            "p1",
            (CR("be", "expert", "confirmed", 5),),
            (_wa(W1, other=20), _wa(W2, other=20)),
            dept="dx",
        ),
        _p(
            "p2",
            (CR("be", "junior", "confirmed", 1),),
            (_wa(W1, other=10), _wa(W2, other=10)),
            dept="dy",
        ),
        _p(
            "p3", (CR("fe", "senior", "confirmed", 3),), (_wa(W1, other=20),), dept="dz"
        ),
    ]
    goals, works = (
        [GN("g1", "T", W1, D13, 5), GN("g0", "L", W1, D13, 1)],
        [_w("w1", "g1", W1, D13, (REQ("be", "senior"),)), _w("w0", "g0", W1, D13)],
    )
    comms = [_c("c1", "p1", "w1", 40, W1, D13), _c("c2", "p1", "w0", 25, W1, D5)]
    base_g = WorldGraph(
        tuple(people), tuple(goals), tuple(works), commitments=tuple(comms)
    )
    snap = copy.deepcopy(base_g)
    baseline = diagnose_bottlenecks(base_g, "g1", adjacent_capabilities={"be": ("fe",)})
    assert base_g == snap
    for _ in range(5):
        ps, gs, ws, cs = list(people), list(goals), list(works), list(comms)
        for lst in (ps, gs, ws, cs):
            rng.shuffle(lst)
        assert (
            diagnose_bottlenecks(
                WorldGraph(tuple(ps), tuple(gs), tuple(ws), commitments=tuple(cs)),
                "g1",
                adjacent_capabilities={"be": ("fe",)},
            )
            == baseline
        )


def test_invariant_cross_check_with_validate_and_properties() -> None:
    """Lightweight property check (25 random graphs): overload matches validate()."""
    rng, weeks = random.Random(20261201), (W1, W2, W3)
    for seed_idx in range(25):
        allow_elastic = bool(seed_idx % 2)
        goals = (
            GN("gh", "H", W1, D20, 8),
            GN("gt", "T", W1, D20, 5),
            GN("gl", "L", W1, D20, 2),
        )
        works = (
            _w("wh", "gh", W1, D20, (REQ("be", "mid"),)),
            _w("wt", "gt", W1, D20, (REQ("be", "senior"),)),
            _w("wl", "gl", W1, D20, (REQ("fe", "mid"),)),
        )
        people = [
            _p(
                f"p{i}",
                (
                    CR(
                        rng.choice(("be", "fe")),
                        rng.choice(("needs_support", "junior", "mid", "senior")),
                        rng.choice(("confirmed", "tentative", "unverified")),
                        rng.choice((0, 1, 3)),
                    ),
                ),
                tuple(
                    _wa(ws, other=None, src="unconfirmed")
                    if rng.random() < 0.15
                    else _wa(ws, other=rng.choice((0, 10, 20, 30)))
                    for ws in weeks
                ),
                active=(i != 3 or seed_idx % 3 != 0),
            )
            for i in range(4)
        ]
        comms, target_pw = [], set()
        for ci in range(7):
            pid, wid, sd = (
                f"p{rng.randrange(4)}",
                rng.choice(("wh", "wt", "wl")),
                rng.choice(weeks),
            )
            ed = sd + timedelta(days=rng.choice((4, 11)))
            comms.append(_c(f"c{ci}", pid, wid, rng.choice((20, 30, 40, 50)), sd, ed))
            if wid == "wt":
                cur = sd
                while cur <= ed:
                    target_pw.add((pid, cur))
                    cur += timedelta(days=7)

        g = WorldGraph(tuple(people), goals, works, commitments=tuple(comms))
        diag, rep = (
            diagnose_bottlenecks(g, "gt", allow_elastic=allow_elastic),
            validate(g, allow_elastic=allow_elastic),
        )
        val_over = {
            (f.person_id, f.week_start)
            for f in rep.hard_findings
            if f.code == "over_capacity" and f.person_id and f.week_start
        }
        val_ins = {
            (f.person_id, f.week_start)
            for f in rep.hard_findings
            if f.code == "insufficient_data" and f.person_id and f.week_start
        }
        val_el = {
            (f.person_id, f.week_start)
            for f in rep.soft_risks
            if f.code == "elastic_quota_used" and f.person_id and f.week_start
        }

        assert {
            (o.person_id, o.week_start)
            for o in diag.overloaded_people
            if o.reason == "over_capacity"
        } == (val_over & target_pw)
        assert {
            (o.person_id, o.week_start)
            for o in diag.overloaded_people
            if o.reason == "over_regular_cap"
        } == (val_el & target_pw)
        assert {
            (o.person_id, o.week_start) for o in diag.overloaded_people if o.lower_bound
        } == (val_over & val_ins & target_pw)
        ov_pw = {(o.person_id, o.week_start) for o in diag.overloaded_people}
        pmap = {p.person_id: p for p in g.people}
        for m in diag.mentee_candidates:
            assert (
                pmap[m.person_id].active
                and m.available_weeks
                and all(
                    fp > 0 and (m.person_id, ws) not in ov_pw
                    for ws, fp in m.available_weeks
                )
            )
        seen_cids: set[str] = set()
        for dc in diag.displaceable_commitments:
            assert (
                dc.commitment_id not in seen_cids
                and dc.goal_id != "gt"
                and dc.goal_priority < 5
            )
            seen_cids.add(dc.commitment_id)
            assert set(dc.overlap_weeks) <= {
                o.week_start
                for o in diag.overloaded_people
                if o.person_id == dc.person_id
            }
