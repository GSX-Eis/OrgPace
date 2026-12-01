"""Unit, Spec-First counterexample, and invariant tests for diagnose_bottlenecks."""

import random
from datetime import date, timedelta

import pytest

from app.domains.scheduling_core import (
    BottleneckDiagnosis,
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


def _d(day: int) -> date:
    return date(2026, 11, day)


W1, D5, W2, D13, W3, D20 = _d(2), _d(6), _d(9), _d(13), _d(16), _d(20)
CR, REQ, CE, WN, GN = (
    CapabilityRecord,
    CapabilityRequirement,
    CommitmentEdge,
    WorkNode,
    GoalNode,
)


def _wa(
    ws: date = W1,
    cap: int = 100,
    other: int | None = 20,
    fc: int | None = None,
    src: str = "confirmed",
    ext: int = 0,
    reg: int = 70,
    el: int = 100,
) -> WeeklyAvailability:
    return WeeklyAvailability(ws, cap, reg, el, other, fc, src, ext)  # type: ignore[arg-type]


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
    gid: str = "g_target",
    ws: date = W1,
    we: date = D5,
    reqs: tuple[CapabilityRequirement, ...] = (),
) -> WorkNode:
    return WN(wid, gid, wid, "Deliverable", ws, we, reqs)


def _c(
    cid: str,
    pid: str,
    wid: str,
    pct: int,
    sd: date = W1,
    ed: date = D5,
) -> CommitmentEdge:
    return CE(cid, pid, wid, pct, sd, ed)


def test_a1_missing_goal_or_no_overload_returns_empty() -> None:
    g = WorldGraph(
        people=(_p("p1", was=(_wa(W1, other=20),)),),
        goals=(GN("g1", "Target", W1, D13, priority=5),),
        works=(_w("w1", "g1"),),
        commitments=(_c("c1", "p1", "w1", 40),),
    )
    missing = diagnose_bottlenecks(g, "nonexistent")
    assert missing == BottleneckDiagnosis(target_goal_id="nonexistent")

    ok = diagnose_bottlenecks(g, "g1")
    assert ok == BottleneckDiagnosis(target_goal_id="g1")

    # Overload on a different goal must not fabricate bottlenecks on target goal
    g_other = WorldGraph(
        people=(_p("p1", was=(_wa(W1, other=20),)), _p("p2", was=(_wa(W1, other=40),))),
        goals=(GN("g1", "Target", W1, D13, 5), GN("g2", "Other", W1, D13, 3)),
        works=(_w("w1", "g1"), _w("w2", "g2")),
        commitments=(_c("c1", "p1", "w1", 40), _c("c2", "p2", "w2", 50)),
    )
    assert diagnose_bottlenecks(g_other, "g1") == BottleneckDiagnosis(
        target_goal_id="g1"
    )


def test_a2_a3_regular_vs_elastic_overload_and_excess_math() -> None:
    # A-2: allow_elastic=False, 80% load (reg 70%, elastic 100%) -> over_capacity 10/10
    p1 = _p("p1", was=(_wa(W1, cap=100, other=30, reg=70, el=100),))
    g2 = WorldGraph(
        people=(p1,),
        goals=(GN("g1", "Target", W1, D5, priority=5),),
        works=(_w("w1", "g1"),),
        commitments=(_c("c1", "p1", "w1", 50),),
    )
    d2 = diagnose_bottlenecks(g2, "g1", allow_elastic=False)
    assert d2.overloaded_people == (
        OverloadedPersonWeek(
            person_id="p1",
            week_start=W1,
            total_load=80,
            regular_cap=70,
            elastic_cap=100,
            regular_excess_percent=10,
            hard_excess_percent=10,
            reason="over_capacity",
            work_ids=("w1",),
        ),
    )

    # A-3: allow_elastic=True, 85% load -> over_regular_cap 15/0
    p2 = _p("p2", was=(_wa(W1, cap=100, other=35, reg=70, el=100),))
    g3 = WorldGraph(
        people=(p2,),
        goals=(GN("g1", "Target", W1, D5, priority=5),),
        works=(_w("w1", "g1"),),
        commitments=(_c("c1", "p2", "w1", 50),),
    )
    d3 = diagnose_bottlenecks(g3, "g1", allow_elastic=True)
    assert d3.overloaded_people == (
        OverloadedPersonWeek(
            person_id="p2",
            week_start=W1,
            total_load=85,
            regular_cap=70,
            elastic_cap=100,
            regular_excess_percent=15,
            hard_excess_percent=0,
            reason="over_regular_cap",
            work_ids=("w1",),
        ),
    )

    # Physical overload even when allow_elastic=True (110% > 100%)
    p3 = _p("p3", was=(_wa(W1, cap=100, other=50, reg=70, el=100),))
    g_hard = WorldGraph(
        people=(p3,),
        goals=(GN("g1", "Target", W1, D5, priority=5),),
        works=(_w("w1", "g1"), _w("w2", "g1")),
        commitments=(_c("c1", "p3", "w1", 30), _c("c2", "p3", "w2", 30)),
    )
    dh = diagnose_bottlenecks(g_hard, "g1", allow_elastic=True)
    assert dh.overloaded_people == (
        OverloadedPersonWeek(
            person_id="p3",
            week_start=W1,
            total_load=110,
            regular_cap=70,
            elastic_cap=100,
            regular_excess_percent=40,
            hard_excess_percent=10,
            reason="over_capacity",
            work_ids=("w1", "w2"),
        ),
    )


