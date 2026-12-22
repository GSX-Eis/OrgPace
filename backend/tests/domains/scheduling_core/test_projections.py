"""Unit tests for scheduling_core pure projections, CPM, and diff_impact."""

from dataclasses import replace
from datetime import date

import pytest

from app.domains.scheduling_core.patch import (
    AddRelation,
    AddWork,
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
    DEFAULT_WORK_ALLOCATION_PERCENT,
    CapabilityRecord,
    CapabilityRequirement,
    CommitmentEdge,
    GoalNode,
    PersonNode,
    RelationEdge,
    WeeklyAvailability,
    WorkNode,
    WorldGraph,
    iter_weeks,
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


def _oracle_conserved(g: WorldGraph, scope: ProjectionScope | None = None) -> None:
    """Independent WorldGraph oracle verifying 3-view conservation without _ctx."""
    sc = scope or ProjectionScope()
    sp, wp, dp = (
        project_schedule(g, sc),
        project_workload(g, sc),
        project_dependency(g, sc),
    )

    def _ok(s: date, e: date) -> bool:
        return (sc.window_start is None or e >= sc.window_start) and (
            sc.window_end is None or s <= sc.window_end
        )

    w_ok = {
        w.work_id
        for w in g.works
        if (sc.goal_ids is None or w.goal_id in sc.goal_ids)
        and _ok(w.window_start, w.window_end)
    }
    p_ok = {
        p.person_id
        for p in g.people
        if sc.person_ids is None or p.person_id in sc.person_ids
    }
    exp_pw: dict[tuple[str, date], int] = {}
    exp_alloc = 0
    for c in g.all_commitments():
        if c.work_id in w_ok and c.person_id in p_ok and _ok(c.start_date, c.end_date):
            cs = max(c.start_date, sc.window_start) if sc.window_start else c.start_date
            ce = min(c.end_date, sc.window_end) if sc.window_end else c.end_date
            for ws in iter_weeks(cs, ce):
                exp_pw[(c.person_id, ws)] = (
                    exp_pw.get((c.person_id, ws), 0) + c.allocation_percent
                )
                exp_alloc += c.allocation_percent
    assert (
        sp.total_allocated_percent_weeks
        == exp_alloc
        == wp.total_committed_work_percent_weeks
    )
    for r in wp.person_weeks:
        assert r.committed_work_percent == exp_pw.get((r.person_id, r.week_start), 0)
    exp_deps = {
        r.relation_id
        for r in g.relations
        if r.relation_type == "work_dependency"
        and r.source_id in w_ok
        and r.target_id in w_ok
    }
    exp_cols = {
        r.relation_id
        for r in g.relations
        if r.relation_type == "person_collaboration"
        and r.work_id in w_ok
        and r.source_id in p_ok
        and r.target_id in p_ok
    }
    assert {r.relation_id for r in dp.work_dependencies} == exp_deps
    assert {r.relation_id for r in dp.person_collaborations} == exp_cols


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
    plan_a = ap(
        base,
        GP(
            (
                SW(
                    "w0",
                    (wa1, wa2),
                    ra,
                    (
                        _ce("ca1", "p1", "wa1", 40, W1, D5),
                        _ce("ca2", "p2", "wa2", 40, W2, D13),
                    ),
                ),
            )
        ),
    )

    wb1, wb2 = (
        _w("wb1", W1, D5, (REQ("be", "mid"), REQ("fe", "mid")), "co_design", 30),
        _w("wb2", W1, D13, (REQ("fe", "mid"),), alloc=25),
    )
    rb = (RE("rb_c", "person_collaboration", "p3", "p2", "co_create", "wb1"),)
    plan_b = ap(
        base,
        GP(
            (
                SW(
                    "w0",
                    (wb1, wb2),
                    rb,
                    (
                        _ce("cb1", "p3", "wb1", 30, W1, D5),
                        _ce("cb2", "p2", "wb2", 25, W1, D13),
                    ),
                ),
            )
        ),
    )

    _oracle_conserved(plan_a)
    _oracle_conserved(plan_b)
    _oracle_conserved(
        plan_b,
        ProjectionScope(person_ids=frozenset({"p3"}), window_start=W1, window_end=D5),
    )
    wp_a, wp_b = project_workload(plan_a), project_workload(plan_b)
    dp_a, dp_b = project_dependency(plan_a), project_dependency(plan_b)
    assert (
        wp_a.total_committed_work_percent_weeks == 80
        and wp_a.total_platform_load_percent_weeks == 140
    )
    assert (
        wp_b.total_committed_work_percent_weeks == 80
        and wp_b.total_platform_load_percent_weeks == 140
    )
    assert {r.relation_id for r in dp_a.work_dependencies} == {
        "ra_d"
    } and dp_a.resource_conflicts == ()
    assert dp_b.work_dependencies == () and dp_b.resource_conflicts == ()
    late = ap(plan_a, GP((RT("work_delay", work_id="wa2", delay_days=7),)))
    _oracle_conserved(
        late,
        ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W3, window_end=D20),
    )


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
    _oracle_conserved(after)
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

    imp = diff_impact(
        base, ap(base, GP((RT("work_delay", work_id="w1", delay_days=5),)))
    )
    wi = {x.work_id: x for x in imp.work_impacts}
    assert (
        wi["w1"].direct_delay_days == 5
        and wi["w2"].cascade_delay_days == 5
        and wi["w3"].cascade_delay_days == 5
        and wi["wr"].cascade_delay_days == 7
    )
    assert imp.max_cascade_delay_days == 7 and imp.goal_impacts[0].delay_days == 5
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

    c2_g = WorldGraph(
        (p1,),
        (GoalNode("g1", "G", W1, D5),),
        (_w("a", W1, D5), _w("b", W1, D5)),
        (
            RE("r12", "work_dependency", "a", "b", "finish_to_start"),
            RE("r21", "work_dependency", "b", "a", "finish_to_start"),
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


@pytest.mark.parametrize(
    "case",
    [
        "b1_existing",
        "b1_ss_cycle",
        "b2_logic_to_rc",
        "b2_raw_conflict",
        "b3_ss_res",
        "b4_scope_exit",
        "b4_scoped_symmetry",
        "b5_missing_avail",
        "b5_zero_cap_wa",
        "b6_cap_level",
    ],
)
def test_gate1_blocker_regressions(case: str) -> None:
    p = _p("p", (), tuple(_wa(d, 100, 0) for d in (W1, W2, W3, _d(23))))
    g = GoalNode("g1", "G", W1, _d(27))
    if case == "b1_existing":
        x = WorldGraph(
            (p,),
            (g,),
            (_w("a", W1, D5), _w("b", _d(3), _d(7))),
            (RE("r12", "work_dependency", "a", "b", "finish_to_start"),),
        )
        assert diff_impact(x, x).new_logic_blocking_chains == ()
    elif case == "b1_ss_cycle":
        x = WorldGraph(
            (p,),
            (g,),
            (_w("a", W1, D5), _w("b", W1, D5)),
            (RE("r12", "work_dependency", "a", "b", "start_to_start"),),
        )
        y = ap(
            x,
            GP(
                (AddRelation(RE("r21", "work_dependency", "b", "a", "start_to_start")),)
            ),
        )
        imp = diff_impact(x, y)
        assert imp.new_dependency_cycles == (
            ("a", "b"),
        ) and imp.new_logic_blocking_chains == (("a", "b"),)
        assert (
            diff_impact(y, y).new_dependency_cycles == ()
            and diff_impact(y, y).new_logic_blocking_chains == ()
        )
    elif case == "b2_logic_to_rc":
        x = WorldGraph(
            (p,),
            (g,),
            (_w("a", W1, D5), _w("b", W2, D13), _w("c", W3, D20)),
            (RE("r12", "work_dependency", "a", "b", "finish_to_start"),),
            (_ce("cb", "p", "b", 60, W2, D13), _ce("cc", "p", "c", 60, W3, D20)),
        )
        z = diff_impact(x, ap(x, GP((RT("work_delay", work_id="a", delay_days=9),))))
        wi = {i.work_id: i for i in z.work_impacts}
        assert (
            wi["a"].cascade_delay_days,
            wi["b"].cascade_delay_days,
            wi["c"].cascade_delay_days,
        ) == (9, 7, 7)
        assert wi["b"].after_effective_end == D20 and wi["c"].after_effective_end >= _d(
            27
        )
        assert any(
            i.person_id == "p"
            and i.week_start == W3
            and i.work_ids == ("b", "c")
            and i.overloaded
            for i in z.new_resource_conflict_chains
        )
        rebuilt = WorldGraph(
            (p,),
            (g,),
            (_w("b", W3, D20), _w("c", _d(23), wi["c"].after_effective_end)),
            commitments=(
                _ce("cb", "p", "b", 60, W3, D20),
                _ce("cc", "p", "c", 60, _d(23), wi["c"].after_effective_end),
            ),
        )
        assert not any(w.is_overloaded for w in project_workload(rebuilt).person_weeks)
    elif case == "b2_raw_conflict":
        x = WorldGraph(
            (p,),
            (g,),
            (_w("a", W1, _d(8)), _w("b", W2, D13)),
            (RE("r12", "work_dependency", "a", "b", "finish_to_start"),),
            (_ce("ca", "p", "a", 60, W1, _d(8)), _ce("cb", "p", "b", 60, W2, D13)),
        )
        y = ap(x, GP((RT("work_delay", work_id="a", delay_days=7),)))
        assert project_dependency(y).resource_conflicts[0].overloaded
        z = diff_impact(x, y)
        assert ("p", W2) in z.new_overloaded_weeks and any(
            i.week_start == W2 and i.work_ids == ("a", "b") and i.overloaded
            for i in z.new_resource_conflict_chains
        )
    elif case == "b3_ss_res":
        x = WorldGraph(
            (p,),
            (g,),
            (_w("a", W1, D5), _w("b", W1, D5)),
            (RE("r21", "work_dependency", "b", "a", "start_to_start"),),
            (_ce("ca", "p", "a", 40, W1, D5), _ce("cb", "p", "b", 40, W1, D5)),
        )
        z = project_dependency(x)
        assert z.resource_conflicts[0].overloaded and z.logic_critical_path_days == 5
        assert (
            z.resource_constrained_critical_path == ("b", "a")
            and z.resource_constrained_critical_path_days == 10
        )
    elif case == "b4_scope_exit":
        x = WorldGraph((), (replace(g, target_end=D20),), (_w("a", W1, D5),))
        z = diff_impact(
            x,
            ap(x, GP((RT("work_delay", work_id="a", delay_days=7),))),
            ProjectionScope(window_start=W1, window_end=D5),
        )
        assert [(i.work_id, i.direct_delay_days) for i in z.work_impacts] == [("a", 7)]
        assert z.max_cascade_delay_days == 7 and z.goal_impacts[0].delay_days == 7
    elif case == "b4_scoped_symmetry":
        sc = ProjectionScope(window_start=W1, window_end=D5)
        x1 = WorldGraph(
            (p,),
            (g,),
            (_w("a", W1, D13),),
            commitments=(_ce("ca", "p", "a", 80, W1, D13),),
        )
        assert diff_impact(x1, x1, sc).new_overloaded_weeks == ()
        x2 = WorldGraph(
            (PersonNode("p", active=False),),
            (g,),
            (_w("a", W1, D13),),
            commitments=(_ce("ca", "p", "a", 60, W2, D13),),
        )
        assert diff_impact(x2, x2, sc).inactive_assigned_works == ()
    elif case == "b5_missing_avail":
        x = WorldGraph(
            (_p("p"),),
            (g,),
            (_w("a", W1, D5), _w("b", W1, D5)),
            commitments=(_ce("ca", "p", "a", 60, W1, D5),),
        )
        y = ap(x, GP((UpsertCommitment(_ce("cb", "p", "b", 60, W1, D5)),)))
        row = project_workload(y).person_weeks[0]
        assert (
            row.total_load_percent == 120
            and row.is_insufficient_data
            and row.free_regular_percent == 0
            and row.is_overloaded
        )
        assert (
            project_dependency(y).resource_conflicts[0].overloaded
            and ("p", W1) in diff_impact(x, y).new_overloaded_weeks
        )
    elif case == "b5_zero_cap_wa":
        q_z = PersonNode("p", weekly_availability=(WA(W1, 0),))
        xz = WorldGraph(
            (q_z,),
            (g,),
            (_w("a", W1, D5), _w("b", W1, D5)),
            commitments=(
                _ce("ca", "p", "a", 10, W1, D5),
                _ce("cb", "p", "b", 10, W1, D5),
            ),
        )
        row = project_workload(xz).person_weeks[0]
        edge = project_dependency(xz).resource_conflicts[0]
        assert row.is_insufficient_data and row.regular_cap_percent == 0
        assert row.is_overloaded and edge.overloaded and edge.cap_percent == 0
    else:
        q = _p(
            "p",
            (CR("dev", "junior", "confirmed", 1), CR("ops", "senior", "confirmed", 1)),
            (_wa(W1, 100, 0),),
        )
        w_s = _w("a", W1, D5, (REQ("dev", "senior"),), alloc=50)
        b_dev = next(
            b
            for b in project_workload(
                WorldGraph((q,), (g,), (w_s,))
            ).capability_bottlenecks
            if b.capability_key == "dev"
        )
        assert (
            b_dev.demand_percent_weeks == 50
            and b_dev.available_regular_percent_weeks == 0
            and b_dev.is_bottleneck
            and b_dev.shortage_percent_weeks == 50
        )
        # Same-week multi-level demand on one capability must not double-count headroom
        w_m1, w_m2 = (
            _w("m1", W1, D5, (REQ("ops", "senior"),), alloc=50),
            _w("m2", W1, D5, (REQ("ops", "junior"),), alloc=40),
        )
        b_ops = next(
            b
            for b in project_workload(
                WorldGraph((q,), (g,), (w_m1, w_m2))
            ).capability_bottlenecks
            if b.capability_key == "ops"
        )
        assert (
            b_ops.demand_percent_weeks == 90
            and b_ops.available_regular_percent_weeks == 70
            and b_ops.is_bottleneck
            and b_ops.shortage_percent_weeks == 20
        )


def test_gate2_cb1_cb2_cb3_cb5_regressions() -> None:
    g_node = GoalNode("g1", "G", W1, D13)
    # CB1: empty minimum_level accepts any registered level; unregistered "L5" is bottleneck
    p_sr = _p("p", (CR("sql", "senior", "confirmed", 2),), (_wa(W1, 100, 0),))
    bn_any = project_workload(
        WorldGraph((p_sr,), (g_node,), (_w("w", W1, D5, (REQ("sql", ""),), alloc=50),))
    ).capability_bottlenecks[0]
    assert bn_any.shortage_percent_weeks == 0 and not bn_any.is_bottleneck
    bn_l5 = project_workload(
        WorldGraph(
            (p_sr,), (g_node,), (_w("w", W1, D5, (REQ("sql", "L5"),), alloc=50),)
        )
    ).capability_bottlenecks[0]
    assert bn_l5.shortage_percent_weeks == 50 and bn_l5.is_bottleneck

    # CB2a: scoped diff_impact keeps out-of-window commitments when tracked work shifts out
    p1 = _p("p1", (), (_wa(W1, 100, 10), _wa(W2, 100, 10)))
    g_cb2 = WorldGraph(
        (p1,),
        (g_node, GoalNode("g2", "G2", W1, D13)),
        (
            _w("w1", W1, D5, alloc=40),
            WN("w2", "g2", "W2", "D", W2, D13, allocation_percent=40),
        ),
        commitments=(
            _ce("c1", "p1", "w1", 40, W1, D5),
            _ce("c2", "p1", "w2", 40, W2, D13),
        ),
    )
    g_cb2_after = ap(g_cb2, GP((RT("work_delay", work_id="w1", delay_days=7),)))
    imp_cb2 = diff_impact(
        g_cb2,
        g_cb2_after,
        ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5),
    )
    assert ("p1", W2) in imp_cb2.new_overloaded_weeks

    # CB2b: pure external nested commitment without WorkNode / WeeklyAvailability
    g_ext = WorldGraph(
        (
            PersonNode(
                "p", active_commitments=(_ce("ext", "p", "outside", 60, W1, D5),)
            ),
        ),
        (g_node,),
    )
    wp_ext = project_workload(g_ext)
    assert wp_ext.total_platform_load_percent_weeks == 60
    assert len(wp_ext.person_weeks) == 1
    assert wp_ext.person_weeks[0].total_load_percent == 60
    assert wp_ext.person_weeks[0].is_insufficient_data

    # CB2c: duplicate week_start WeeklyAvailability uses first record (consistent with types/validator)
    p_dup = _p("p", (), (_wa(W1, 100, 0), _wa(W1, 0, 0)))
    wp_dup = project_workload(
        WorldGraph(
            (p_dup,),
            (g_node,),
            (_w("w", W1, D5),),
            commitments=(_ce("c", "p", "w", 50, W1, D5),),
        )
    )
    assert wp_dup.person_weeks[0].regular_cap_percent == 70
    assert not wp_dup.person_weeks[0].is_overloaded

    # CB3: allocation_percent=None defaults to 70 and partial W1 commitment does not drop W2 demand
    p_cap = _p(
        "p", (CR("be", "senior", "confirmed", 2),), (_wa(W1, 100, 0), _wa(W2, 100, 30))
    )
    g_cb3 = WorldGraph(
        (p_cap,),
        (g_node,),
        (_w("w", W1, D13, (REQ("be", "mid"),), alloc=None),),
        commitments=(_ce("c1", "p", "w", 40, W1, D5),),
    )
    bn_cb3 = project_workload(g_cb3).capability_bottlenecks[0]
    assert DEFAULT_WORK_ALLOCATION_PERCENT == 70
    assert bn_cb3.demand_percent_weeks == 140
    assert bn_cb3.available_regular_percent_weeks == 110
    assert bn_cb3.shortage_percent_weeks == 30 and bn_cb3.is_bottleneck

    # CB5: delayed work landing in unconfirmed week populates new_insufficient_data_weeks
    p_ins = _p("p", (), (_wa(W1, 100, 0), _wa(W2, 100, None, None, "unconfirmed")))
    g_cb5 = WorldGraph(
        (p_ins,),
        (g_node,),
        (_w("a", W1, D5, alloc=40),),
        commitments=(_ce("ca", "p", "a", 40, W1, D5),),
    )
    g_cb5_after = ap(g_cb5, GP((RT("work_delay", work_id="a", delay_days=7),)))
    assert diff_impact(g_cb5, g_cb5_after).new_insufficient_data_weeks == (("p", W2),)
    assert diff_impact(g_cb5_after, g_cb5_after).new_insufficient_data_weeks == ()
    assert diff_impact(
        g_cb5, g_cb5_after, ProjectionScope(window_start=W1, window_end=D5)
    ).new_insufficient_data_weeks == (("p", W2),)
    # CB5 cascade: a -> FS -> b pushes b into p2's unconfirmed W3 during propagation
    p2_ins = _p("p2", (), (_wa(W2, 100, 0), _wa(W3, 100, None, None, "unconfirmed")))
    g_cas = WorldGraph(
        (p_ins, p2_ins),
        (g_node,),
        (_w("a", W1, D5, alloc=40), _w("b", W2, D13, alloc=40)),
        (RE("dep", "work_dependency", "a", "b", "finish_to_start"),),
        (_ce("ca", "p", "a", 40, W1, D5), _ce("cb", "p2", "b", 40, W2, D13)),
    )
    g_cas_after = ap(g_cas, GP((RT("work_delay", work_id="a", delay_days=7),)))
    assert diff_impact(g_cas, g_cas_after).new_insufficient_data_weeks == (
        ("p", W2),
        ("p2", W3),
    )


@pytest.mark.parametrize(
    "pct,other,over", [(20, None, ()), (80, 0, ()), (40, 0, (("p", W2),))]
)
def test_scoped_cross_window_new_blockers_are_symmetric(
    pct: int, other: int | None, over: tuple[tuple[str, date], ...]
) -> None:
    p = PersonNode(
        "p",
        weekly_availability=(_wa(W1, 100, 0), _wa(W2, 100, other)),
        active_commitments=(_ce("ext", "p", "outside", pct, W2, D13),),
    )
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, D13),),
        (_w("w", W1, D5, alloc=40),),
        commitments=(_ce("c", "p", "w", 40, W1, D5),),
    )
    a = ap(g, GP((RT("work_delay", work_id="w", delay_days=7),)))
    s = ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5)
    expected = diff_impact(g, a)
    got = diff_impact(g, a, s)
    assert expected.new_overloaded_weeks == over
    assert expected.new_insufficient_data_weeks == ()
    assert got.new_overloaded_weeks == over
    assert got.new_insufficient_data_weeks == ()
    # C4: ordinary project_workload remains strictly scoped to W1
    wp = project_workload(g, s)
    assert [r.week_start for r in wp.person_weeks] == [W1]


