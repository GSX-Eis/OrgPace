"""Unit, Spec-First counterexample, and invariant tests for scheduling_core.validator."""

import random
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.domains.scheduling_core.patch import GraphPatch, SplitWork, apply_patch
from app.domains.scheduling_core.types import (
    CapabilityRecord,
    CapabilityRequirement,
    CommitmentEdge,
    GoalNode,
    PersonNode,
    RelationEdge,
    WeeklyAvailability,
    WorkNode,
    WorldGraph,
)
from app.domains.scheduling_core.validator import ValidationReport, validate
from tests.domains.scheduling_core.test_purity_gate import check_scheduling_core_purity

pytestmark = pytest.mark.unit


def _d(day: int) -> date:
    return date(2026, 11, day)


W1, D5, W2, D13 = _d(2), _d(6), _d(9), _d(13)
CR, CE, RE = CapabilityRecord, CommitmentEdge, RelationEdge
REQ, GN, WN = CapabilityRequirement, GoalNode, WorkNode
WD, PC = "work_dependency", "person_collaboration"
FS, SS = "finish_to_start", "start_to_start"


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
    caps: tuple[CR, ...] = (),
    was: tuple[WeeklyAvailability, ...] = (),
    active: bool = True,
    ac: tuple[CE, ...] = (),
) -> PersonNode:
    return PersonNode(pid, caps, was or (_wa(),), ac, active=active)


def _w(
    wid: str,
    ws: date = W1,
    we: date = D5,
    reqs: tuple[REQ, ...] = (),
    par: str | None = None,
) -> WorkNode:
    return WN(wid, "g1", wid, "D", ws, we, reqs, parent_work_id=par)


def _c(cid: str, pid: str, wid: str, pct: int, sd: date = W1, ed: date = D5) -> CE:
    return CE(cid, pid, wid, pct, sd, ed)


def _g(
    ps: tuple[PersonNode, ...] = (),
    ws: tuple[WN, ...] = (),
    rs: tuple[RE, ...] = (),
    cs: tuple[CE, ...] = (),
) -> WorldGraph:
    return WorldGraph(ps, (GN("g1", "G", W1, D13),), ws, rs, cs)


def _codes(rep: ValidationReport, soft: bool = False) -> list[str]:
    return [f.code for f in (rep.soft_risks if soft else rep.hard_findings)]


def test_v1_v2_v3_capacity_and_elastic_boundaries() -> None:
    p1, w1, w2 = _p("p1", was=(_wa(W1, 100, 30),)), _w("w1"), _w("w2")
    cs1 = (_c("c1", "p1", "w1", 25), _c("c2", "p1", "w2", 20))
    r1 = validate(_g((p1,), (w1, w2), cs=cs1), allow_elastic=False)
    assert r1.verdict == "infeasible" and not r1.is_feasible
    assert _codes(r1) == ["over_capacity"]
    assert dict(r1.hard_findings[0].details) == {
        "total_load": 75,
        "cap": 70,
        "excess_percent": 5,
    }
    assert "elastic_quota_used" not in _codes(r1, soft=True)

    r2 = validate(_g((p1,), (w1,), cs=(_c("c1", "p1", "w1", 50),)), allow_elastic=True)
    assert r2.is_feasible and r2.hard_violation_count == 0
    assert _codes(r2, soft=True) == ["elastic_quota_used"]
    assert dict(r2.soft_risks[0].details)["elastic_used_percent"] == 10

    p3 = _p("p1", was=(_wa(W1, 80, 30),))
    r3 = validate(_g((p3,), (w1,), cs=(_c("c1", "p1", "w1", 60),)), allow_elastic=True)
    assert r3.verdict == "infeasible" and _codes(r3) == ["over_capacity"]
    assert dict(r3.hard_findings[0].details)["excess_percent"] == 10
    assert "elastic_quota_used" not in _codes(r3, soft=True)