def test_a4_a5_mentee_candidates_honesty_filters_and_adjacent() -> None:
    reqs = (REQ("backend", "senior", required=True),)
    bn = _p(
        "senior_bn",
        (CR("backend", "expert", "confirmed", 5),),
        (_wa(W1, other=30), _wa(W2, other=30)),
        dept="dept-a",
    )
    # A-4: zero history in W1 & W2 -> must NOT appear
    zero_hist = _p(
        "zero_hist",
        (CR("backend", "junior", "unverified", 0),),
        (
            _wa(W1, other=None, fc=None, src="unconfirmed"),
            _wa(W2, other=20, fc=None, src="unconfirmed"),
        ),
    )
    # A-5: inactive -> must NOT appear
    inactive_p = _p(
        "inactive_p",
        (CR("backend", "junior", "unverified", 0),),
        (_wa(W1, other=0),),
        active=False,
    )
    # A-5: fully qualified (confirmed >= senior with evidence) -> must NOT appear
    qualified = _p(
        "qualified",
        (CR("backend", "senior", "confirmed", 2), CR("go", "senior", "confirmed", 3)),
        (_wa(W1, other=10),),
    )
    # same_capability: needs_support / below min / zero evidence / unverified
    needs_sup = _p(
        "needs_sup",
        (CR("backend", "needs_support", "confirmed", 1),),
        (_wa(W1, other=20), _wa(W2, other=None, fc=30, src="agent_auto")),
        dept="dept-b",
    )
    no_ev = _p(
        "no_ev",
        (CR("backend", "senior", "confirmed", 0),),
        (_wa(W1, other=50),),
    )
    # adjacent_capability via mapping + via goal sibling work
    adj_map = _p(
        "adj_map",
        (CR("go", "senior", "confirmed", 3),),
        (_wa(W1, other=25),),
    )
    adj_goal = _p(
        "adj_goal",
        (CR("qa", "mid", "confirmed", 2),),
        (_wa(W2, other=15),),
    )
    qa_owner = _p(
        "qa_owner",
        (CR("qa", "senior", "confirmed", 4),),
        (_wa(W1, other=10), _wa(W2, other=10)),
    )
    g = WorldGraph(
        people=(
            bn,
            zero_hist,
            inactive_p,
            qualified,
            needs_sup,
            no_ev,
            adj_map,
            adj_goal,
            qa_owner,
        ),
        goals=(GN("g1", "Target", W1, D13, priority=5),),
        works=(
            _w("w1", "g1", W1, D13, reqs),
            _w("w2", "g1", W1, D13, (REQ("qa", "mid", required=True),)),
        ),
        commitments=(
            _c("c1", "senior_bn", "w1", 50, W1, D13),
            _c("c2", "qa_owner", "w2", 30, W1, D13),
        ),
    )

    diag = diagnose_bottlenecks(g, "g1", adjacent_capabilities={"backend": ("go",)})
    assert diag.mentee_candidates == (
        MenteeCandidate(
            person_id="needs_sup",
            required_capability="backend",
            match_kind="same_capability",
            current_level="needs_support",
            capability_status="confirmed",
            evidence_count=1,
            available_weeks=((W1, 50), (W2, 40)),
        ),
        MenteeCandidate(
            person_id="no_ev",
            required_capability="backend",
            match_kind="same_capability",
            current_level="senior",
            capability_status="confirmed",
            evidence_count=0,
            available_weeks=((W1, 20),),
        ),
        MenteeCandidate(
            person_id="adj_goal",
            required_capability="backend",
            match_kind="adjacent_capability",
            current_level=None,
            capability_status=None,
            evidence_count=0,
            available_weeks=((W2, 55),),
        ),
        MenteeCandidate(
            person_id="adj_map",
            required_capability="backend",
            match_kind="adjacent_capability",
            current_level=None,
            capability_status=None,
            evidence_count=0,
            available_weeks=((W1, 45),),
        ),
    )


