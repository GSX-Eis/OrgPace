"""Unit & property tests for scheduling_core immutable types and GraphPatch engine."""

import random
from dataclasses import FrozenInstanceError, replace
from datetime import date, timedelta

import pytest

import app.domains.scheduling_core as sc

pytestmark = pytest.mark.unit


def _d(day: int) -> date:
    return date(2026, 11, day)


W1, W2, D5, D13 = _d(2), _d(9), _d(6), _d(13)
WA, WN, CE, RE = sc.WeeklyAvailability, sc.WorkNode, sc.CommitmentEdge, sc.RelationEdge
GP, RT, ap = sc.GraphPatch, sc.InjectRTFeedback, sc.apply_patch
PNode, GN = sc.PersonNode, sc.GoalNode
WD, PC, FS = "work_dependency", "person_collaboration", "finish_to_start"


def _wn(wid: str, ws: date = W1, we: date = D5) -> sc.WorkNode:
    return WN(wid, "g1", wid, "D", ws, we)


def _ce(cid: str, pid: str = "p1", wid: str = "w1", pct: int = 20) -> sc.CommitmentEdge:
    return CE(cid, pid, wid, pct, W1, D5)


def _ap1(g: sc.WorldGraph, op: sc.PatchOp) -> sc.WorldGraph:
    return ap(g, GP((op,)))


def _g() -> sc.WorldGraph:
    ce, cap = _ce("c_ext"), (sc.CapabilityRecord("backend", "senior", "confirmed", 3),)
    wa1 = WA(W1, 100, 70, 100, 30, None, "confirmed")
    wa2 = WA(W2, 100, 70, 100, None, 40, "agent_auto")
    p1 = PNode(
        "p1", cap, (wa1, wa2), (ce,), frozenset({"p2"}), True, (("dept", "eng"),)
    )
    p2 = PNode("p2", (), (WA(W1, 100, 70, 100, 10, None, "confirmed"),))
    w1 = WN(
        "w1", "g1", "API", "EP", W1, D5, (sc.CapabilityRequirement("backend", "mid"),)
    )
    r1, r2 = (
        RE("r1", WD, "w1", "w2", FS),
        RE("r2", PC, "p1", "p2", "mentor_review", "w1"),
    )
    return sc.WorldGraph(
        (p1, p2),
        (GN("g1", "Demo", W1, D13, 1),),
        (w1, _wn("w2", W2, D13)),
        (r1, r2),
        (ce, CE("c_p2", "p2", "w2", 50, W2, D13)),
    )


def test_types_immutability_and_queries() -> None:
    assert sc.week_start(_d(8)) == W1 and sc.iter_weeks(W2, W1) == ()
    assert sc.iter_weeks(_d(4), _d(11)) == (W1, W2)
    assert sc.iter_weeks(date.max, date.max) == (sc.week_start(date.max),)  # B5
    g = _g()
    assert [c.commitment_id for c in g.all_commitments()] == ["c_ext", "c_p2"]
    assert g.capability_rank("senior") == 2 and g.capability_rank("x") == -1
    assert g.availability_for_week("p1", _d(5)) == g.people[0].weekly_availability[0]
    with pytest.raises(FrozenInstanceError):
        g.people[0].active = False  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        g.works[0].title = "x"  # type: ignore[misc]
    bad = [(WD, FS, "w1"), ("resource_conflict", FS, None), (PC, "mentor_review", None)]
    for rt, k, wid in bad:
        with pytest.raises(ValueError, match="Invalid|Unsupported"):
            RE("bad", rt, "p1", "p2", k, wid)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "row",
    [
        (None, None, "unconfirmed", (None, False), (70, 100)),  # P2
        (0, None, "unconfirmed", (None, False), (70, 100)),  # B3a
        (0, 80, "unconfirmed", (80, True), (70, 100)),  # B3b
        (40, 80, "confirmed", (40, False), (70, 80)),  # P3
        (None, 80, "confirmed", (80, True), (70, 100)),
        (30, 55, "manager_override", (55, True), (60, 60)),
        (30, None, "manager_override", (None, False), (60, 60)),
        (None, 45, "agent_auto", (45, True), (70, 100)),
    ],
)
def test_weekly_availability_semantics(
    row: tuple[int | None, int | None, str, tuple[int | None, bool], tuple[int, int]],
) -> None:
    other, fc, src, exp_other, exp_caps = row
    wa = WA(W1, exp_caps[1], 70, 100, other, fc, src)  # type: ignore[arg-type]
    assert wa.effective_other() == exp_other
    assert (wa.effective_regular_cap(), wa.effective_elastic_cap()) == exp_caps