def test_v4_v5_insufficient_data_forecast_and_dedup() -> None:
    w1, c1 = _w("w1"), _c("c1", "p1", "w1", 20)
    p4 = _p("p1", was=(_wa(W1, 100, None, None, "unconfirmed"),))
    r4 = validate(_g((p4,), (w1,), cs=(c1,)))
    assert r4.verdict == "insufficient_data" and _codes(r4) == ["insufficient_data"]
    p_w1 = _p("p1", was=(_wa(W1),))
    c_w2 = _c("c1", "p1", "w1", 20, W2, D13)
    assert validate(_g((p_w1,), (_w("w1", W2, D13),), cs=(c_w2,))).verdict == (
        "insufficient_data"
    )

    p5 = _p("p1", was=(_wa(W1, 100, None, 40, "agent_auto"),))
    r5 = validate(_g((p5,), (w1,), cs=(c1,)))
    assert r5.verdict == "feasible" and _codes(r5, soft=True) == ["forecast_basis_used"]

    # Dedup shared + PersonNode-only active_commitments + external + multi-week (B1)
    shared = _c("shared", "p", "a", 25, W1, W2)
    existing = _c("existing", "p", "b", 20, W2, W2)
    p_b1 = _p(
        "p",
        was=(_wa(W1, other=20, ext=10), _wa(W2, other=20, ext=10)),
        ac=(shared, existing),
    )
    g_b1 = _g((p_b1,), (_w("a", W1, W2), _w("b", W2, W2)), cs=(shared,))
    r_b1 = validate(g_b1)
    assert r_b1.verdict == "infeasible" and _codes(r_b1) == ["over_capacity"]
    assert r_b1.hard_findings[0].week_start == W2
    assert dict(r_b1.hard_findings[0].details) == {
        "total_load": 75,
        "cap": 70,
        "excess_percent": 5,
    }


@pytest.mark.parametrize(
    ("edges", "works", "code"),
    [
        (
            (RE("r1", WD, "a", "b", FS), RE("r2", WD, "b", "a", FS)),
            (_w("a", W1, _d(3)), _w("b", _d(4), D5)),
            "dependency_cycle",
        ),
        (
            (
                RE("r1", WD, "a", "b", SS),
                RE("r2", WD, "b", "c", SS),
                RE("r3", WD, "c", "a", SS),
                RE("r4", WD, "c", "d", FS),
            ),
            (
                _w("a", W1, _d(3)),
                _w("b", W1, _d(3)),
                _w("c", W1, _d(3)),
                _w("d", W2, D13),
            ),
            "dependency_cycle",
        ),
        (
            (RE("r1", WD, "a", "b", FS),),
            (_w("a", W1, D5), _w("b", D5, D13)),
            "dependency_time_inversion",
        ),
        (
            (RE("r1", WD, "a", "b", SS),),
            (_w("a", _d(3), D5), _w("b", W1, D5)),
            "dependency_time_inversion",
        ),
    ],
)
def test_v6_v7_dependency_cycle_and_time_inversion(
    edges: tuple[RE, ...], works: tuple[WN, ...], code: str
) -> None:
    rep = validate(_g((), works, edges))
    assert rep.verdict == "infeasible" and code in _codes(rep)
    if code == "dependency_cycle" and len(works) == 4:
        cyc = next(f for f in rep.hard_findings if f.code == "dependency_cycle")
        assert dict(cyc.details)["cycle_work_ids"] == "a,b,c"


def test_v8_v9_and_invalid_windows_allocations() -> None:
    cs8 = (_c("c1", "p_off", "w1", 20), _c("c2", "p_miss", "w1", 20))
    r8 = validate(_g((_p("p_off", active=False),), (_w("w1"),), cs=cs8))
    assert r8.verdict == "infeasible"
    assert _codes(r8) == ["inactive_person_assigned", "inactive_person_assigned"]

    g9a = _g((), tuple(_w(f"w{i}") for i in range(4)))
    assert _codes(validate(g9a, max_works_per_goal=3)) == [
        "work_decomposition_limit_exceeded"
    ]
    chain = (_w("w1"), _w("w2", par="w1"), _w("w3", par="w2"))
    assert validate(_g((), chain), max_work_depth=2).verdict == "infeasible"
    assert validate(_g((), chain), max_work_depth=3).verdict == "feasible"
    g_cyc = _g((), (_w("w1", par="w2"), _w("w2", par="w1")))
    assert "work_decomposition_limit_exceeded" in _codes(validate(g_cyc))

    cs_inv = (
        _c("cw", "p1", "w2", 10, D5, W1),
        _c("cn", "p1", "w2", -50),
        _c("cb", "p1", "w2", 60),
    )
    g_inv = _g((_p("p1"),), (_w("w1", D5, W1), _w("w2")), cs=cs_inv)
    assert {"invalid_time_window", "invalid_allocation", "over_capacity"} <= set(
        _codes(validate(g_inv))
    )


