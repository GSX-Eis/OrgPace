"""Cross-module integration tests via app.domains.scheduling_core public API."""

from datetime import date, timedelta

import pytest

import app.domains.scheduling_core as sc
from app.domains.scheduling_core import (
    DEFAULT_WORK_ALLOCATION_PERCENT,
    CapabilityRecord,
    CapabilityRequirement,
    CommitmentEdge,
    CpSatGraphSolver,
    GoalNode,
    GraphPatch,
    GraphSolverPort,
    InjectRTFeedback,
    PersonNode,
    ProjectionScope,
    RelationEdge,
    SolverIncompleteError,
    SplitWork,
    ValidationFinding,
    ValidationReport,
    WeeklyAvailability,
    WorkNode,
    WorldGraph,
    apply_patch,
    diff_impact,
    project_dependency,
    project_schedule,
    project_workload,
    validate,
)
from tests.domains.scheduling_core.test_cpsat_contention_eval import (
    EVAL_CASES,
    _roles_to_world_graph,
)
from tests.domains.scheduling_core.test_purity_gate import (
    CORE_DIR,
    check_scheduling_core_purity,
)

pytestmark = pytest.mark.unit

W1 = date(2026, 11, 16)
D5 = W1 + timedelta(days=4)
W2 = W1 + timedelta(weeks=1)
D13 = W2 + timedelta(days=4)
W3 = W1 + timedelta(weeks=2)


def _wa(
    ws: date,
    other: int | None = 10,
    *,
    cap: int = 100,
    reg: int = 70,
    src: str = "confirmed",
) -> WeeklyAvailability:
    return WeeklyAvailability(ws, cap, reg, 100, other, source=src)  # type: ignore[arg-type]


def test_public_api_exports_and_purity_gate() -> None:
    expected = {
        "DEFAULT_WORK_ALLOCATION_PERCENT",
        "WorldGraph",
        "PersonNode",
        "GoalNode",
        "WorkNode",
        "RelationEdge",
        "CommitmentEdge",
        "GraphPatch",
        "apply_patch",
        "validate",
        "ValidationReport",
        "BottleneckDiagnosis",
        "OverloadedPersonWeek",
        "MenteeCandidate",
        "DisplaceableCommitment",
        "diagnose_bottlenecks",
        "project_schedule",
        "project_workload",
        "project_dependency",
        "diff_impact",
        "ProjectionScope",
        "ImpactDiff",
        "GraphSolverPort",
        "CpSatGraphSolver",
        "SolveResult",
        "SolverIncompleteError",
    }
    assert expected <= set(sc.__all__)
    for name in sc.__all__:
        assert hasattr(sc, name)
    assert check_scheduling_core_purity(CORE_DIR) == []


@pytest.mark.parametrize("key", list(EVAL_CASES))
def test_14_cases_solver_validate_and_projections_cross_check(key: str) -> None:
    graph, cur, elastic = _roles_to_world_graph(EVAL_CASES[key])
    in_rep = validate(graph, allow_elastic=elastic)
    solver: GraphSolverPort = CpSatGraphSolver()
    result = solver.solve(graph, allow_elastic=elastic, current_week=cur)

    filled_rep = validate(result.filled_subgraph(), allow_elastic=elastic)
    assert filled_rep.hard_violation_count == 0 and filled_rep.is_feasible

    full_rep = validate(result.graph, allow_elastic=elastic)
    assert set(full_rep.hard_findings) <= set(in_rep.hard_findings)
    unfilled = set(result.unfilled_work_ids)
    for f in full_rep.hard_findings:
        assert f.work_id in unfilled
        if f.code == "dependency_time_inversion":
            det = dict(f.details)
            assert det["source_work_id"] in unfilled
            assert det["target_work_id"] in unfilled

    scope = ProjectionScope(allow_elastic=elastic)
    sched = project_schedule(result.graph, scope)
    work = project_workload(result.graph, scope)
    dep = project_dependency(result.graph, scope)
    assert (
        sched.total_allocated_percent_weeks == work.total_committed_work_percent_weeks
    )
    assert len(sched.goals) == len(result.graph.goals)
    assert not dep.has_cycle
    assert all(not rc.overloaded for rc in dep.resource_conflicts)


