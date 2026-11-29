"""Unit tests for scheduling_core pure projections, CPM, and diff_impact."""

from dataclasses import replace
from datetime import date

import pytest

from app.domains.scheduling_core.patch import (
    AddRelation,
    GraphPatch,
    InjectRTFeedback,
    SplitWork,
    UpsertCommitment,
    apply_patch,
)
from app.domains.scheduling_core.projections import (
    ProjectionScope,
    diff_impact,
    project_dependency,
    project_schedule,
    project_workload,
)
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

pytestmark = pytest.mark.unit


def _d(day: int) -> date:
    return date(2026, 11, day)


W1, D5, W2, D13, W3, D20 = _d(2), _d(6), _d(9), _d(13), _d(16), _d(20)
WA, CR, REQ = WeeklyAvailability, CapabilityRecord, CapabilityRequirement
WN, CE, RE = WorkNode, CommitmentEdge, RelationEdge
GP, RT, SW, ap = GraphPatch, InjectRTFeedback, SplitWork, apply_patch


def _wa(
    ws: date,
    cap: int = 100,
    other: int | None = 10,
    fc: int | None = None,
    src: str = "confirmed",
) -> WA:
    return WA(ws, cap, 70, 100, other, fc, src)  # type: ignore[arg-type]


def _p(
    pid: str, caps: tuple[CR, ...] = (), was: tuple[WA, ...] = (), dept: str = "eng"
) -> PersonNode:
    return PersonNode(pid, caps, was, (), frozenset(), True, (("dept", dept),))


def _w(
    wid: str,
    s: date,
    e: date,
    reqs: tuple[REQ, ...] = (),
    kind: str = "execution",
    alloc: int | None = None,
) -> WN:
    return WN(wid, "g1", wid, "D", s, e, reqs, kind, allocation_percent=alloc)  # type: ignore[arg-type]


def _ce(
    cid: str, pid: str, wid: str, pct: int, s: date, e: date, role: str = "execution"
) -> CE:
    return CE(cid, pid, wid, pct, s, e, role)


def _assert_conserved(g: WorldGraph, scope: ProjectionScope | None = None) -> None:
    sp, wp, dp = (
        project_schedule(g, scope),
        project_workload(g, scope),
        project_dependency(g, scope),
    )
    assert sp.total_allocated_percent_weeks == wp.total_committed_work_percent_weeks
    pw_s = sum(
        len(seg.weeks)
        for gs in sp.goals
        for ws in gs.works
        for p in ws.people
        for seg in p.segments
    )
    assert sp.total_person_weeks == pw_s
    for r in wp.person_weeks:
        assert r.committed_work_percent == sum(v for _, v in r.work_loads)
    assert all(rc.combined_load_percent >= 0 for rc in dp.resource_conflicts)


def test_o1_scenario_a_two_composite_teams_conserved() -> None:
    w12 = (_wa(W1), _wa(W2))
    p1 = _p("p1", (CR("be", "senior", "confirmed", 3),), w12, "eng")
    p2 = _p("p2", (CR("fe", "mid", "confirmed", 2),), w12, "prod")
    p3 = _p(
        "p3",
        (CR("be", "mid", "tentative", 1), CR("fe", "mid", "confirmed", 2)),
        w12,
        "ai",
    )
    w0 = _w("w0", W1, D13, (REQ("be", "mid"), REQ("fe", "mid")), alloc=40)
    base = WorldGraph((p1, p2, p3), (GoalNode("g1", "Demo", W1, D13, 1),), (w0,))

    wa1, wa2 = (
        _w("wa1", W1, D5, (REQ("be", "mid"),), alloc=40),
        _w("wa2", W2, D13, (REQ("fe", "mid"),), alloc=40),
    )
    ra = (
        RE("ra_d", "work_dependency", "wa1", "wa2", "finish_to_start"),
        RE("ra_c", "person_collaboration", "p1", "p2", "handoff", "wa2"),
    )
    ca = (_ce("ca1", "p1", "wa1", 40, W1, D5), _ce("ca2", "p2", "wa2", 40, W2, D13))
    plan_a = ap(base, GP((SW("w0", (wa1, wa2), ra, ca),)))

    wb1 = _w("wb1", W1, D5, (REQ("be", "mid"), REQ("fe", "mid")), "co_design", 30)
    wb2 = _w("wb2", W1, D13, (REQ("fe", "mid"),), alloc=25)
    rb = (RE("rb_c", "person_collaboration", "p3", "p2", "co_create", "wb1"),)
    cb = (_ce("cb1", "p3", "wb1", 30, W1, D5), _ce("cb2", "p2", "wb2", 25, W1, D13))
    plan_b = ap(base, GP((SW("w0", (wb1, wb2), rb, cb),)))

    _assert_conserved(plan_a)
    _assert_conserved(plan_b)
    _assert_conserved(
        plan_b,
        ProjectionScope(person_ids=frozenset({"p3"}), window_start=W1, window_end=D5),
    )
    # Scope window past goal.target_end still preserves Goal if Work overlaps window
    late = ap(plan_a, GP((RT("work_delay", work_id="wa2", delay_days=7),)))
    _assert_conserved(
        late,
        ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W3, window_end=D20),
    )
    assert project_schedule(plan_a).total_allocated_percent_weeks == 80
    assert project_schedule(plan_b).total_allocated_percent_weeks == 80
    assert {
        r.relation_id for r in project_dependency(plan_a).person_collaborations
    } == {"ra_c"}
    assert {
        r.relation_id for r in project_dependency(plan_b).person_collaborations
    } == {"rb_c"}


