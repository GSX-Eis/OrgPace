"""Differential eval against 14 frozen historical contention golden baselines."""

from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Literal

import pytest
from ortools.sat.python import cp_model

from app.domains.scheduling_core import cpsat_adapter as ca
from app.domains.scheduling_core import types as st
from tests.domains.scheduling_core.contention_cases import ContentionRole, load_cases

pytestmark = pytest.mark.unit
EVAL_CASES = load_cases()
# Frozen at origin/dev 41c4bcf5540d28c4d680032814f06ef1b171e5c2:
# case_id -> ((rule_filled, rule_delay), (golden_filled, golden_delay))
GOLDEN_BASELINES: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {
    "trap-primary": ((6, 25), (6, 5)),
    "trap-extra": ((6, 25), (6, 5)),
    "trap-headcount": ((6, 35), (6, 5)),
    "trap-chain": ((9, 30), (9, 0)),
    "leave-relay": ((6, 5), (6, 5)),
    "shared-person": ((6, 5), (6, 5)),
    "impossible-predecessor": ((3, 0), (3, 0)),
    "partial-week": ((6, 0), (6, 0)),
    "four-projects": ((12, 10), (12, 10)),
    "expertise-intersection": ((7, 5), (7, 5)),
    "full-allocation": ((4, 0), (4, 0)),
    "long-pipeline": ((9, 40), (9, 40)),
    "replay-multi-capability-01": ((1, 0), (1, 0)),
    "replay-unavailability-01": ((1, 5), (1, 5)),
}
W1 = date(2026, 11, 16)
W2, D2 = W1 + timedelta(weeks=1), W1 + timedelta(days=2)
E1, E2 = W1 + timedelta(days=6), W1 + timedelta(days=13)
WA, WN, PNode = st.WeeklyAvailability, st.WorkNode, st.PersonNode
CR, CQ = st.CapabilityRecord, st.CapabilityRequirement
CE, RE, GN, WG = st.CommitmentEdge, st.RelationEdge, st.GoalNode, st.WorldGraph
CAP, REQ = (CR("dev", "senior", "confirmed"),), (CQ("dev", "senior", True),)


def _wa(
    ws: date, other: int | None = 0, reg: int = 70, ext: int = 0, cap: int = 100
) -> st.WeeklyAvailability:
    src = "confirmed" if other is not None else "unconfirmed"
    return WA(ws, cap, reg, 100, other, source=src, external_committed_percent=ext)


def _wn(
    wid: str,
    ws: date = W1,
    we: date = E1,
    reqs: tuple[st.CapabilityRequirement, ...] = (),
    hc: int = 1,
    pct: int = 50,
) -> st.WorkNode:
    return WN(wid, "g1", wid, "d", ws, we, reqs, headcount=hc, allocation_percent=pct)


def _mkp(
    pid: str,
    *was: st.WeeklyAvailability,
    caps: tuple[st.CapabilityRecord, ...] = (),
    active: bool = True,
) -> st.PersonNode:
    return PNode(pid, caps, was, active=active)


def _wg(
    people: tuple[st.PersonNode, ...],
    works: tuple[st.WorkNode, ...],
    rels: tuple[st.RelationEdge, ...] = (),
    comms: tuple[st.CommitmentEdge, ...] = (),
) -> st.WorldGraph:
    return WG(people, (GN("g1", "G", W1, E2),), works, rels, comms)


def _solve(
    g: st.WorldGraph, *, elastic: bool = False, delay: int = 8, cur: date | None = None
) -> ca.SolveResult:
    return ca.CpSatGraphSolver().solve(
        g, allow_elastic=elastic, max_delay_weeks=delay, current_week=cur
    )


def _snapshot_caps(data: dict[str, Any]) -> tuple[int, bool]:
    rules = data.get("rules", {})
    default_cap = rules.get("default_allocation_cap_percent")
    return (
        int(default_cap) if default_cap is not None else 100,
        bool(rules.get("allow_elastic", False)),
    )