def test_a6_displaceable_commitments_priority_and_dedup() -> None:
    c_target = _c("c_tgt", "bn", "w_tgt", 40, W1, D5)
    c_high = _c("c_hi", "bn", "w_hi", 15, W1, D13)
    c_eq = _c("c_eq", "bn", "w_eq", 15, W1, D13)
    c_low = _c("c_low", "bn", "w_low", 20, W1, D13)  # only W1 overlaps overload
    c_low_no_ov = _c("c_low2", "bn", "w_low", 10, W3, D20)
    bn = _p(
        "bn",
        was=(_wa(W1, other=0), _wa(W2, other=0), _wa(W3, other=0)),
        ac=(c_low, c_eq),  # duplicated with graph.commitments
    )
    g = WorldGraph(
        people=(bn,),
        goals=(
            GN("g_hi", "High", W1, D20, priority=10),
            GN("g_tgt", "Target", W1, D20, priority=5),
            GN("g_eq", "Equal", W1, D20, priority=5),
            GN("g_low", "Low", W1, D20, priority=2),
        ),
        works=(
            _w("w_tgt", "g_tgt", W1, D5),
            _w("w_hi", "g_hi", W1, D13),
            _w("w_eq", "g_eq", W1, D13),
            _w("w_low", "g_low", W1, D20),
        ),
        commitments=(c_target, c_high, c_eq, c_low, c_low_no_ov),
    )
    diag = diagnose_bottlenecks(g, "g_tgt")
    assert [o.week_start for o in diag.overloaded_people] == [W1]
    assert diag.displaceable_commitments == (
        DisplaceableCommitment(
            person_id="bn",
            commitment_id="c_low",
            goal_id="g_low",
            goal_priority=2,
            work_id="w_low",
            allocation_percent=20,
            overlap_weeks=(W1,),
        ),
    )


def test_a7_a8_determinism_immutability_and_purity_gate() -> None:
    assert check_scheduling_core_purity(CORE_DIR) == []

    rng = random.Random(42)
    people = [
        _p(
            "p1",
            (CR("be", "expert", "confirmed", 5),),
            (_wa(W1, other=20), _wa(W2, other=20)),
            dept="dept-x",
        ),
        _p(
            "p2",
            (CR("be", "junior", "confirmed", 1),),
            (_wa(W1, other=10), _wa(W2, other=10)),
            dept="dept-y",
        ),
        _p(
            "p3",
            (CR("fe", "senior", "confirmed", 3),),
            (_wa(W1, other=20),),
            dept="dept-z",
        ),
    ]
    goals = [
        GN("g1", "Target", W1, D13, priority=5),
        GN("g0", "Low", W1, D13, priority=1),
    ]
    works = [
        _w("w1", "g1", W1, D13, (REQ("be", "senior"),)),
        _w("w0", "g0", W1, D13),
    ]
    comms = [
        _c("c1", "p1", "w1", 40, W1, D13),
        _c("c2", "p1", "w0", 25, W1, D5),
    ]
    base = WorldGraph(
        tuple(people), tuple(goals), tuple(works), commitments=tuple(comms)
    )
    baseline = diagnose_bottlenecks(base, "g1", adjacent_capabilities={"be": ("fe",)})

    for _ in range(5):
        p_shuf = list(people)
        g_shuf = list(goals)
        w_shuf = list(works)
        c_shuf = list(comms)
        rng.shuffle(p_shuf)
        rng.shuffle(g_shuf)
        rng.shuffle(w_shuf)
        rng.shuffle(c_shuf)
        perm = WorldGraph(
            tuple(p_shuf), tuple(g_shuf), tuple(w_shuf), commitments=tuple(c_shuf)
        )
        assert (
            diagnose_bottlenecks(perm, "g1", adjacent_capabilities={"be": ("fe",)})
            == baseline
        )


