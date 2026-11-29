"""Differential eval against 14 historical contention cases & boundary tests."""

from collections import defaultdict
from datetime import date, timedelta

import pytest
from ortools.sat.python import cp_model

from app.domains.planning.cpsat import CpSatSolver
from app.domains.planning.solver import Role, RuleSolver, Solution
from app.domains.planning.validator import snapshot_caps
from app.domains.scheduling_core import cpsat_adapter
from app.domains.scheduling_core.cpsat_adapter import (
    CpSatGraphSolver,
    GraphSolverPort,
    SolveResult,
    SolverIncompleteError,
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
    iter_weeks,
)
from scripts.eval_solver import metrics
from tests.eval.planning.contention.cases import load_cases

pytestmark = pytest.mark.unit
EVAL_CASES = load_cases()
W1 = date(2026, 11, 16)
W2, E1, E2 = W1 + timedelta(weeks=1), W1 + timedelta(days=6), W1 + timedelta(days=13)
CAP = (CapabilityRecord("dev", "senior", "confirmed"),)
REQ = (CapabilityRequirement("dev", "senior", True),)


def _wa(
    ws: date, other: int | None = 0, reg: int = 70, ext: int = 0
) -> WeeklyAvailability:
    src = "confirmed" if other is not None else "unconfirmed"
    return WeeklyAvailability(
        ws, 100, reg, 100, other, source=src, external_committed_percent=ext
    )


def _wn(
    wid: str,
    ws: date = W1,
    we: date = E1,
    reqs: tuple[CapabilityRequirement, ...] = (),
    hc: int = 1,
    pct: int = 50,
) -> WorkNode:
    return WorkNode(
        wid, "g1", wid, "d", ws, we, reqs, headcount=hc, allocation_percent=pct
    )


def _roles_to_world_graph(roles: list[Role]) -> tuple[WorldGraph, date, bool]:
    levels = tuple(roles[0].snapshot["rules"]["levels"])
    cur_week = date.fromisoformat(roles[0].snapshot["rules"]["current_week"])
    default_cap, allow_elastic = snapshot_caps(roles[0].snapshot)
    caps: dict[str, dict[str, CapabilityRecord]] = defaultdict(dict)
    avails: dict[str, dict[date, WeeklyAvailability]] = defaultdict(dict)
    active_map: dict[str, bool] = {}
    goals: dict[str, GoalNode] = {}
    works: list[WorkNode] = []
    relations: list[RelationEdge] = []

    for role in roles:
        d = role.snapshot["demand"]
        mk, ws, we = (
            d["capability_key"],
            date.fromisoformat(d["window_start"]),
            date.fromisoformat(d["window_end"]),
        )
        gid = f"goal:{role.key.split('.')[0]}"
        pg = goals.get(gid)
        goals[gid] = GoalNode(
            gid,
            gid,
            ws if pg is None else min(pg.target_start, ws),
            we if pg is None else max(pg.target_end, we),
        )
        reqs = (
            [CapabilityRequirement(mk, d["minimum_level"], True)]
            if d["minimum_level"] is not None
            else []
        )
        reqs.extend(
            CapabilityRequirement(
                ex["key"], ex["minimum_level"] or "", bool(ex["required"])
            )
            for ex in d.get("extra_capabilities", [])
        )
        works.append(
            WorkNode(
                role.key,
                gid,
                f"role-{role.key}",
                mk,
                ws,
                we,
                tuple(reqs),
                headcount=d.get("headcount") or 1,
                allocation_percent=d.get("allocation_percent") or 100,
            )
        )
        relations.extend(
            RelationEdge(
                f"dep:{p}->{role.key}",
                "work_dependency",
                p,
                role.key,
                "finish_to_start",
            )
            for p in role.predecessors
        )
        for cand in role.snapshot["candidates"]:
            pid = cand["employee_id"]
            active_map[pid] = cand["employment_status"] == "active"
            if cand["in_basis"] and cand["level"] is not None:
                caps[pid][mk] = CapabilityRecord(mk, cand["level"], "confirmed")
            for ex in d.get("extra_capabilities", []):
                ek, elvl = ex["key"], cand.get("extra_levels", {}).get(ex["key"])
                if cand["in_basis"] and elvl is not None:
                    caps[pid][ek] = CapabilityRecord(ek, elvl, "confirmed")
            for w in cand["weeks"]:
                wd = date.fromisoformat(w["week_start"])
                avails[pid][wd] = WeeklyAvailability(
                    wd,
                    w["capacity_percent"],
                    default_cap,
                    100,
                    w["other_percent"],
                    w.get("forecast_other_percent"),
                    w["status"],
                    w.get("platform_percent", 0),
                )

    people = tuple(
        PersonNode(
            pid,
            tuple(caps[pid].values()),
            tuple(avails[pid][k] for k in sorted(avails[pid])),
            active=active_map[pid],
        )
        for pid in sorted(active_map)
    )
    return (
        WorldGraph(
            people, tuple(goals.values()), tuple(works), tuple(relations), (), levels
        ),
        cur_week,
        allow_elastic,
    )