@pytest.mark.parametrize(
    ("ext_pct", "other", "has_wa", "want_over", "want_ins"),
    [
        (20, None, True, (), ()),
        (80, 0, True, (), ()),
        (40, 0, True, (("p", W2),), ()),
        (120, None, False, (), ()),
        (80, None, False, (("p", W2),), ()),
        (0, None, False, (), (("p", W2),)),
    ],
)
def test_scoped_cross_window_ext_committed_and_missing_wa_symmetry(
    ext_pct: int,
    other: int | None,
    has_wa: bool,
    want_over: tuple[tuple[str, date], ...],
    want_ins: tuple[tuple[str, date], ...],
) -> None:
    was = (
        (
            _wa(W1, 100, 0),
            WA(
                W2,
                100,
                70,
                100,
                other,
                None,
                "confirmed" if other is not None else "unconfirmed",
                ext_pct,
            ),
        )
        if has_wa
        else (_wa(W1, 100, 0),)
    )
    active = (
        ()
        if has_wa or ext_pct == 0
        else (_ce("ext", "p", "outside", ext_pct, W2, D13),)
    )
    p = PersonNode("p", weekly_availability=was, active_commitments=active)
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, D13),),
        (_w("w", W1, D5, alloc=40),),
        commitments=(_ce("c", "p", "w", 40, W1, D5),),
    )
    a = ap(g, GP((RT("work_delay", work_id="w", delay_days=7),)))
    s = ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5)
    expected, got = diff_impact(g, a), diff_impact(g, a, s)
    assert expected.new_overloaded_weeks == want_over
    assert expected.new_insufficient_data_weeks == want_ins
    assert got.new_overloaded_weeks == want_over
    assert got.new_insufficient_data_weeks == want_ins