def _roles_to_world_graph(
    roles: list[ContentionRole],
) -> tuple[st.WorldGraph, date, bool]:
    rules = roles[0].snapshot["rules"]
    lvls, cur = tuple(rules["levels"]), date.fromisoformat(rules["current_week"])
    dcap, el = _snapshot_caps(roles[0].snapshot)
    caps: dict[str, dict[str, st.CapabilityRecord]] = defaultdict(dict)
    avs: dict[str, dict[date, st.WeeklyAvailability]] = defaultdict(dict)
    act: dict[str, bool] = {}
    goals: dict[str, st.GoalNode] = {}
    works, rels = list[st.WorkNode](), list[st.RelationEdge]()
    for role in roles:
        d, rk = role.snapshot["demand"], role.key
        mk, ex = d["capability_key"], d.get("extra_capabilities", [])
        ws, we = (
            date.fromisoformat(d["window_start"]),
            date.fromisoformat(d["window_end"]),
        )
        gid = f"goal:{rk.split('.')[0]}"
        pg = goals.get(gid)
        gs, ge = (
            (ws, we)
            if pg is None
            else (min(pg.target_start, ws), max(pg.target_end, we))
        )
        goals[gid] = GN(gid, gid, gs, ge)
        reqs = [CQ(mk, d["minimum_level"], True)] if d["minimum_level"] else []
        reqs += [
            CQ(x["key"], x["minimum_level"] or "", bool(x["required"])) for x in ex
        ]
        hc, pct = d.get("headcount") or 1, d.get("allocation_percent") or 100
        wn_args = (rk, gid, rk, mk, ws, we, tuple(reqs))
        works.append(WN(*wn_args, headcount=hc, allocation_percent=pct))
        rels += [
            RE(f"dep:{p}->{rk}", "work_dependency", p, rk, "finish_to_start")
            for p in role.predecessors
        ]
        for cand in role.snapshot["candidates"]:
            pid, ex_l = cand["employee_id"], cand.get("extra_levels", {})
            in_b = cand["in_basis"]
            act[pid] = cand["employment_status"] == "active"
            if in_b and cand["level"] is not None:
                caps[pid][mk] = CR(mk, cand["level"], "confirmed")
            for x in ex:
                if in_b and (elv := ex_l.get(x["key"])) is not None:
                    caps[pid][x["key"]] = CR(x["key"], elv, "confirmed")
            for w in cand["weeks"]:
                wd = date.fromisoformat(w["week_start"])
                fc, pp = w.get("forecast_other_percent"), w.get("platform_percent", 0)
                args = (wd, w["capacity_percent"], dcap, 100, w["other_percent"], fc)
                avs[pid][wd] = WA(*args, w["status"], pp)
    was = {p: tuple(avs[p][k] for k in sorted(avs[p])) for p in act}
    people = tuple(
        PNode(p, tuple(caps[p].values()), was[p], active=act[p]) for p in sorted(act)
    )
    g = WG(people, tuple(goals.values()), tuple(works), tuple(rels), (), lvls)
    return g, cur, el