@pytest.mark.parametrize(
    "mode", ["dual", "person_only", "graph_only", "reassign", "shift_on", "shift_off"]
)
def test_dual_source_commitments_unified(mode: str) -> None:  # B1
    c, g0 = _ce("c", "p"), (GN("g1", "G", W1, D13),)
    ps = (PNode("p", active_commitments=(c,)), PNode("q"))
    g = sc.WorldGraph(ps, g0, (_wn("w1"),), commitments=(c,))
    only = replace(g, commitments=())
    if mode in ("dual", "person_only", "graph_only"):
        g_only = sc.WorldGraph((PNode("p"), PNode("q")), g0, g.works, commitments=(c,))
        src = {"dual": g, "person_only": only, "graph_only": g_only}[mode]
        assert _ap1(src, sc.RemoveCommitment("c")).all_commitments() == ()
    elif mode == "reassign":
        mv = _ap1(g, sc.UpsertCommitment(replace(c, person_id="q")))
        assert (
            not mv.all_commitments("p")
            and mv.all_commitments("q") == mv.all_commitments()
        )
    else:
        exp = W1 + timedelta(days=7) if mode == "shift_on" else W1
        shifted = _ap1(only, sc.ShiftWorkWindow("w1", 7, mode == "shift_on"))
        assert shifted.commitment("c").start_date == exp  # type: ignore[union-attr]


def test_patch_rollback_overflow_and_all_ops() -> None:
    g, snap = _g(), _g()
    bad_ops = (
        sc.RemoveWork("missing"),
        sc.ShiftWorkWindow("w1", 1000000000),
        RT("work_delay", None, "w2", None, None, None, 3650000),
    )
    for bad_op in bad_ops:  # P1 + B5
        with pytest.raises(sc.PatchError):
            ap(g, GP((sc.AddWork(_wn("w3", W2, D13)), bad_op)))
        assert g == snap
    with pytest.raises(sc.PatchError, match="Invalid rel"):  # B2
        _ap1(g, sc.AddRelation(RE("bad", WD, "p1", "p2", FS)))

    g_rem = _ap1(g, sc.RemoveWork("w1"))  # P5 + B2
    assert g_rem.work("w1") is None and g_rem.relations == ()
    assert [c.commitment_id for c in g_rem.all_commitments()] == ["c_p2"]
    nw = (_wn("w1a", W1, _d(4)), _wn("w1b", _d(5), D5))
    rs = RE("rs", WD, "w1a", "w1b", FS)
    sp_op = sc.SplitWork("w1", nw, (rs,), (_ce("cn", "p1", "w1a", 15),))
    g_sp = ap(g, GP((sp_op, sc.ShiftWorkWindow("w1b", 2))))
    assert g_sp.work("w1") is None and g_sp.work("w1b").window_start == _d(7)  # type: ignore[union-attr]
    m_g = _ap1(g_sp, sc.MergeWorks(("w1a", "w1b"), _wn("w1m", W1, _d(8))))
    assert m_g.work("w1m") is not None
    assert m_g.work("w1a") is None and m_g.work("w1b") is None
    assert m_g.relation("rs") is None

    r3 = RE("r3", PC, "p1", "p2", "co_create", "w2")
    c_u = sc.UpsertCommitment(CE("c_p2", "p2", "w2", 35, W2, D13))
    ops = (
        RT("leave", "p1", None, _d(4), 150),
        RT("load_change", "p1", None, W2, None, 55),
        RT("work_delay", None, "w2", None, None, None, 3),
        RT("person_offboard", "p2"),
        c_u,
        sc.AddRelation(r3),
        sc.RemoveRelation("r3"),
        sc.RemoveCommitment("c_p2"),
    )
    g_rt = ap(g, GP(ops))  # P4
    assert g_rt.availability_for_week("p1", W1).capacity_percent == 0  # type: ignore[union-attr]
    assert g_rt.availability_for_week("p1", W2).effective_other() == (55, False)  # type: ignore[union-attr]
    assert g_rt.work("w2").window_start == _d(12)  # type: ignore[union-attr]
    assert not g_rt.person("p2").active and g.person("p2").active  # type: ignore[union-attr]