def test_unfilled_time_inversion_preserved_and_post_validate_gate_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p1 = PersonNode(
        "p1",
        (CapabilityRecord("be", "senior", "confirmed", 3),),
        (_wa(W1, other=0), _wa(W2, other=0), _wa(W3, other=0)),
    )
    req = (CapabilityRequirement("be", "senior", True),)
    works = (
        WorkNode("a", "g1", "A", "D", W1, D13, req, allocation_percent=75),
        WorkNode("b", "g1", "B", "D", W2, D13, req, allocation_percent=50),
    )
    rels = (RelationEdge("dep:a->b", "work_dependency", "a", "b", "finish_to_start"),)
    g_unfill = WorldGraph((p1,), (GoalNode("g1", "G", W1, D13),), works, rels)

    res_u = CpSatGraphSolver().solve(g_unfill, max_delay_weeks=2, current_week=W1)
    assert res_u.filled_work_ids == () and set(res_u.unfilled_work_ids) == {"a", "b"}
    assert res_u.graph.works == works and res_u.graph.relations == rels
    assert validate(res_u.filled_subgraph()).hard_violation_count == 0
    assert validate(res_u.graph).hard_violation_count == 1

    g_ok = WorldGraph(
        (p1,),
        (GoalNode("g1", "G", W1, D5),),
        (WorkNode("w_ok", "g1", "W", "D", W1, D5, req, allocation_percent=40),),
    )
    monkeypatch.setattr(
        "app.domains.scheduling_core.cpsat_adapter.validate",
        lambda *_a, **_kw: ValidationReport(
            "infeasible",
            (
                ValidationFinding(
                    "over_capacity",
                    "hard_infeasible",
                    "injected",
                    person_id="p1",
                    week_start=W1,
                ),
            ),
        ),
    )
    with pytest.raises(SolverIncompleteError, match="post-solve validate"):
        CpSatGraphSolver().solve(g_ok, current_week=W1)


def test_mixed_dependency_cannot_create_hard_violation() -> None:
    p = PersonNode("p", weekly_availability=(_wa(W1, other=0, cap=0), _wa(W2, other=0)))
    a = WorkNode("a", "g", "A", "D", W1, D5, allocation_percent=40)
    b = WorkNode("b", "g", "B", "D", W2, D13, allocation_percent=75)
    g = WorldGraph(
        (p,),
        (GoalNode("g", "G", W1, D13),),
        (a, b),
        (RelationEdge("ab", "work_dependency", "a", "b", "finish_to_start"),),
    )
    assert validate(g).hard_violation_count == 0
    result = CpSatGraphSolver().solve(g, current_week=W1, max_delay_weeks=1)
    assert result.filled_work_ids == () and set(result.unfilled_work_ids) == {"a", "b"}
    assert validate(result.graph).hard_violation_count == 0


def test_cb1_capability_cross_module_consistency() -> None:
    assert DEFAULT_WORK_ALLOCATION_PERCENT == 70
    p_sr = PersonNode(
        "p_sr",
        (CapabilityRecord("sql", "senior", "confirmed", 5),),
        (_wa(W1, other=0),),
    )
    w_any = WorkNode(
        "w_any",
        "g1",
        "SQL",
        "D",
        W1,
        D5,
        (CapabilityRequirement("sql", "", True),),
        allocation_percent=50,
    )
    g_any = WorldGraph((p_sr,), (GoalNode("g1", "G", W1, D5),), (w_any,))
    res_any = CpSatGraphSolver().solve(g_any, current_week=W1, max_delay_weeks=0)
    assert res_any.filled_work_ids == ("w_any",)
    assert validate(res_any.graph).soft_risks == ()
    bn_any = next(
        b
        for b in project_workload(res_any.graph).capability_bottlenecks
        if b.capability_key == "sql"
    )
    assert bn_any.shortage_percent_weeks == 0 and not bn_any.is_bottleneck

    w_l5 = WorkNode(
        "w_l5",
        "g1",
        "SQL5",
        "D",
        W1,
        D5,
        (CapabilityRequirement("sql", "L5", True),),
        allocation_percent=50,
    )
    g_l5 = WorldGraph(
        (p_sr,),
        (GoalNode("g1", "G", W1, D5),),
        (w_l5,),
        commitments=(CommitmentEdge("c", "p_sr", "w_l5", 50, W1, D5),),
    )
    assert (
        CpSatGraphSolver()
        .solve(
            WorldGraph((p_sr,), (GoalNode("g1", "G", W1, D5),), (w_l5,)),
            current_week=W1,
            max_delay_weeks=0,
        )
        .filled_work_ids
        == ()
    )
    assert [f.code for f in validate(g_l5).soft_risks] == ["unverified_capability_solo"]
    bn_l5 = next(
        b
        for b in project_workload(g_l5).capability_bottlenecks
        if b.capability_key == "sql"
    )
    assert bn_l5.shortage_percent_weeks == 50 and bn_l5.is_bottleneck