def test_long_dependency_chain_cyclic_scc_no_recursion_error() -> None:
    n = 1200
    works = tuple(_w(f"w{i}", W1, D5) for i in range(n))
    rels = tuple(
        RE(f"r{i}", "work_dependency", f"w{i}", f"w{i + 1}", "start_to_start")
        for i in range(n - 1)
    )
    g = WorldGraph((), (GoalNode("g1", "G", W1, D5),), works, rels)
    a = ap(
        g,
        GP(
            (
                AddRelation(
                    RE("rback", "work_dependency", f"w{n - 1}", "w0", "start_to_start")
                ),
            )
        ),
    )
    imp = diff_impact(g, a)
    assert len(imp.new_dependency_cycles) == 1
    assert len(imp.new_dependency_cycles[0]) == n


@pytest.mark.parametrize("delay", [False, True])
def test_common_observed_week_counts_new_cross_window_work(delay: bool) -> None:
    p = PersonNode(
        "p",
        weekly_availability=tuple(_wa(w, 100, 0) for w in (W1, W2, W3)),
        active_commitments=(_ce("ext", "p", "outside", 40, W2, D13),),
    )
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, D20),),
        (_w("w", W1, D13, alloc=20),),
        commitments=(_ce("c", "p", "w", 20, W2, D13),),
    )
    a = ap(
        g,
        GP(
            (
                AddWork(_w("new", W1, D13, alloc=40)),
                UpsertCommitment(_ce("newc", "p", "new", 40, W1, D13)),
            )
        ),
    )
    if delay:
        a = ap(a, GP((RT("work_delay", work_id="w", delay_days=7),)))
    s = ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5)
    assert diff_impact(g, a).new_overloaded_weeks == (("p", W2),)
    assert diff_impact(g, a, s).new_overloaded_weeks == (("p", W2),)