def test_patch_immutability_property_20_cases() -> None:
    base, snap, rng, uc = _g(), _g(), random.Random(42), sc.UpsertCommitment
    for i in range(20):
        wid, c = f"wx_{i}", _ce(f"cx_{i}", "p1", f"wx_{i}", rng.randint(5, 30))
        ops: list[sc.PatchOp] = [sc.AddWork(_wn(wid)), uc(c)]
        if i % 2 == 0:
            ops.append(sc.ShiftWorkWindow(wid, rng.randint(1, 7)))
        if i % 5 == 0:
            with pytest.raises(sc.PatchError):
                ap(base, GP((*ops, sc.RemoveWork("nope"))))
        else:
            cids = [c.commitment_id for c in ap(base, GP(tuple(ops))).all_commitments()]
            assert len(cids) == len(set(cids))
        assert base == snap


@pytest.mark.parametrize(
    "case", ["del_auth", "del_shadow", "split", "merge", "shift_shadow", "xperson"]
)
def test_canonical_conflict_commitments_b1(case: str) -> None:
    c_auth = _ce("c", "p", "w1")
    c_shad = replace(c_auth, work_id="w2")
    works = (_wn("w1"), _wn("w2"), _wn("w3"))
    g0 = (GN("g1", "G", W1, D13),)
    g = sc.WorldGraph(
        (PNode("p", active_commitments=(c_shad,)), PNode("q")),
        g0,
        works,
        commitments=(c_auth,),
    )
    if case == "del_auth":
        assert _ap1(g, sc.RemoveWork("w1")).all_commitments() == ()
    elif case == "del_shadow":
        out = _ap1(g, sc.RemoveWork("w2"))
        p = out.person("p")
        assert out.all_commitments() == (c_auth,) and p and p.active_commitments == ()
    elif case == "split":
        out = _ap1(g, sc.SplitWork("w1", (_wn("w1a"),)))
        assert out.all_commitments() == ()
    elif case == "merge":
        out = _ap1(g, sc.MergeWorks(("w1", "w3"), _wn("wm")))
        assert out.all_commitments() == ()
    elif case == "shift_shadow":
        c_max = replace(c_auth, start_date=date.max, end_date=date.max)
        s_max = replace(c_shad, start_date=date.max, end_date=date.max)
        gm = replace(
            g, people=(PNode("p", active_commitments=(s_max,)),), commitments=(c_max,)
        )
        out = _ap1(gm, sc.ShiftWorkWindow("w2", 5))
        assert out.commitment("c") == c_max
    else:
        gx = sc.WorldGraph(
            (
                PNode("p", active_commitments=(c_auth,)),
                PNode("q", active_commitments=(c_shad,)),
            ),
            g0,
            works,
        )
        assert _ap1(gx, sc.RemoveWork("w1")).all_commitments() == ()
        kept = _ap1(gx, sc.RemoveWork("w2"))
        q = kept.person("q")
        assert kept.all_commitments() == (c_auth,) and q and q.active_commitments == ()