def test_filled_subgraph_filters_nested_commitments() -> None:
    p = PersonNode(
        "p",
        weekly_availability=(_wa(W1, other=0),),
        active_commitments=(CommitmentEdge("dup", "p", "a", 10, W1, D5),),
    )
    q = PersonNode(
        "q",
        active=False,
        active_commitments=(CommitmentEdge("qb", "q", "b", 50, W1, D5),),
    )
    a = WorkNode("a", "g", "A", "D", W1, D5, allocation_percent=40)
    b = WorkNode("b", "g", "B", "D", W1, D5, allocation_percent=75)
    shadow = CommitmentEdge("dup", "p", "b", 10, W1, D5)
    g = WorldGraph((p, q), (GoalNode("g", "G", W1, D5),), (a, b), commitments=(shadow,))
    r = CpSatGraphSolver().solve(g, current_week=W1, max_delay_weeks=0)
    assert r.filled_work_ids == ("a",) and r.unfilled_work_ids == ("b",)
    assert any(c.work_id == "b" for c in r.graph.all_commitments())
    sub = r.filled_subgraph()
    assert {c.work_id for c in sub.all_commitments()} == {"a"}
    assert all(c.commitment_id != "dup" for c in sub.all_commitments())
    assert validate(sub).is_feasible


def test_scenario_b_end_to_end_via_package_root() -> None:
    zs = PersonNode(
        "zs",
        (CapabilityRecord("be", "senior", "confirmed", 5),),
        (_wa(W1, other=20),),
    )
    ls = PersonNode(
        "ls",
        (CapabilityRecord("be", "junior", "unverified", 0),),
        (_wa(W1, other=0),),
    )
    req_sr = (CapabilityRequirement("be", "senior", True),)
    req_mid = (CapabilityRequirement("be", "mid", True),)
    w_full = WorkNode(
        "w_full", "g1", "Core", "API", W1, D5, req_sr, allocation_percent=80
    )
    g_before = WorldGraph(
        (zs, ls),
        (GoalNode("g1", "Core", W1, D5),),
        (w_full,),
        commitments=(CommitmentEdge("c0", "zs", "w_full", 80, W1, D5),),
    )

    rep_before = validate(g_before)
    assert rep_before.verdict == "infeasible"
    assert [f.code for f in rep_before.hard_findings] == ["over_capacity"]
    wp_before = project_workload(g_before)
    assert any(r.person_id == "zs" and r.is_overloaded for r in wp_before.person_weeks)

    w_exec = WorkNode(
        "w_exec",
        "g1",
        "Core",
        "API",
        W1,
        D5,
        req_mid,
        "execution",
        allocation_percent=60,
    )
    w_mentor = WorkNode(
        "w_mentor",
        "g1",
        "Mentor",
        "Review",
        W1,
        D5,
        req_sr,
        "review_mentoring",
        parent_work_id="w_exec",
        allocation_percent=15,
    )
    split = SplitWork(
        "w_full",
        (w_exec, w_mentor),
        (
            RelationEdge(
                "rm", "person_collaboration", "zs", "ls", "mentor_review", "w_exec"
            ),
        ),
        (
            CommitmentEdge("cm", "zs", "w_mentor", 15, W1, D5, "mentor_review"),
            CommitmentEdge("ce", "ls", "w_exec", 60, W1, D5, "execution"),
        ),
    )
    g_after = apply_patch(g_before, GraphPatch((split,)))

    rep_after = validate(g_after)
    assert rep_after.verdict == "feasible" and rep_after.hard_violation_count == 0
    assert [f.code for f in rep_after.soft_risks] == [
        "unverified_capability_with_mentor"
    ]

    sp = project_schedule(g_after)
    wp = project_workload(g_after)
    dp = project_dependency(g_after)
    assert (
        sp.total_allocated_percent_weeks == wp.total_committed_work_percent_weeks == 75
    )
    roles = {(p.person_id, p.role_in_work) for w in sp.goals[0].works for p in w.people}
    assert roles == {("zs", "mentor_review"), ("ls", "execution")}
    assert all(not r.is_overloaded for r in wp.person_weeks)
    assert any(
        r.kind == "mentor_review" and r.source_id == "zs" and r.target_id == "ls"
        for r in dp.person_collaborations
    )
    assert dp.resource_conflicts == ()