def test_common_observed_week_counts_propagated_new_work() -> None:
    p = PersonNode(
        "p",
        weekly_availability=tuple(_wa(w, 100, 0) for w in (W1, W2, W3)),
        active_commitments=(_ce("ext", "p", "outside", 40, W2, D13),),
    )
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, D20),),
        (_w("w", W1, D13, alloc=20), _w("source", W1, D5)),
        commitments=(_ce("c", "p", "w", 20, W2, D13),),
    )
    a = ap(
        g,
        GP(
            (
                RT("work_delay", work_id="w", delay_days=7),
                AddWork(_w("new", W1, D5, alloc=40)),
                UpsertCommitment(_ce("newc", "p", "new", 40, W1, D5)),
                AddRelation(
                    RE("r", "work_dependency", "source", "new", "finish_to_start")
                ),
            )
        ),
    )
    s = ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5)
    assert diff_impact(g, a).new_overloaded_weeks == (("p", W2),)
    assert diff_impact(g, a, s).new_overloaded_weeks == (("p", W2),)


def test_common_observed_week_step0_observed_then_step1_replaced_overload() -> None:
    p = PersonNode(
        "p",
        weekly_availability=tuple(_wa(w, 100, 0) for w in (W1, W2, W3)),
        active_commitments=(_ce("ext", "p", "outside", 40, W2, D13),),
    )
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, D20),),
        (
            _w("w", W1, D13, alloc=20),
            _w("src_w", W1, D5),
            _w("src_new", W1, D5),
        ),
        (RE("rw", "work_dependency", "src_w", "w", "finish_to_start"),),
        (_ce("c", "p", "w", 20, W2, D13),),
    )
    # In after: Step 0 still has w at W2 (20+40=60 <= 70, so W2 enters obs_a);
    # Step 1 shifts src_w -> w (W2->W3) and src_new -> new (W1->W2, 40+40=80 > 70).
    a = ap(
        g,
        GP(
            (
                RT("work_delay", work_id="src_w", delay_days=7),
                AddWork(_w("new", W1, D5, alloc=40)),
                UpsertCommitment(_ce("newc", "p", "new", 40, W1, D5)),
                AddRelation(
                    RE("rnew", "work_dependency", "src_new", "new", "finish_to_start")
                ),
            )
        ),
    )
    s = ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5)
    assert diff_impact(g, a).new_overloaded_weeks == (("p", W2),)
    assert diff_impact(g, a, s).new_overloaded_weeks == (("p", W2),)