def test_o2_scenario_b_mentoring_split_syncs_all_three_views() -> None:
    zs = _p("zs", (CR("be", "senior", "confirmed", 5),), (_wa(W1, 100, 20),), "core")
    ls = _p(
        "ls",
        (CR("be", "junior", "unverified", 0), CR("qa", "mid", "confirmed", 2)),
        (_wa(W1, 100, 0),),
        "ops",
    )
    w_big = _w("w_big", W1, D5, (REQ("be", "senior"),), alloc=80)
    before = WorldGraph(
        (zs, ls),
        (GoalNode("g1", "Core", W1, D5),),
        (w_big,),
        commitments=(_ce("c0", "zs", "w_big", 80, W1, D5),),
    )

    wp_b = project_workload(before)
    zs_r = next(r for r in wp_b.person_weeks if r.person_id == "zs")
    assert (
        zs_r.is_overloaded
        and zs_r.total_load_percent == 100
        and zs_r.regular_used_percent == 70
    )
    assert any(
        b.capability_key == "be" and b.is_bottleneck and b.shortage_percent_weeks == 30
        for b in wp_b.capability_bottlenecks
    )
    assert [i.person_id for i in wp_b.idle_capabilities] == ["ls"]

    wr, we = (
        _w("wr", W1, D5, (REQ("be", "senior"),), "review_mentoring", 15),
        _w("we", W1, D5, (REQ("be", "mid"),), "execution", 60),
    )
    rm = (RE("rm", "person_collaboration", "zs", "ls", "mentor_review", "we"),)
    cm = (
        _ce("cm", "zs", "wr", 15, W1, D5, "mentor_review"),
        _ce("ce", "ls", "we", 60, W1, D5, "execution"),
    )
    after = ap(before, GP((SW("w_big", (wr, we), rm, cm),)))
    _assert_conserved(after)
    sp_a, wp_a, dp_a = (
        project_schedule(after),
        project_workload(after),
        project_dependency(after),
    )
    roles = {
        (p.person_id, p.role_in_work) for ws in sp_a.goals[0].works for p in ws.people
    }
    assert roles == {("zs", "mentor_review"), ("ls", "execution")}
    assert all(not r.is_overloaded for r in wp_a.person_weeks)
    assert any(
        r.kind == "mentor_review" and r.source_id == "zs" and r.target_id == "ls"
        for r in dp_a.person_collaborations
    )


def test_o3_scenario_c_rt_feedback_cascade_and_resource_conflict() -> None:
    p1 = _p("p1", (CR("be", "senior", "confirmed", 3),), (_wa(W1), _wa(W2)))
    p2 = _p("p2", (CR("qa", "mid", "confirmed", 2),), (_wa(W1), _wa(W2), _wa(W3)))
    ws = (
        _w("w1", W1, D5),
        _w("w2", _d(7), _d(11)),
        _w("w3", _d(12), _d(16)),
        _w("wr", W2, D13),
    )
    rels = (
        RE("d12", "work_dependency", "w1", "w2", "finish_to_start"),
        RE("d23", "work_dependency", "w2", "w3", "finish_to_start"),
    )
    cs = (
        _ce("c1", "p1", "w1", 40, W1, D5),
        _ce("c2", "p2", "w2", 30, _d(7), _d(11)),
        _ce("c3", "p2", "w3", 30, _d(12), _d(16)),
        _ce("cr", "p1", "wr", 40, W2, D13),
    )
    base = WorldGraph((p1, p2), (GoalNode("g1", "Launch", W1, _d(16)),), ws, rels, cs)

    delayed = ap(base, GP((RT("work_delay", work_id="w1", delay_days=5),)))
    imp = diff_impact(base, delayed)
    wi = {x.work_id: x for x in imp.work_impacts}
    assert (
        wi["w1"].direct_delay_days == 5
        and wi["w2"].cascade_delay_days == 5
        and wi["w3"].cascade_delay_days == 5
    )
    assert imp.max_cascade_delay_days == 5 and imp.goal_impacts[0].delay_days == 5
    assert (
        "d12" in imp.inverted_dependencies
        and ("w1", "w2", "w3") in imp.new_logic_blocking_chains
    )
    assert ("p1", W2) in imp.new_overloaded_weeks
    assert any(
        c.person_id == "p1"
        and c.week_start == W2
        and c.overloaded
        and c.work_ids == ("w1", "wr")
        for c in imp.new_resource_conflict_chains
    )

    base2 = ap(base, GP((UpsertCommitment(_ce("c1b", "p1", "w2", 20, W2, D13)),)))
    rt2 = ap(base2, GP((RT("leave", "p1", None, W2, 40), RT("person_offboard", "p2"))))
    imp2 = diff_impact(base2, rt2)
    assert ("p1", W2) in imp2.new_overloaded_weeks
    assert ("p2", "w2") in imp2.inactive_assigned_works and (
        "p2",
        "w3",
    ) in imp2.inactive_assigned_works
    assert diff_impact(base, base).max_cascade_delay_days == 0


