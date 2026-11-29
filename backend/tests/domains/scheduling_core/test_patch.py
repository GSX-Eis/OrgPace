"""Unit & property tests for scheduling_core immutable types and GraphPatch engine."""

import random
from dataclasses import FrozenInstanceError
from datetime import date

import pytest

import app.domains.scheduling_core as sc

pytestmark = pytest.mark.unit


def _d(day: int) -> date:
    return date(2026, 11, day)


W1, W2, D5, D13 = _d(2), _d(9), _d(6), _d(13)
WA, WN, CE, RE = sc.WeeklyAvailability, sc.WorkNode, sc.CommitmentEdge, sc.RelationEdge
GP, RT, ap, PNode, GN = (
    sc.GraphPatch,
    sc.InjectRTFeedback,
    sc.apply_patch,
    sc.PersonNode,
    sc.GoalNode,
)


def _wn(wid: str, ws: date = W1, we: date = D5) -> sc.WorkNode:
    return WN(wid, "g1", wid, "D", ws, we)


def _ce(cid: str, pid: str = "p1", wid: str = "w1", pct: int = 20) -> sc.CommitmentEdge:
    return CE(cid, pid, wid, pct, W1, D5)


def _g() -> sc.WorldGraph:
    ce, cap = _ce("c_ext"), (sc.CapabilityRecord("backend", "senior", "confirmed", 3),)
    a = (
        WA(W1, 100, 70, 100, 30, None, "confirmed"),
        WA(W2, 100, 70, 100, None, 40, "agent_auto"),
    )
    p1 = PNode("p1", cap, a, (ce,), frozenset({"p2"}), True, (("dept", "eng"),))
    p2 = PNode("p2", (), (WA(W1, 100, 70, 100, 10, None, "confirmed"),))
    w1 = WN(
        "w1", "g1", "API", "EP", W1, D5, (sc.CapabilityRequirement("backend", "mid"),)
    )
    r1 = RE("r1", "work_dependency", "w1", "w2", "finish_to_start")
    r2 = RE("r2", "person_collaboration", "p1", "p2", "mentor_review", "w1")
    comms = (ce, CE("c_p2", "p2", "w2", 50, W2, D13))
    return sc.WorldGraph(
        (p1, p2),
        (GN("g1", "Demo", W1, D13, 1),),
        (w1, _wn("w2", W2, D13)),
        (r1, r2),
        comms,
    )


def test_types_immutability_and_queries() -> None:
    assert (
        sc.week_start(_d(8)) == W1
        and sc.iter_weeks(W2, W1) == ()
        and sc.iter_weeks(_d(4), _d(11)) == (W1, W2)
    )
    g = _g()
    assert [c.commitment_id for c in g.all_commitments()] == ["c_ext", "c_p2"]
    assert g.capability_rank("senior") == 2 and g.capability_rank("x") == -1
    assert g.availability_for_week("p1", _d(5)) == g.people[0].weekly_availability[0]
    with pytest.raises(FrozenInstanceError):
        g.people[0].active = False  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        g.works[0].title = "x"  # type: ignore[misc]
    with pytest.raises(ValueError, match="Unsupported relation_type"):
        RE("b1", "resource_conflict", "w1", "w2", "finish_to_start")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid person_collaboration"):
        RE("b2", "person_collaboration", "p1", "p2", "mentor_review")


@pytest.mark.parametrize(
    ("args", "exp_other", "exp_caps"),
    [
        ((W1, 100, 70, 100, None, None, "unconfirmed"), (None, False), (70, 100)),  # P2
        ((W1, 80, 70, 100, 40, 80, "confirmed"), (40, False), (70, 80)),  # P3
        ((W1, 60, 70, 100, 30, 55, "manager_override"), (55, True), (60, 60)),
        ((W1, 100, 70, 100, None, 45, "agent_auto"), (45, True), (70, 100)),
    ],
)
def test_weekly_availability_semantics(
    args: tuple[object, ...],
    exp_other: tuple[int | None, bool],
    exp_caps: tuple[int, int],
) -> None:
    wa = WA(*args)  # type: ignore[arg-type]
    assert (
        wa.effective_other() == exp_other
        and (wa.effective_regular_cap(), wa.effective_elastic_cap()) == exp_caps
    )


def test_patch_rollback_and_all_ops() -> None:
    g, snap = _g(), _g()
    with pytest.raises(sc.PatchError, match="Unknown work_id"):  # P1
        ap(g, GP((sc.AddWork(_wn("w3", W2, D13)), sc.RemoveWork("missing"))))
    assert g == snap

    g_rem = ap(g, GP((sc.RemoveWork("w1"),)))  # P5
    assert (
        g_rem.work("w1") is None
        and g_rem.relations == ()
        and [c.commitment_id for c in g_rem.all_commitments()] == ["c_p2"]
    )

    nw, rs = (
        (_wn("w1a", W1, _d(4)), _wn("w1b", _d(5), D5)),
        RE("rs", "work_dependency", "w1a", "w1b", "finish_to_start"),
    )
    sp = sc.SplitWork("w1", nw, (rs,), (_ce("cn", "p1", "w1a", 15),))
    g_sp = ap(g, GP((sp, sc.ShiftWorkWindow("w1b", 2))))
    assert g_sp.work("w1") is None and g_sp.work("w1b").window_start == _d(7)  # type: ignore[union-attr]
    g_mg = ap(g_sp, GP((sc.MergeWorks(("w1a", "w1b"), _wn("w1m", W1, _d(8))),)))
    assert g_mg.work("w1m") is not None and g_mg.relation("rs") is None

    r3 = RE("r3", "person_collaboration", "p1", "p2", "co_create", "w2")
    ops: tuple[sc.PatchOp, ...] = (
        RT("leave", "p1", None, _d(4), 150),
        RT("load_change", "p1", None, W2, None, 55),  # P4
        RT("work_delay", None, "w2", None, None, None, 3),
        RT("person_offboard", "p2"),
        sc.UpsertCommitment(CE("c_p2", "p2", "w2", 35, W2, D13)),
        sc.AddRelation(r3),
        sc.RemoveRelation("r3"),
        sc.RemoveCommitment("c_p2"),
    )
    g_rt = ap(g, GP(ops))
    assert g_rt.availability_for_week("p1", W1).capacity_percent == 0  # type: ignore[union-attr]
    assert g_rt.availability_for_week("p1", W2).effective_other() == (55, False)  # type: ignore[union-attr]
    assert g_rt.work("w2").window_start == _d(12)  # type: ignore[union-attr]
    assert not g_rt.person("p2").active and g.person("p2").active  # type: ignore[union-attr]


def test_patch_immutability_property_20_cases() -> None:
    base, snap, rng, uc = _g(), _g(), random.Random(42), sc.UpsertCommitment
    for i in range(20):
        wid = f"wx_{i}"
        ops: list[sc.PatchOp] = [
            sc.AddWork(_wn(wid)),
            uc(_ce(f"cx_{i}", "p1", wid, rng.randint(5, 30))),
        ]
        if i % 2 == 0:
            ops.append(sc.ShiftWorkWindow(wid, rng.randint(1, 7)))
        if i % 5 == 0:
            with pytest.raises(sc.PatchError):
                ap(base, GP((*ops, sc.RemoveWork("nope"))))
        else:
            cids = [c.commitment_id for c in ap(base, GP(tuple(ops))).all_commitments()]
            assert len(cids) == len(set(cids))
        assert base == snap