def _to_solution(result: SolveResult) -> Solution:
    filled = {
        wid: [
            {
                "employee_id": c.person_id,
                "allocation_percent": c.allocation_percent,
                "start_date": c.start_date.isoformat(),
                "end_date": c.end_date.isoformat(),
            }
            for c in result.graph.commitments
            if c.work_id == wid
        ]
        for wid in result.filled_work_ids
    }
    return Solution(
        filled={k: v for k, v in filled.items() if v}, unfilled=result.unfilled_work_ids
    )


def _assert_zero_hard_violations(result: SolveResult, *, allow_elastic: bool) -> None:
    g, filled_set = result.graph, set(result.filled_work_ids)
    assert filled_set.isdisjoint(result.unfilled_work_ids) and len(filled_set) + len(
        result.unfilled_work_ids
    ) == len(g.works)
    load: dict[tuple[str, date], int] = defaultdict(int)
    for c in g.all_commitments():
        p = g.person(c.person_id)
        assert p is not None and p.active is True
        for ws in iter_weeks(c.start_date, c.end_date):
            load[(c.person_id, ws)] += c.allocation_percent
    for (pid, ws), assigned in load.items():
        wa = g.availability_for_week(pid, ws)
        assert wa is not None and (other := wa.effective_other()[0]) is not None
        cap = (
            wa.effective_elastic_cap() if allow_elastic else wa.effective_regular_cap()
        )
        assert other + wa.external_committed_percent + assigned <= cap
    for rel in g.relations:
        if rel.relation_type == "work_dependency" and rel.target_id in filled_set:
            assert rel.source_id in filled_set
            src, dst = g.work(rel.source_id), g.work(rel.target_id)
            assert src is not None and dst is not None
            assert (
                dst.window_start > src.window_end
                if rel.kind == "finish_to_start"
                else dst.window_start >= src.window_start
            )


@pytest.mark.parametrize("key", list(EVAL_CASES))
def test_contention_eval_parity_and_determinism(key: str) -> None:
    roles = EVAL_CASES[key]
    graph, cur_week, allow_elastic = _roles_to_world_graph(roles)
    before = WorldGraph(
        graph.people,
        graph.goals,
        graph.works,
        graph.relations,
        graph.commitments,
        graph.capability_levels,
    )
    solver: GraphSolverPort = CpSatGraphSolver()
    res1 = solver.solve(graph, allow_elastic=allow_elastic, current_week=cur_week)
    res2 = solver.solve(graph, allow_elastic=allow_elastic, current_week=cur_week)
    assert graph == before and res1 == res2
    _assert_zero_hard_violations(res1, allow_elastic=allow_elastic)

    rule_s = metrics(roles, RuleSolver().solve(roles))
    cp_s = metrics(roles, CpSatSolver().solve(roles))
    g_s = metrics(roles, _to_solution(res1))
    assert g_s["violations"] == 0 and res1.total_delay_weeks * 5 == g_s["delay"]
    assert (g_s["filled"], -g_s["delay"]) >= (rule_s["filled"], -rule_s["delay"])
    assert (g_s["filled"], -g_s["delay"]) >= (cp_s["filled"], -cp_s["delay"])
    if key.startswith("trap-"):
        assert (g_s["filled"], -g_s["delay"]) > (rule_s["filled"], -rule_s["delay"] + 4)


def test_leave_relay_and_adjacent_commitment_merge() -> None:
    graph, cur_week, allow_elastic = _roles_to_world_graph(EVAL_CASES["leave-relay"])
    res = CpSatGraphSolver().solve(
        graph, allow_elastic=allow_elastic, current_week=cur_week
    )
    edges = [c for c in res.graph.commitments if c.work_id == "1.1"]
    assert (
        "1.1" in res.filled_work_ids
        and len(edges) == 2
        and {c.person_id for c in edges} == {"01", "02"}
    )

    solo = WorldGraph(
        (PersonNode("p1", CAP, (_wa(W1, 10), _wa(W2, 10))),),
        (GoalNode("g1", "G", W1, E2),),
        (_wn("w1", W1, E2, REQ),),
    )
    solo_res = CpSatGraphSolver().solve(solo, current_week=W1)
    assert solo_res.filled_work_ids == ("w1",)
    assert solo_res.graph.commitments == (
        CommitmentEdge("sol:w1:p1:2026-11-16:2026-11-29", "p1", "w1", 50, W1, E2),
    )