def _assert_zero_hard_violations(
    result: ca.SolveResult, *, allow_elastic: bool, input_graph: st.WorldGraph
) -> int:
    g, filled = result.graph, set(result.filled_work_ids)
    assert filled.isdisjoint(result.unfilled_work_ids)
    assert len(filled) + len(result.unfilled_work_ids) == len(input_graph.works)
    assert {w.work_id for w in g.works} == {w.work_id for w in input_graph.works}
    assert filled | set(result.unfilled_work_ids) == {
        w.work_id for w in input_graph.works
    }
    load: dict[tuple[str, date], int] = defaultdict(int)
    by_work: dict[str, list[st.CommitmentEdge]] = defaultdict(list)
    for c in g.all_commitments():
        p = g.person(c.person_id)
        assert p is not None and p.active is True
        by_work[c.work_id].append(c)
        for ws in st.iter_weeks(c.start_date, c.end_date):
            load[(c.person_id, ws)] += c.allocation_percent
    independent_delay_weeks = 0
    for wid in filled:
        in_w, out_w = input_graph.work(wid), g.work(wid)
        assert in_w is not None and out_w is not None
        work_comms = by_work[wid]
        assert work_comms
        actual_start = min(c.start_date for c in work_comms)
        actual_end = max(c.end_date for c in work_comms)
        shift = actual_start - in_w.window_start
        assert shift.days >= 0 and shift.days % 7 == 0
        delay_weeks = shift.days // 7
        assert 0 <= delay_weeks <= 8
        expected_start, expected_end = (
            in_w.window_start + shift,
            in_w.window_end + shift,
        )
        assert actual_end == expected_end
        assert out_w.window_start == expected_start
        assert out_w.window_end == expected_end
        expected_pct = (
            in_w.allocation_percent
            if in_w.allocation_percent is not None
            else st.DEFAULT_WORK_ALLOCATION_PERCENT
        )
        for c in work_comms:
            p = g.person(c.person_id)
            assert p is not None
            assert c.allocation_percent == expected_pct
            assert expected_start <= c.start_date <= c.end_date <= expected_end
            for req in in_w.required_capabilities:
                if req.required:
                    assert g.person_satisfies_requirement(p, req)
        for ws in st.iter_weeks(expected_start, expected_end):
            seg_start = max(expected_start, ws)
            seg_end = min(expected_end, ws + timedelta(days=6))
            full_week = [
                c
                for c in work_comms
                if c.start_date <= seg_start and c.end_date >= seg_end
            ]
            overlapping = [
                c
                for c in work_comms
                if c.start_date <= seg_end and c.end_date >= seg_start
            ]
            covered_people = {c.person_id for c in full_week}
            assert (
                len(full_week)
                == len(overlapping)
                == len(covered_people)
                == in_w.headcount
            )
        independent_delay_weeks += delay_weeks
    assert independent_delay_weeks == result.total_delay_weeks
    for (pid, ws), assigned in load.items():
        wa = g.availability_for_week(pid, ws)
        assert wa is not None and (other := wa.effective_other()[0]) is not None
        cap = (
            wa.effective_elastic_cap() if allow_elastic else wa.effective_regular_cap()
        )
        assert other + wa.external_committed_percent + assigned <= cap
    for r in input_graph.relations:
        if r.relation_type == "work_dependency" and r.target_id in filled:
            assert r.source_id in filled
            s, d = g.work(r.source_id), g.work(r.target_id)
            assert s is not None and d is not None
            s_comms, d_comms = by_work[r.source_id], by_work[r.target_id]
            s_start = min(c.start_date for c in s_comms)
            s_end = max(c.end_date for c in s_comms)
            d_start = min(c.start_date for c in d_comms)
            if r.kind == "finish_to_start":
                assert d.window_start > s.window_end and d_start > s_end
            else:
                assert d.window_start >= s.window_start and d_start >= s_start
    return independent_delay_weeks * 5


def test_frozen_contention_baselines_cover_all_14_cases() -> None:
    assert len(EVAL_CASES) == 14
    assert set(EVAL_CASES) == set(GOLDEN_BASELINES)


@pytest.mark.parametrize("key", list(EVAL_CASES))
def test_contention_eval_parity_and_determinism(key: str) -> None:
    roles = EVAL_CASES[key]
    graph, cur, elastic = _roles_to_world_graph(roles)
    before = replace(graph)
    solver: ca.GraphSolverPort = ca.CpSatGraphSolver()
    r1 = solver.solve(graph, allow_elastic=elastic, current_week=cur)
    r2 = solver.solve(graph, allow_elastic=elastic, current_week=cur)
    assert graph == before and r1 == r2
    delay_score = _assert_zero_hard_violations(
        r1, allow_elastic=elastic, input_graph=before
    )
    filled = len(r1.filled_work_ids)
    (rule_filled, rule_delay), (golden_filled, golden_delay) = GOLDEN_BASELINES[key]
    assert (filled, -delay_score) >= (rule_filled, -rule_delay)
    assert (filled, -delay_score) >= (golden_filled, -golden_delay)
    if key.startswith("trap-"):
        assert (filled, -delay_score) > (rule_filled, -rule_delay + 4)