def test_v10_v11_scenario_b_and_cross_work_mentor_boundaries() -> None:
    req = (REQ("backend", "mid"), REQ("opt", "expert", required=False))
    z = _p(
        "z",
        (CR("backend", "senior", "confirmed", 4),),
        (_wa(W1, 100, 20), _wa(W2, 100, 20)),
    )
    li = _p(
        "li",
        (CR("backend", "senior", "unverified", 0),),
        (_wa(W1, 100, 10), _wa(W2, 100, 10)),
    )
    tent = _p("t", (CR("backend", "mid", "tentative", 1),), (_wa(W1, 100, 10),))

    g10 = _g(
        (z, li),
        (_w("w1", W1, D13, req),),
        (RE("r1", PC, "z", "li", "mentor_review", "w1"),),
        (_c("cz", "z", "w1", 15, W1, D5), _c("cl", "li", "w1", 50, W2, D13)),
    )
    r10 = validate(g10)
    assert r10.verdict == "feasible" and _codes(r10, soft=True) == [
        "unverified_capability_solo"
    ]

    g_sib = _g(
        (z, li, tent),
        (_w("wp"), _w("wc1", reqs=req, par="wp"), _w("wc2", par="wp")),
        (
            RE("rh", PC, "z", "li", "handoff", "wc1"),
            RE("rc", PC, "t", "li", "co_create", "wc1"),
        ),
        (_c("c1", "li", "wc1", 30), _c("c2", "z", "wc2", 15), _c("c3", "t", "wp", 10)),
    )
    assert _codes(validate(g_sib), soft=True) == ["unverified_capability_with_mentor"]
    g_no_sib = _g(
        (z, li),
        (_w("wp"), _w("wc1", reqs=req, par="wp"), _w("wc2", par="wp")),
        (RE("rm", PC, "z", "li", "mentor_review", "wc1"),),
        (_c("c1", "li", "wc1", 30), _c("c2", "z", "wc2", 15)),
    )
    assert _codes(validate(g_no_sib), soft=True) == ["unverified_capability_solo"]
    # B2: jr on parent, edge on child_a, mentor on child_b -> solo; mentor on child_a -> with_mentor
    for m_wid, exp in (
        ("child_b", "unverified_capability_solo"),
        ("child_a", "unverified_capability_with_mentor"),
    ):
        g_b2 = _g(
            (z, li),
            (
                _w("parent", reqs=req),
                _w("child_a", par="parent"),
                _w("child_b", par="parent"),
            ),
            (RE("r_b2", PC, "z", "li", "mentor_review", "child_a"),),
            (_c("j_b2", "li", "parent", 20), _c("m_b2", "z", m_wid, 20)),
        )
        r_b2 = validate(g_b2)
        assert r_b2.verdict == "feasible" and _codes(r_b2, soft=True) == [exp]
    jr = _p("jr", (CR("backend", "junior", "confirmed", 2),))
    assert _codes(
        validate(_g((jr,), (_w("wl", reqs=req),), cs=(_c("c", "jr", "wl", 20),))),
        soft=True,
    ) == ["unverified_capability_solo"]

    g_before = _g(
        (z, li), (_w("w_full", reqs=req),), cs=(_c("cz0", "z", "w_full", 80),)
    )
    assert validate(g_before).verdict == "infeasible"
    assert _codes(validate(g_before)) == ["over_capacity"]
    w_ex, w_mn = (
        _w("w_exec", reqs=req),
        WN("w_mentor", "g1", "M", "R", W1, D5, (), "review_mentoring", "w_exec"),
    )
    rels = (RE("rm", PC, "z", "li", "mentor_review", "w_exec"),)
    comms = (
        CE("cz1", "z", "w_mentor", 15, W1, D5, "mentor_review"),
        _c("cl1", "li", "w_exec", 60),
    )
    r_after = validate(
        apply_patch(
            g_before, GraphPatch((SplitWork("w_full", (w_ex, w_mn), rels, comms),))
        )
    )
    assert r_after.verdict == "feasible"
    assert _codes(r_after, soft=True) == ["unverified_capability_with_mentor"]