def test_timeout_and_non_optimal_raise_solver_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph, cur_week, _ = _roles_to_world_graph([EVAL_CASES["trap-primary"][0]])
    readings = iter((0.0, 0.0, 0.0, 0.0, 10.0))
    monkeypatch.setattr(cpsat_adapter, "perf_counter", lambda: next(readings))
    monkeypatch.setattr(
        cp_model.CpSolver,
        "solve",
        lambda *_a: pytest.fail("Expired model reached CpSolver.solve"),
    )
    with pytest.raises(SolverIncompleteError, match="time budget exhausted"):
        CpSatGraphSolver().solve(graph, current_week=cur_week, timeout_seconds=10.0)
    monkeypatch.undo()
    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda *_a: cp_model.UNKNOWN)
    with pytest.raises(SolverIncompleteError, match="did not prove optimality"):
        CpSatGraphSolver().solve(graph, current_week=cur_week)


def test_inactive_unconfirmed_missing_and_elastic_boundaries() -> None:
    people = (
        PersonNode("inactive", CAP, (_wa(W1, 0),), active=False),
        PersonNode("unconfirmed", CAP, (_wa(W1, None),)),
        PersonNode("missing", CAP, ()),
        PersonNode("ext_blocked", CAP, (_wa(W1, 0, ext=60),)),
        PersonNode("tight", CAP, (_wa(W1, 30),)),
    )
    g = WorldGraph(people, (GoalNode("g1", "G", W1, E1),), (_wn("w_need", reqs=REQ),))
    res_reg = CpSatGraphSolver().solve(g, allow_elastic=False, current_week=W1)
    assert (
        res_reg.filled_work_ids == ()
        and res_reg.unfilled_work_ids == ("w_need",)
        and res_reg.graph.commitments == ()
    )
    _assert_zero_hard_violations(res_reg, allow_elastic=False)

    res_ela = CpSatGraphSolver().solve(g, allow_elastic=True, current_week=W1)
    assert res_ela.filled_work_ids == ("w_need",) and [
        c.person_id for c in res_ela.graph.commitments
    ] == ["tight"]
    _assert_zero_hard_violations(res_ela, allow_elastic=True)

    res_hc = CpSatGraphSolver().solve(
        WorldGraph(people, g.goals, (_wn("w_hc2", reqs=REQ, hc=2),)),
        allow_elastic=True,
        current_week=W1,
    )
    assert res_hc.unfilled_work_ids == ("w_hc2",) and res_hc.graph.commitments == ()


def test_dependency_cycles_and_start_to_start_constraints() -> None:
    people = (PersonNode("p1", CAP, (_wa(W1, 0, reg=100), _wa(W2, 0, reg=100))),)
    g = WorldGraph(
        people,
        (GoalNode("g1", "G", W1, E2),),
        (
            _wn("cyc_a", pct=30),
            _wn("cyc_b", pct=30),
            _wn("down_c", W2, E2, pct=30),
            _wn("indep", pct=40),
        ),
        (
            RelationEdge("r1", "work_dependency", "cyc_a", "cyc_b", "start_to_start"),
            RelationEdge("r2", "work_dependency", "cyc_b", "cyc_a", "start_to_start"),
            RelationEdge("r3", "work_dependency", "cyc_b", "down_c", "finish_to_start"),
        ),
    )
    res = CpSatGraphSolver().solve(g, current_week=W1, max_delay_weeks=2)
    assert res.filled_work_ids == ("indep",) and set(res.unfilled_work_ids) == {
        "cyc_a",
        "cyc_b",
        "down_c",
    }
    _assert_zero_hard_violations(res, allow_elastic=False)

    g_ss = WorldGraph(
        (PersonNode("p1", CAP, (_wa(W1, 100, reg=100), _wa(W2, 0, reg=100))),),
        (GoalNode("g1", "G", W1, E2),),
        (_wn("pred", pct=40), _wn("succ", pct=40)),
        (RelationEdge("ss", "work_dependency", "pred", "succ", "start_to_start"),),
    )
    res_ss = CpSatGraphSolver().solve(g_ss, current_week=W1, max_delay_weeks=2)
    pred_w, succ_w = res_ss.graph.work("pred"), res_ss.graph.work("succ")
    assert (
        set(res_ss.filled_work_ids) == {"pred", "succ"}
        and res_ss.total_delay_weeks == 2
    )
    assert pred_w is not None and pred_w.window_start == W2
    assert succ_w is not None and succ_w.window_start == W2
    _assert_zero_hard_violations(res_ss, allow_elastic=False)