def test_scenario_c_solver_then_rt_feedback_validate_and_diff_impact() -> None:
    p1 = PersonNode(
        "p1",
        (CapabilityRecord("be", "senior", "confirmed", 3),),
        (_wa(W1, other=10), _wa(W2, other=20)),
    )
    p2 = PersonNode(
        "p2",
        (CapabilityRecord("qa", "mid", "confirmed", 2),),
        (_wa(W1, other=10), _wa(W2, other=20), _wa(W3, other=10)),
    )
    be_req = (CapabilityRequirement("be", "senior", True),)
    qa_req = (CapabilityRequirement("qa", "mid", True),)
    works = (
        WorkNode("w1", "g1", "Backend", "API", W1, D5, be_req, allocation_percent=40),
        WorkNode("w2", "g1", "QA", "Suite", W2, D13, qa_req, allocation_percent=30),
        WorkNode("wr", "g1", "Review", "Doc", W2, D13, be_req, allocation_percent=40),
    )
    rels = (RelationEdge("d12", "work_dependency", "w1", "w2", "finish_to_start"),)
    base = WorldGraph((p1, p2), (GoalNode("g1", "Launch", W1, D13),), works, rels)

    solved = CpSatGraphSolver().solve(base, max_delay_weeks=2, current_week=W1)
    assert (
        set(solved.filled_work_ids) == {"w1", "w2", "wr"}
        and solved.total_delay_weeks == 0
    )
    assert validate(solved.graph).is_feasible

    rt_patch = GraphPatch(
        (
            InjectRTFeedback(
                "work_delay", work_id="w1", delay_days=7, shift_commitments=True
            ),
            InjectRTFeedback(
                "leave", person_id="p2", week_start=W2, capacity_deduction_percent=60
            ),
        )
    )
    after = apply_patch(solved.graph, rt_patch)

    rep_after = validate(after)
    assert rep_after.verdict == "infeasible"
    hard_codes = {f.code for f in rep_after.hard_findings}
    assert {"dependency_time_inversion", "over_capacity"} <= hard_codes
    over_people = {
        (f.person_id, f.week_start)
        for f in rep_after.hard_findings
        if f.code == "over_capacity"
    }
    assert over_people == {("p1", W2), ("p2", W2)}

    imp = diff_impact(solved.graph, after)
    wi = {x.work_id: x for x in imp.work_impacts}
    assert wi["w1"].direct_delay_days == 7
    assert wi["w2"].cascade_delay_days == 5
    assert wi["wr"].cascade_delay_days == 7
    assert imp.max_cascade_delay_days == 7
    assert "d12" in imp.inverted_dependencies
    assert ("w1", "w2") in imp.new_logic_blocking_chains
    assert {("p1", W2), ("p2", W2)} <= set(imp.new_overloaded_weeks)
    assert any(
        c.person_id == "p1"
        and c.week_start == W2
        and c.overloaded
        and c.work_ids == ("w1", "wr")
        for c in imp.new_resource_conflict_chains
    )

    dp_after = project_dependency(after)
    assert any(
        rc.person_id == "p1"
        and rc.week_start == W2
        and rc.overloaded
        and {rc.work_a, rc.work_b} == {"w1", "wr"}
        for rc in dp_after.resource_conflicts
    )