def test_invariant_cross_check_with_validate_and_properties() -> None:
    """Lightweight property check (25 random graphs): overload matches validate()."""
    rng = random.Random(20261201)
    weeks = (W1, W2, W3)
    for seed_idx in range(25):
        allow_elastic = bool(seed_idx % 2)
        goals = (
            GN("g_hi", "High", W1, D20, priority=8),
            GN("g_tgt", "Target", W1, D20, priority=5),
            GN("g_lo", "Low", W1, D20, priority=2),
        )
        works = (
            _w("w_hi", "g_hi", W1, D20, (REQ("be", "mid"),)),
            _w("w_tgt", "g_tgt", W1, D20, (REQ("be", "senior"),)),
            _w("w_lo", "g_lo", W1, D20, (REQ("fe", "mid"),)),
        )
        people = []
        for idx in range(4):
            pid = f"p{idx}"
            active = idx != 3 or (seed_idx % 3 != 0)
            was = []
            for ws in weeks:
                if rng.random() < 0.15:
                    was.append(_wa(ws, other=None, fc=None, src="unconfirmed"))
                else:
                    was.append(_wa(ws, cap=100, other=rng.choice((0, 10, 20, 30))))
            caps = (
                CR(
                    rng.choice(("be", "fe")),
                    rng.choice(("needs_support", "junior", "mid", "senior")),
                    rng.choice(("confirmed", "tentative", "unverified")),
                    rng.choice((0, 1, 3)),
                ),
            )
            people.append(_p(pid, caps, tuple(was), active=active))

        comms = []
        target_pw: set[tuple[str, date]] = set()
        for ci in range(7):
            pid = f"p{rng.randrange(4)}"
            wid = rng.choice(("w_hi", "w_tgt", "w_lo"))
            sd = rng.choice(weeks)
            ed = sd + timedelta(days=rng.choice((4, 11)))
            pct = rng.choice((20, 30, 40, 50))
            comms.append(_c(f"c{ci}", pid, wid, pct, sd, ed))
            if wid == "w_tgt":
                cur = sd
                while cur <= ed:
                    target_pw.add((pid, cur))
                    cur += timedelta(days=7)

        g = WorldGraph(tuple(people), goals, works, commitments=tuple(comms))
        diag = diagnose_bottlenecks(g, "g_tgt", allow_elastic=allow_elastic)
        rep = validate(g, allow_elastic=allow_elastic)

        val_over = {
            (f.person_id, f.week_start)
            for f in rep.hard_findings
            if f.code == "over_capacity"
            and f.person_id is not None
            and f.week_start is not None
        }
        val_ins = {
            (f.person_id, f.week_start)
            for f in rep.hard_findings
            if f.code == "insufficient_data"
            and f.person_id is not None
            and f.week_start is not None
        }
        val_el = {
            (f.person_id, f.week_start)
            for f in rep.soft_risks
            if f.code == "elastic_quota_used"
            and f.person_id is not None
            and f.week_start is not None
        }

        diag_hard = {
            (o.person_id, o.week_start)
            for o in diag.overloaded_people
            if o.reason == "over_capacity"
        }
        diag_reg = {
            (o.person_id, o.week_start)
            for o in diag.overloaded_people
            if o.reason == "over_regular_cap"
        }

        assert diag_hard == (val_over & target_pw)
        assert (diag_reg - val_ins) == (val_el & target_pw)

        for o in diag.overloaded_people:
            assert o.regular_excess_percent > 0
            assert (o.hard_excess_percent > 0) == (o.reason == "over_capacity")
            assert o.work_ids == ("w_tgt",)

        ov_pw = {(o.person_id, o.week_start) for o in diag.overloaded_people}
        pmap = {p.person_id: p for p in g.people}
        for m in diag.mentee_candidates:
            assert pmap[m.person_id].active
            assert m.available_weeks
            for ws, free_pct in m.available_weeks:
                assert free_pct > 0
                assert (m.person_id, ws) not in ov_pw

        seen_cids: set[str] = set()
        for dc in diag.displaceable_commitments:
            assert dc.commitment_id not in seen_cids
            seen_cids.add(dc.commitment_id)
            assert dc.goal_id != "g_tgt" and dc.goal_priority < 5
            assert set(dc.overlap_weeks) <= {
                o.week_start
                for o in diag.overloaded_people
                if o.person_id == dc.person_id
            }