def test_verdict_priority_and_20_random_invariants() -> None:
    p_bad, p_unk = (
        _p("pb", was=(_wa(W1, 100, 50),)),
        _p("pu", was=(_wa(W1, 100, None, None, "unconfirmed"),)),
    )
    assert (
        validate(
            _g(
                (p_bad, p_unk),
                (_w("w1"),),
                cs=(_c("c1", "pb", "w1", 30), _c("c2", "pu", "w1", 20)),
            )
        ).verdict
        == "infeasible"
    )

    rng = random.Random(2026)
    for i in range(20):
        other, a1, a2, allow_el = (
            rng.choice([10, 20, 30]),
            rng.randint(5, 45),
            rng.randint(5, 45),
            bool(i % 2),
        )
        end = W1 + timedelta(days=4)
        ws = (_w("w1", reqs=(REQ("backend", "mid"),)), _w("w2"))
        cs = (_c("c1", "p1", "w1", a1, W1, end), _c("c2", "p1", "w2", a2, W1, end))
        rep = validate(
            _g((_p("p1", was=(_wa(W1, 100, other),)),), ws, cs=cs),
            allow_elastic=allow_el,
        )
        total, cap = a1 + a2 + other, 100 if allow_el else 70
        assert rep.is_feasible == (rep.hard_violation_count == 0)
        if total > cap:
            assert rep.verdict == "infeasible" and "over_capacity" in _codes(rep)
            assert "elastic_quota_used" not in _codes(rep, soft=True)
        else:
            assert rep.verdict == "feasible"
            if allow_el and total > 70:
                assert "elastic_quota_used" in _codes(rep, soft=True)
            assert "unverified_capability_solo" in _codes(rep, soft=True)

    pkg = Path(__file__).resolve().parents[3] / "app" / "domains" / "scheduling_core"
    assert check_scheduling_core_purity(pkg) == []


@pytest.mark.parametrize(
    ("min_level", "person_level", "person_status", "want_risk"),
    [
        ("", "senior", "confirmed", []),
        ("", "junior", "tentative", []),
        ("", "senior", "unverified", ["unverified_capability_solo"]),
        ("", "L5", "confirmed", ["unverified_capability_solo"]),
        ("L5", "senior", "confirmed", ["unverified_capability_solo"]),
        ("L5", "L5", "confirmed", ["unverified_capability_solo"]),
    ],
)
def test_cb1_capability_empty_and_unregistered_min_level(
    min_level: str,
    person_level: str,
    person_status: str,
    want_risk: list[str],
) -> None:
    p = _p("p", (CR("sql", person_level, person_status, 2),))  # type: ignore[arg-type]
    w = _w("w", reqs=(REQ("sql", min_level),))
    rep = validate(_g((p,), (w,), cs=(_c("c", "p", "w", 30),)))
    assert rep.verdict == "feasible"
    assert _codes(rep, soft=True) == want_risk


@pytest.mark.parametrize("records", [(_wa(W1, 0, None, src="unconfirmed"),), ()])
@pytest.mark.parametrize("allow_elastic", [False, True])
def test_cb4_known_lower_bound_overload_overrides_insufficient_data(
    records: tuple[WeeklyAvailability, ...], allow_elastic: bool
) -> None:
    p = PersonNode("p", weekly_availability=records)
    g = _g(
        (p,), (_w("a"), _w("b")), cs=(_c("ca", "p", "a", 60), _c("cb", "p", "b", 60))
    )
    rep = validate(g, allow_elastic=allow_elastic)
    assert rep.verdict == "infeasible"
    assert {"over_capacity", "insufficient_data"} <= set(_codes(rep))
    assert "elastic_quota_used" not in _codes(rep, soft=True)
    ov = next(f for f in rep.hard_findings if f.code == "over_capacity")
    exp_cap = 0 if records else 100
    assert dict(ov.details) == {
        "total_load": 120,
        "cap": exp_cap,
        "excess_percent": 120 - exp_cap,
        "lower_bound": True,
    }