def test_common_observed_week_out_of_window_child_commitment_shifts_with_work() -> None:
    p = PersonNode(
        "p",
        weekly_availability=tuple(_wa(w, 100, 0) for w in (W1, W2, W3)),
        active_commitments=(_ce("ext3", "p", "outside", 40, W3, D20),),
    )
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, D20),),
        (
            _w("w", W1, D13, alloc=20),
            _w("other_w", W1, D5, alloc=40),
            _w("source", W1, _d(8)),
        ),
        commitments=(
            _ce("c", "p", "w", 20, W2, D13),
            _ce("co", "p", "other_w", 40, W1, D5),
        ),
    )
    # new spans W1..W2 while its child commitment newc is only in W2 (outside W1 scope).
    # Step 0 on W2: c(20)+newc(40)=60 <= 70; Step 1: source pushes new/newc -> W3 (20+40+40=100>70)
    # and other_w -> W2 (40 <= 70, no W2 ghost from unshifted newc).
    a = ap(
        g,
        GP(
            (
                RT("work_delay", work_id="w", delay_days=7),
                AddWork(_w("new", W1, D13, alloc=40)),
                UpsertCommitment(_ce("newc", "p", "new", 40, W2, D13)),
                AddRelation(
                    RE("r1", "work_dependency", "source", "new", "finish_to_start")
                ),
                AddRelation(
                    RE("r2", "work_dependency", "source", "other_w", "finish_to_start")
                ),
            )
        ),
    )
    s = ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=D5)
    u, sc = diff_impact(g, a), diff_impact(g, a, s)
    assert u.new_overloaded_weeks == (("p", W3),)
    assert sc.new_overloaded_weeks == (("p", W3),)
    assert [r.week_start for r in project_workload(a, s).person_weeks] == [W1]


_N2021_CASES = [
    ("p1,p2", ("wk:ck:150", "wo:o:70"), ("p1:wo:70",), "ck", 130, 20, True),
    ("p1", ("w1:ck:40", "w2:o:30"), ("p1:w1:40", "p1:w2:30"), "ck", 70, 0, False),
    (
        "p1",
        ("wk:ck:60", "w1:o:25", "w2::35"),
        ("p1:w1:25", "p1:w2:35"),
        "ck",
        40,
        20,
        True,
    ),
    ("p1", ("wm:ck1+ck2:50", "w3:ck3:60"), ("p1:wm:50",), "ck1", 100, 0, False),
    ("p1", ("wm:ck1+ck2:50", "w3:ck3:60"), ("p1:wm:50",), "ck2", 100, 0, False),
    ("p1", ("wm:ck1+ck2:50", "w3:ck3:60"), ("p1:wm:50",), "ck3", 50, 10, True),
    ("p1", ("wr:ck:60", "wo:~ck:60"), ("p1:wo:60",), "ck", 40, 20, True),
]