@pytest.mark.parametrize(
    ("start_shift", "end_shift", "edge_offsets"),
    [
        (7, 7, ((7, 20),)),
        (0, -7, ((0, 6),)),
        (0, 0, ((0, 0), (7, 13))),
    ],
    ids=["shift-7d", "shorten-7d", "mid-week-gap"],
)
def test_contention_eval_rejects_false_fill(
    monkeypatch: pytest.MonkeyPatch,
    start_shift: int,
    end_shift: int,
    edge_offsets: tuple[tuple[int, int], ...],
) -> None:
    key = "replay-multi-capability-01"
    graph, _, _ = _roles_to_world_graph(EVAL_CASES[key])
    work = graph.works[0]
    bad = replace(
        work,
        window_start=work.window_start + timedelta(days=start_shift),
        window_end=work.window_end + timedelta(days=end_shift),
    )
    edges = tuple(
        CE(
            f"bad-{i}",
            "001",
            work.work_id,
            50,
            work.window_start + timedelta(days=s),
            work.window_start + timedelta(days=e),
        )
        for i, (s, e) in enumerate(edge_offsets)
    )
    result = ca.SolveResult(
        replace(graph, works=(bad,), commitments=edges), ("1",), (), 0
    )
    monkeypatch.setattr(ca.CpSatGraphSolver, "solve", lambda *a, **kw: result)
    with pytest.raises(AssertionError):
        test_contention_eval_parity_and_determinism(key)


def test_leave_relay_and_adjacent_commitment_merge() -> None:
    g, cur, el = _roles_to_world_graph(EVAL_CASES["leave-relay"])
    res = _solve(g, elastic=el, cur=cur)
    edges = [c for c in res.graph.commitments if c.work_id == "1.1"]
    assert "1.1" in res.filled_work_ids and len(edges) == 2
    assert {c.person_id for c in edges} == {"01", "02"}
    p1 = _mkp("p1", _wa(W1, 10), _wa(W2, 10), caps=CAP)
    solo = _solve(_wg((p1,), (_wn("w1", W1, E2, REQ),)), cur=W1)
    assert solo.filled_work_ids == ("w1",)
    assert solo.graph.commitments == (
        CE("sol:w1:p1:2026-11-16:2026-11-29", "p1", "w1", 50, W1, E2),
    )