@pytest.mark.parametrize("mode", ["sequential", "same_week_overloaded"])
def test_o4_resource_constrained_critical_path_exceeds_logic_cpm(mode: str) -> None:
    p1 = _p("p1", (), (_wa(W1), _wa(W2)))
    s2, e2 = (W2, D13) if mode == "sequential" else (W1, D5)
    ws, cs = (
        (_w("w1", W1, D5), _w("w2", s2, e2)),
        (_ce("c1", "p1", "w1", 40, W1, D5), _ce("c2", "p1", "w2", 40, s2, e2)),
    )
    dp = project_dependency(
        WorldGraph((p1,), (GoalNode("g1", "G", W1, D13),), ws, (), cs)
    )
    assert not dp.has_cycle and dp.logic_critical_path_days == 5
    assert (
        dp.resource_constrained_critical_path == ("w1", "w2")
        and dp.resource_constrained_critical_path_days == 10
    )


def test_o5_o6_cycle_safety_purity_and_workload_boundaries() -> None:
    was = (
        _wa(W1, 100, None, 40, "agent_auto"),
        _wa(W2, 100, None, None, "unconfirmed"),
        _wa(W3, 80, 30),
    )
    p1 = _p("p1", (CR("be", "mid", "confirmed", 1),), was)
    ws = (_w("w1", W1, D5), _w("w2", W2, D13), _w("w3", W3, D20))
    rels = (
        RE("r1", "work_dependency", "w1", "w2", "finish_to_start"),
        RE("r2", "work_dependency", "w2", "w3", "finish_to_start"),
        RE("r3", "work_dependency", "w3", "w1", "start_to_start"),
    )
    cs = (
        _ce("c1", "p1", "w1", 20, W1, D5),
        _ce("c2", "p1", "w2", 20, W2, D13),
        _ce("c3", "p1", "w3", 60, W3, D20),
    )
    cyc_g = WorldGraph((p1,), (GoalNode("g1", "G", W1, D20),), ws, rels, cs)
    snap = replace(cyc_g)

    dp1, dp2 = project_dependency(cyc_g), project_dependency(cyc_g)
    assert (
        dp1 == dp2
        and dp1.has_cycle
        and dp1.logic_critical_path == ()
        and dp1.resource_constrained_critical_path == ()
    )
    assert project_schedule(cyc_g) == project_schedule(cyc_g) and project_workload(
        cyc_g
    ) == project_workload(cyc_g)
    assert diff_impact(cyc_g, cyc_g) == diff_impact(cyc_g, cyc_g) and cyc_g == snap

    wp = project_workload(cyc_g, ProjectionScope(allow_elastic=True))
    bw = {r.week_start: r for r in wp.person_weeks}
    assert bw[W1].used_forecast and bw[W1].free_regular_percent == 10
    assert bw[W2].is_insufficient_data and bw[W2].free_regular_percent == 0
    assert (
        bw[W3].is_overloaded
        and bw[W3].total_load_percent == 90
        and bw[W3].regular_used_percent == 70
        and bw[W3].elastic_used_percent == 10
    )
    assert wp.idle_capabilities[0].free_windows == ((W1, 10),)

    # 2-node cycle + allow_elastic toggles resource_conflict overloaded flag
    c2_g = WorldGraph(
        (p1,),
        (GoalNode("g1", "G", W1, D5),),
        (_w("a", W1, D5), _w("b", W1, D5)),
        (
            RE("r_12", "work_dependency", "a", "b", "finish_to_start"),
            RE("r_21", "work_dependency", "b", "a", "finish_to_start"),
        ),
        (_ce("ca", "p1", "a", 40, W1, D5), _ce("cb", "p1", "b", 10, W1, D5)),
    )
    assert project_dependency(c2_g).has_cycle
    dp_reg = project_dependency(replace(c2_g, relations=()))
    dp_ela = project_dependency(
        replace(c2_g, relations=()), ProjectionScope(allow_elastic=True)
    )
    assert (
        dp_reg.resource_conflicts[0].overloaded
        and not dp_ela.resource_conflicts[0].overloaded
    )
    assert (
        ap(
            cyc_g,
            GP(
                (
                    AddRelation(
                        RE("r4", "person_collaboration", "p1", "p1", "parallel", "w1")
                    ),
                )
            ),
        )
        != cyc_g
    )