@pytest.mark.parametrize(
    ("pids_s", "wspec", "cspec", "ck", "avail", "shortage", "bn_flag"), _N2021_CASES
)
def test_nere2021_bottleneck_deducts_only_non_ck_commitments(
    pids_s: str,
    wspec: tuple[str, ...],
    cspec: tuple[str, ...],
    ck: str,
    avail: int,
    shortage: int,
    bn_flag: bool,
) -> None:
    wa = WA(W1, 100, 100, 100, 0, None, "confirmed")
    caps = tuple(CR(k, "senior", "confirmed", 2) for k in ("ck", "ck1", "ck2", "ck3"))
    wks = tuple(
        _w(
            wid,
            W1,
            D5,
            tuple(
                REQ(k.lstrip("~"), "mid", not k.startswith("~"))
                for k in ks.split("+")
                if k
            ),
            alloc=int(a),
        )
        for wid, ks, a in (s.split(":") for s in wspec)
    )
    cms = tuple(
        _ce(f"c{i}", p, w, int(pct), W1, D5)
        for i, (p, w, pct) in enumerate(s.split(":") for s in cspec)
    )
    ps = tuple(_p(pid, caps, (wa,)) for pid in pids_s.split(","))
    g = WorldGraph(ps, (GoalNode("g1", "G", W1, D5),), wks, commitments=cms)
    bn = next(
        b for b in project_workload(g).capability_bottlenecks if b.capability_key == ck
    )
    res = (
        bn.available_regular_percent_weeks,
        bn.shortage_percent_weeks,
        bn.is_bottleneck,
    )
    assert res == (avail, shortage, bn_flag)


@pytest.mark.parametrize(
    ("g2_pct", "ov", "has_p2"),
    [(60, True, False), (30, False, False), (60, True, True)],
)
def test_nere2017_single_goal_detects_cross_goal_resource_conflicts(
    g2_pct: int, ov: bool, has_p2: bool
) -> None:
    wa = WA(W1, 100, 100, 100, 0, None, "confirmed")
    wks: list[WN] = [
        _w("w1", W1, D5, alloc=60),
        WN("w2", "g2", "W2", "D", W1, D5, allocation_percent=g2_pct),
    ]
    cms = [_ce("c1", "p1", "w1", 60, W1, D5), _ce("c2", "p1", "w2", g2_pct, W1, D5)]
    if has_p2:
        wks.append(WN("w3", "g2", "W3", "D", W1, D5, allocation_percent=50))
        cms += [_ce("c3", "p2", "w2", 60, W1, D5), _ce("c4", "p2", "w3", 50, W1, D5)]
    ps = (_p("p1", (), (wa,)), *([_p("p2", (), (wa,))] if has_p2 else ()))
    gs = (GoalNode("g1", "G1", W1, D5), GoalNode("g2", "G2", W1, D5))
    dp = project_dependency(
        WorldGraph(ps, gs, tuple(wks), commitments=tuple(cms)),
        ProjectionScope(goal_ids=frozenset({"g1"})),
    )
    assert len(dp.resource_conflicts) == 1
    rc = dp.resource_conflicts[0]
    assert {rc.work_a, rc.work_b} == {"w1", "w2"} and rc.person_id == "p1"
    assert rc.combined_load_percent == 60 + g2_pct and rc.overloaded is ov

    p_s = PersonNode("p1", weekly_availability=(_wa(W1, 100, 0), _wa(W2, 100, 0)))
    w_s = (
        _w("w1", W1, D5, alloc=40),
        WN("w2n", "g2", "W2N", "D", W2, D13, allocation_percent=40),
    )
    c_s = (_ce("c1", "p1", "w1", 40, W1, D5), _ce("c2", "p1", "w2n", 40, W2, D13))
    gw2 = WorldGraph(
        (p_s,),
        (GoalNode("g1", "G1", W1, D13), GoalNode("g2", "G2", W1, D13)),
        w_s,
        commitments=c_s,
    )
    imp = diff_impact(
        gw2,
        ap(gw2, GP((RT("work_delay", work_id="w1", delay_days=7),))),
        ProjectionScope(goal_ids=frozenset({"g1"})),
    )
    assert any(
        set(ch.work_ids) == {"w1", "w2n"} and ch.overloaded
        for ch in imp.new_resource_conflict_chains
    )


@pytest.mark.parametrize(
    ("caps", "ek", "es"),
    [
        (
            (
                CR("a", "mid", "confirmed", 2),
                CR("b", "mid", "tentative", 1),
                CR("c", "mid", "unverified", 0),
            ),
            ("a", "b"),
            (("a", "confirmed"), ("b", "tentative")),
        ),
        (
            (CR("a", "mid", "tentative", 1), CR("a", "senior", "confirmed", 3)),
            ("a",),
            (("a", "confirmed"),),
        ),
        ((CR("c", "mid", "unverified", 0),), (), ()),
    ],
)
def test_nere2014_idle_capability_preserves_and_dedups_status(
    caps: tuple[CR, ...], ek: tuple[str, ...], es: tuple[tuple[str, str], ...]
) -> None:
    wp = project_workload(
        WorldGraph(
            (_p("p_idle", caps, (_wa(W1, 100, 0),)),), (GoalNode("g1", "G", W1, D5),)
        )
    )
    assert len(wp.idle_capabilities) == (1 if ek else 0)
    if ek:
        ic = wp.idle_capabilities[0]
        assert ic.capability_keys == ek and ic.capability_statuses == es


def test_nere2021_out_of_window_commitment_on_same_cap_work_is_deducted() -> None:
    wa1 = WA(W1, 100, 100, 100, 0, None, "confirmed")
    wa2 = WA(W2, 100, 100, 100, 0, None, "confirmed")
    p = _p("pa", (CR("py", "senior", "confirmed", 2),), (wa1, wa2))
    w1 = _w("w_wk1", W1, D5, (REQ("py", "mid", True),), alloc=50)
    w2 = _w("w_wk2", W2, D13, (REQ("py", "mid", True),), alloc=80)
    c_spill = _ce("c_spill", "pa", "w_wk1", 50, W1, D13)
    g = WorldGraph(
        (p,), (GoalNode("g1", "G", W1, D13),), (w1, w2), commitments=(c_spill,)
    )
    bn_w2 = next(
        b
        for b in project_workload(
            g, ProjectionScope(window_start=W2, window_end=D13)
        ).capability_bottlenecks
        if b.capability_key == "py"
    )
    bn_all = next(
        b
        for b in project_workload(g).capability_bottlenecks
        if b.capability_key == "py"
    )
    assert (
        bn_w2.demand_percent_weeks,
        bn_w2.available_regular_percent_weeks,
        bn_w2.shortage_percent_weeks,
    ) == (80, 50, 30)
    assert (
        bn_all.demand_percent_weeks,
        bn_all.available_regular_percent_weeks,
        bn_all.shortage_percent_weeks,
    ) == (130, 150, 30)
    assert bn_all.is_bottleneck is True