def test_timeout_and_non_optimal_raise_solver_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    g, cur, _ = _roles_to_world_graph([EVAL_CASES["trap-primary"][0]])
    readings, cls = iter((0.0, 0.0, 0.0, 0.0, 10.0)), cp_model.CpSolver
    monkeypatch.setattr(ca, "perf_counter", lambda: next(readings))
    monkeypatch.setattr(cls, "solve", lambda *_a: pytest.fail("Reached CpSolver.solve"))
    with pytest.raises(ca.SolverIncompleteError, match="time budget exhausted"):
        _solve(g, cur=cur)
    monkeypatch.undo()
    monkeypatch.setattr(cls, "solve", lambda *_a: cp_model.UNKNOWN)
    with pytest.raises(ca.SolverIncompleteError, match="did not prove optimality"):
        _solve(g, cur=cur)
    monkeypatch.undo()
    clock, orig, fn = [0.0], ca._merge_commitments, "_merge_commitments"
    monkeypatch.setattr(ca, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(ca, fn, lambda *a: (orig(*a), clock.__setitem__(0, 10.0))[0])
    with pytest.raises(ca.SolverIncompleteError, match="time budget exhausted"):
        _solve(_wg((_mkp("p", _wa(W1, 0, reg=100)),), (_wn("w", pct=30),)), delay=0)


def test_inactive_unconfirmed_missing_and_elastic_boundaries() -> None:
    people = (
        _mkp("inactive", _wa(W1, 0), caps=CAP, active=False),
        _mkp("unconfirmed", _wa(W1, None), caps=CAP),
        _mkp("missing", caps=CAP),
        _mkp("ext_blocked", _wa(W1, 0, ext=60), caps=CAP),
        _mkp("tight", _wa(W1, 30), caps=CAP),
    )
    g = _wg(people, (_wn("w_need", reqs=REQ),))
    reg = _solve(g, elastic=False, cur=W1)
    assert reg.filled_work_ids == () and reg.unfilled_work_ids == ("w_need",)
    _assert_zero_hard_violations(reg, allow_elastic=False, input_graph=g)
    ela = _solve(g, elastic=True, cur=W1)
    pids = [c.person_id for c in ela.graph.commitments]
    assert ela.filled_work_ids == ("w_need",) and pids == ["tight"]
    _assert_zero_hard_violations(ela, allow_elastic=True, input_graph=g)
    g_hc2 = _wg(people, (_wn("w_hc2", reqs=REQ, hc=2),))
    assert _solve(g_hc2, elastic=True, cur=W1).unfilled_work_ids == ("w_hc2",)


def test_dependency_cycles_and_start_to_start_constraints() -> None:
    people = (_mkp("p1", _wa(W1, 0, reg=100), _wa(W2, 0, reg=100), caps=CAP),)
    rels = (
        RE("r1", "work_dependency", "cyc_a", "cyc_b", "start_to_start"),
        RE("r2", "work_dependency", "cyc_b", "cyc_a", "start_to_start"),
        RE("r3", "work_dependency", "cyc_b", "down_c", "finish_to_start"),
    )
    wks = (
        _wn("cyc_a", pct=30),
        _wn("cyc_b", pct=30),
        _wn("down_c", W2, E2, pct=30),
        _wn("indep", pct=40),
    )
    g_cyc = _wg(people, wks, rels)
    res, want_u = (
        _solve(g_cyc, delay=2, cur=W1),
        {
            "cyc_a",
            "cyc_b",
            "down_c",
        },
    )
    assert res.filled_work_ids == ("indep",) and set(res.unfilled_work_ids) == want_u
    _assert_zero_hard_violations(res, allow_elastic=False, input_graph=g_cyc)
    g_ss = _wg(
        (_mkp("p1", _wa(W1, 100, reg=100), _wa(W2, 0, reg=100), caps=CAP),),
        (_wn("pred", pct=40), _wn("succ", pct=40)),
        (RE("ss", "work_dependency", "pred", "succ", "start_to_start"),),
    )
    res_ss = _solve(g_ss, delay=2, cur=W1)
    pw, sw = res_ss.graph.work("pred"), res_ss.graph.work("succ")
    got = set(res_ss.filled_work_ids)
    assert got == {"pred", "succ"} and res_ss.total_delay_weeks == 2
    assert pw is not None and pw.window_start == W2
    assert sw is not None and sw.window_start == W2
    _assert_zero_hard_violations(res_ss, allow_elastic=False, input_graph=g_ss)


type _B1Row = tuple[
    date, date, int, int, int, int, int, int, bool, tuple[str, ...], set[str]
]


@pytest.mark.parametrize(
    "row",
    [
        (E1, E1, 30, 30, 2, 100, 0, 0, True, ("w",), {"p", "q"}),
        (E2, E1, 50, 50, 1, 100, 100, 0, True, ("w",), {"p", "q"}),
        (E2, E1, 50, 50, 1, 100, 100, 100, True, (), {"p"}),
        (E1, D2, 30, 30, 1, 100, 0, 0, True, (), {"p"}),
        (E1, E1, 30, 50, 1, 100, 0, 0, True, (), {"p"}),
        (E1, E1, 50, 50, 1, 40, 0, 0, True, (), {"p"}),
        (E1, E1, 50, 50, 1, 100, 0, 0, False, (), {"p"}),
    ],
)
def test_existing_commitments_partial_and_rt_feedback(row: _B1Row) -> None:
    we, ce, ca_, wa_, hc, pcap, pw2, qw2, pact, want_f, want_p = row
    p = _mkp("p", _wa(W1, 0, reg=100, cap=pcap), _wa(W2, pw2, reg=100), active=pact)
    q = _mkp("q", _wa(W1, 0, reg=100), _wa(W2, qw2, reg=100))
    c = CE("c", "p", "w", ca_, W1, ce)
    r = _solve(_wg((p, q), (_wn("w", W1, we, hc=hc, pct=wa_),), comms=(c,)), delay=0)
    got_p = {e.person_id for e in r.graph.all_commitments()}
    assert r.filled_work_ids == want_f and got_p == want_p


type _B2Row = tuple[
    Literal["finish_to_start", "start_to_start"], int, date, date, tuple[str, ...]
]


@pytest.mark.parametrize(
    "row",
    [
        ("finish_to_start", 100, W1, W2, ()),
        ("finish_to_start", 0, W1, W1, ()),
        ("start_to_start", 100, W1, W2, ()),
        ("start_to_start", 0, W2, W1, ()),
        ("finish_to_start", 0, W1, W2, ("pred", "succ")),
    ],
)
def test_fixed_successor_respects_dependency_and_ordering(row: _B2Row) -> None:
    kind, p_oth, p_ws, s_ws, want_f = row
    p = _mkp("p", _wa(W1, p_oth, reg=100), _wa(W2, 0, reg=100))
    pct_p = 50 if p_oth == 0 else 100
    aw = _wn("pred", p_ws, p_ws + timedelta(days=6), pct=pct_p)
    bw = _wn("succ", s_ws, s_ws + timedelta(days=6), pct=50)
    rel = RE("r", "work_dependency", "pred", "succ", kind)
    c = CE("c", "p", "succ", 50, s_ws, s_ws + timedelta(days=6))
    r = _solve(_wg((p,), (aw, bw), (rel,), (c,)), delay=0)
    assert r.filled_work_ids == want_f


def test_elastic_baseline_tiebreak_prefers_continuity() -> None:
    b, c, w = (
        _mkp("b", _wa(W1, 70)),
        _mkp("c", _wa(W2, 70)),
        (_wn("w", W1, E2, pct=10),),
    )

    def who(res: ca.SolveResult) -> list[tuple[str, date, date]]:
        return [(e.person_id, e.start_date, e.end_date) for e in res.graph.commitments]

    r = _solve(
        _wg((_mkp("a", _wa(W1, 80), _wa(W2, 80)), b, c), w), elastic=True, delay=0
    )
    assert r.filled_work_ids == ("w",) and who(r) == [("a", W1, E2)]
    g2 = _wg((_mkp("a", _wa(W1, 95), _wa(W2, 95)), b, c), w)
    assert who(_solve(g2, elastic=True, delay=0)) == [("b", W1, E1), ("c", W2, E2)]


@pytest.mark.parametrize("n", [4, 1])
def test_multi_adjacent_existing_edges_and_gap_backfill(n: int) -> None:
    wks = tuple(W1 + timedelta(weeks=i) for i in range(4))
    we = wks[-1] + timedelta(days=6)
    p = _mkp("p", *(_wa(x, 0, reg=100) for x in wks))
    cs = tuple(
        CE(str(i), "p", "w", 30, x, x + timedelta(days=6)) for i, x in enumerate(wks)
    )
    r = _solve(
        WG(
            (p,),
            (GN("g", "G", W1, we),),
            (_wn("w", W1, we, pct=30),),
            commitments=cs[:n],
        ),
        delay=0,
    )
    all_c = r.graph.all_commitments()
    assert r.filled_work_ids == ("w",) and set(cs[:n]) <= set(all_c)
    assert all(
        sum(c.allocation_percent for c in all_c if c.start_date <= x <= c.end_date)
        == 30
        for x in wks
    )


def test_staggered_multi_segment_max_stays_and_hc2_backfill() -> None:
    wks = tuple(W1 + timedelta(weeks=i) for i in range(4))
    we = wks[-1] + timedelta(days=6)
    # K=4 staggered segments for p (W1, W3 fixed) + W2/W4 elastic-only for p vs regular for r
    p = _mkp(
        "p",
        _wa(wks[0], 0, reg=100),
        _wa(wks[1], 80, reg=70),
        _wa(wks[2], 0, reg=100),
        _wa(wks[3], 80, reg=70),
    )
    q = _mkp("q", *(_wa(x, 0, reg=100) for x in wks))
    r = _mkp("r", _wa(wks[1], 0, reg=70), _wa(wks[3], 0, reg=70))
    comms = (
        CE("p0", "p", "w", 30, wks[0], wks[0] + timedelta(days=6)),
        CE("p2", "p", "w", 30, wks[2], wks[2] + timedelta(days=6)),
        CE("q0", "q", "w", 30, wks[0], wks[1] + timedelta(days=6)),
    )
    res = _solve(
        WG(
            (p, q, r),
            (GN("g", "G", W1, we),),
            (_wn("w", W1, we, hc=2, pct=30),),
            commitments=comms,
        ),
        elastic=True,
        delay=0,
    )
    assert res.filled_work_ids == ("w",) and set(comms) <= set(
        res.graph.all_commitments()
    )
    # elastic_w must outweigh multi-segment stay gains: r (regular headroom) takes W2, not p
    new_w1 = [
        c.person_id
        for c in res.graph.commitments
        if c.work_id == "w" and c.start_date == wks[1]
    ]
    assert "r" in new_w1 and "p" not in new_w1


def test_gate2_cb3_cb6_default_alloc_preload_clamp_and_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # CB3: allocation_percent=None uses DEFAULT_WORK_ALLOCATION_PERCENT (70)
    p_ok = _mkp("p", _wa(W1, 0, reg=70), caps=CAP)
    w_none = WN("w_none", "g1", "w_none", "d", W1, E1, REQ, allocation_percent=None)
    res_none = _solve(_wg((p_ok,), (w_none,)), delay=0, cur=W1)
    assert res_none.filled_work_ids == ("w_none",)
    assert (
        res_none.graph.commitments[0].allocation_percent
        == st.DEFAULT_WORK_ALLOCATION_PERCENT
    )

    # CB6a: negative allocation_percent on unfilled work must not poison pre_load
    p_a = _mkp("p_a", _wa(W1, 30, reg=70))
    p_b = _mkp("p_b", _wa(W1, 10, reg=70))
    g_neg = _wg(
        (p_a, p_b),
        (_wn("w_bad", pct=50), _wn("w_good", pct=50)),
        comms=(CE("c_neg", "p_a", "w_bad", -50, W1, E1),),
    )
    res_neg = _solve(g_neg, delay=0, cur=W1)
    assert res_neg.filled_work_ids == ("w_good",)
    assert [c.person_id for c in res_neg.filled_subgraph().all_commitments()] == ["p_b"]

    # CB6b: negative max_delay_weeks rejected
    with pytest.raises(ValueError, match="max_delay_weeks"):
        _solve(_wg((p_b,), (_wn("w_good", pct=50),)), delay=-1, cur=W1)

    # CB6c: deadline exhaustion during post-solve validate raises SolverIncompleteError
    state = {"expired": False}
    real_validate = ca.validate
    monkeypatch.setattr(ca, "perf_counter", lambda: 2.0 if state["expired"] else 0.0)

    def _late_validate(*args: object, **kwargs: object) -> object:
        rep = real_validate(*args, **kwargs)  # type: ignore[arg-type]
        state["expired"] = True
        return rep

    monkeypatch.setattr(ca, "validate", _late_validate)
    with pytest.raises(ca.SolverIncompleteError, match="time budget exhausted"):
        ca.CpSatGraphSolver().solve(
            _wg((p_b,), (_wn("w_good", pct=50),)),
            max_delay_weeks=0,
            current_week=W1,
            timeout_seconds=1.0,
        )