@pytest.mark.parametrize(
    ("pct_a", "pct_b", "exp_days", "exp_path"),
    [(60, 60, 10, ("w_a", "w_b")), (40, 40, 5, ("w_a",))],
)
def test_nere2017_single_goal_rcp_includes_only_overloaded_cross_goal_conflicts(
    pct_a: int, pct_b: int, exp_days: int, exp_path: tuple[str, ...]
) -> None:
    wa1 = WA(W1, 100, 100, 100, 0, None, "confirmed")
    wa2 = WA(W2, 100, 100, 100, 0, None, "confirmed")
    p1 = _p("p1", (), (wa1, wa2))
    p2 = _p("p2", (), (wa1, wa2))
    w_a = _w("w_a", W1, D5, alloc=pct_a)
    w_b = WN("w_b", "g2", "WB", "D", W1, D5, allocation_percent=pct_b)
    w_iso = WN("w_iso", "g3", "WI", "D", W1, D20, allocation_percent=20)
    cms = (
        _ce("c1", "p1", "w_a", pct_a, W1, D5),
        _ce("c2", "p1", "w_b", pct_b, W1, D5),
        _ce("c3", "p2", "w_b", 30, W1, D5),
        _ce("c4", "p2", "w_iso", 20, W2, D20),
    )
    g = WorldGraph(
        (p1, p2),
        (
            GoalNode("g1", "G1", W1, D20),
            GoalNode("g2", "G2", W1, D20),
            GoalNode("g3", "G3", W1, D20),
        ),
        (w_a, w_b, w_iso),
        commitments=cms,
    )
    dp_g1 = project_dependency(g, ProjectionScope(goal_ids=frozenset({"g1"})))
    assert dp_g1.logic_critical_path_days == 5
    assert dp_g1.resource_constrained_critical_path == exp_path
    assert dp_g1.resource_constrained_critical_path_days == exp_days
    if exp_days == 10:
        dp_all = project_dependency(
            WorldGraph(
                (p1,),
                (GoalNode("g1", "G1", W1, D5), GoalNode("g2", "G2", W1, D5)),
                (w_a, w_b),
                commitments=cms[:2],
            )
        )
        assert (
            dp_g1.resource_constrained_critical_path_days
            == dp_all.resource_constrained_critical_path_days
        )


def test_nere2017_single_goal_diff_impact_propagates_fixed_external_conflict() -> None:
    was = tuple(WA(w, 100, 100, 100, 0, None, "confirmed") for w in (W1, W2, W3))
    p1 = _p("p1", (), was)
    w1 = _w("w1", W1, D5, alloc=60)
    w2 = WN("w2", "g2", "W2", "D", W2, D13, allocation_percent=60)
    w3 = _w("w3", W2, D13, alloc=20)
    g = WorldGraph(
        (p1,),
        (GoalNode("g1", "G1", W1, D20), GoalNode("g2", "G2", W1, D20)),
        (w1, w2, w3),
        (RE("r13", "work_dependency", "w1", "w3", "finish_to_start"),),
        (_ce("c1", "p1", "w1", 60, W1, D5), _ce("c2", "p1", "w2", 60, W2, D13)),
    )
    after = ap(g, GP((RT("work_delay", work_id="w1", delay_days=7),)))
    imp = diff_impact(g, after, ProjectionScope(goal_ids=frozenset({"g1"})))
    wi_map = {wi.work_id: wi for wi in imp.work_impacts}
    assert [gi.goal_id for gi in imp.goal_impacts] == ["g1"]
    assert wi_map["w1"].direct_delay_days == 7
    assert wi_map["w1"].after_effective_end == D20
    assert wi_map["w1"].cascade_delay_days == 14
    assert wi_map["w1"].blocked_by_work_ids == ("w2",)
    assert wi_map["w3"].blocked_by_work_ids == ("w1",)
    assert wi_map["w3"].after_effective_end > D20


def test_nere2017_single_goal_partial_week_rcp() -> None:
    p = _p("p", (), (WA(W1, 100, 100, 100, 0, None, "confirmed"),))
    a = _w("a", W1, D5, alloc=60)
    b = WN("b", "g2", "B", "D", W1, D5, allocation_percent=60)
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G1", W1, D5),),
        (a,),
        commitments=(
            _ce("ca", "p", "a", 60, W1, D5),
            _ce("cb", "p", "b", 60, _d(3), D5),
        ),
        external_works=(b,),
    )
    dp = project_dependency(
        g,
        ProjectionScope(goal_ids=frozenset({"g1"}), window_start=W1, window_end=W1),
    )
    assert [(r.combined_load_percent, r.overloaded) for r in dp.resource_conflicts] == [
        (120, True)
    ]
    assert dp.resource_constrained_critical_path == ("a", "b")
    assert dp.resource_constrained_critical_path_days == 10


def test_single_goal_external_block_respects_early_commitment() -> None:
    w4, w5 = date(2026, 11, 23), date(2026, 11, 30)
    e5 = date(2026, 12, 4)
    was = tuple(
        WA(w, 100, 100, 100, 0, None, "confirmed") for w in (W1, W2, W3, w4, w5)
    )
    p = _p("p", (), was)
    a = _w("a", W2, D13, alloc=60)
    b = WN("b", "g2", "B", "D", W3, D20, allocation_percent=60)
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, e5), GoalNode("g2", "G2", W3, D20)),
        (a, b),
        commitments=(
            _ce("ca", "p", "a", 60, W1, D13),
            _ce("cb", "p", "b", 60, W3, D20),
        ),
    )
    scope = ProjectionScope(goal_ids=frozenset({"g1"}))
    assert not project_dependency(g, scope).resource_conflicts
    h = ap(g, GP((RT("work_delay", work_id="a", delay_days=7),)))
    wi = diff_impact(g, h, scope).work_impacts[0]
    assert (wi.after_effective_end, wi.cascade_delay_days) == (e5, 21)


@pytest.mark.parametrize(
    ("commit_start", "exp_end", "exp_delay"),
    [
        pytest.param(_d(6), date(2026, 11, 30), 17, id="nere2069-neg-3d-offset"),
        pytest.param(W2, date(2026, 11, 27), 14, id="nere2069-zero-offset"),
        pytest.param(_d(11), date(2026, 11, 27), 14, id="nere2069-pos-2d-offset"),
    ],
)
def test_single_goal_external_block_commitment_offset_boundaries(
    commit_start: date, exp_end: date, exp_delay: int
) -> None:
    w4, w5 = date(2026, 11, 23), date(2026, 11, 30)
    e5 = date(2026, 12, 4)
    was = tuple(
        WA(w, 100, 100, 100, 0, None, "confirmed") for w in (W1, W2, W3, w4, w5)
    )
    p = _p("p", (), was)
    a = _w("a", W2, D13, alloc=60)
    b = WN("b", "g2", "B", "D", W3, D20, allocation_percent=60)
    g = WorldGraph(
        (p,),
        (GoalNode("g1", "G", W1, e5), GoalNode("g2", "G2", W3, D20)),
        (a, b),
        commitments=(
            _ce("ca", "p", "a", 60, commit_start, D13),
            _ce("cb", "p", "b", 60, W3, D20),
        ),
    )
    scope = ProjectionScope(goal_ids=frozenset({"g1"}))
    assert not project_dependency(g, scope).resource_conflicts
    h = ap(g, GP((RT("work_delay", work_id="a", delay_days=7),)))
    wi = diff_impact(g, h, scope).work_impacts[0]
    assert (wi.after_effective_end, wi.cascade_delay_days, wi.blocked_by_work_ids) == (
        exp_end,
        exp_delay,
        ("b",),
    )
    # Re-verifying the reported cascade shift clears the external conflict completely.
    shift_from_after = exp_delay - wi.direct_delay_days
    h_resolved = ap(
        h,
        GP(
            (
                RT(
                    "work_delay",
                    work_id="a",
                    delay_days=shift_from_after,
                    shift_commitments=True,
                ),
            )
        ),
    )
    assert not project_dependency(h_resolved, scope).resource_conflicts


def test_single_goal_external_block_readvances_same_pair_for_staggered_commitments() -> (
    None
):
    w4, w5 = date(2026, 11, 23), date(2026, 11, 30)
    e5 = date(2026, 12, 4)
    was = tuple(
        WA(w, 100, 100, 100, 0, None, "confirmed") for w in (W1, W2, W3, w4, w5)
    )
    p1, p2 = _p("p1", (), was), _p("p2", (), was)
    a = _w("a", W2, D13, alloc=60)
    b = WN("b", "g2", "B", "D", W3, D20, allocation_percent=60)
    g = WorldGraph(
        (p1, p2),
        (GoalNode("g1", "G", W1, e5), GoalNode("g2", "G2", W3, D20)),
        (a, b),
        commitments=(
            _ce("ca1", "p1", "a", 60, W2, D13),
            _ce("ca2", "p2", "a", 60, W1, D5),
            _ce("cb1", "p1", "b", 60, W3, D20),
            _ce("cb2", "p2", "b", 60, W3, D20),
        ),
    )
    scope = ProjectionScope(goal_ids=frozenset({"g1"}))
    assert not project_dependency(g, scope).resource_conflicts
    h = ap(g, GP((RT("work_delay", work_id="a", delay_days=7),)))
    wi = diff_impact(g, h, scope).work_impacts[0]
    assert (wi.after_effective_end, wi.cascade_delay_days, wi.blocked_by_work_ids) == (
        e5,
        21,
        ("b",),
    )
    h_resolved = ap(
        h, GP((RT("work_delay", work_id="a", delay_days=14, shift_commitments=True),))
    )
    assert not project_dependency(h_resolved, scope).resource_conflicts


def test_forecast_only_week_is_unconfirmed() -> None:
    week = WA(date(2026, 12, 7), 100, forecast_other_percent=80, source="agent_auto")
    person = PersonNode("e", weekly_availability=(week,))
    (row,) = project_workload(WorldGraph(people=(person,))).person_weeks
    assert row.used_forecast is True
    assert row.total_load_percent == 80
    assert row.load_state == "unconfirmed"


def _hold(cid: str, pct: int, wid: str = "w") -> CE:
    return replace(_ce(cid, "e", wid, pct, W2, D13), is_hold=True)


@pytest.mark.parametrize(
    ("case", "edges", "forecast", "hold", "used_forecast", "total"),
    [
        ("forecast_only_no_hold", (), True, 0, True, 80),
        ("forecast_week_with_hold", (_hold("h1", 20),), True, 20, True, 100),
        (
            "formal_not_counted",
            (_ce("f", "e", "w", 30, W2, D13), _hold("h", 20)),
            False,
            20,
            False,
            60,
        ),
        ("two_holds_sum", (_hold("h1", 20), _hold("h2", 10)), False, 30, False, 40),
        ("out_of_scope_work_hold", (_hold("hx", 25, "x"),), False, 25, False, 35),
    ],
)
def test_nere2712_hold_percent_counts_only_pending_hold_edges(
    case: str,
    edges: tuple[CE, ...],
    forecast: bool,
    hold: int,
    used_forecast: bool,
    total: int,
) -> None:
    wa = (
        WA(W2, 100, 70, 100, None, 80, "agent_auto")
        if forecast
        else WA(W2, 100, 70, 100, 10, None, "confirmed")
    )
    goals = (GoalNode("g1", "G", W2, D13, 1), GoalNode("g2", "X", W2, D13, 1))
    works = (_w("w", W2, D13), WN("x", "g2", "x", "D", W2, D13))
    # same commitment_id listed on the person AND the graph must count once
    person = replace(
        PersonNode("e", weekly_availability=(wa,)), active_commitments=edges[:1]
    )
    g = WorldGraph(people=(person,), goals=goals, works=works, commitments=edges)
    scope = ProjectionScope(goal_ids=frozenset({"g1"}))
    (row,) = [r for r in project_workload(g, scope).person_weeks if r.week_start == W2]
    assert (row.hold_percent, row.used_forecast, row.total_load_percent) == (
        hold,
        used_forecast,
        total,
    ), case
