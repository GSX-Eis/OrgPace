"""Spec-First Postgres tests (A1-A4) for GraphPatch DB persistence."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from operator import attrgetter
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capacity import models as cap
from app.domains.collab import graph_store
from app.domains.collab import models as cm
from app.domains.collab import patch_apply as pa
from app.domains.collab.patch_codec import PatchInvalid, encode_patch
from app.domains.org import models as om
from app.domains.scheduling_core import patch as sp
from app.domains.scheduling_core import types as st
from app.models import User

W1, W2, W3, W4 = (date(2026, 12, d) for d in (7, 14, 21, 28))
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4


@pytest.fixture
def tx_db(db: Session) -> Generator[Session]:
    with db.begin_nested() as sp_tx:
        yield db
        sp_tx.rollback()


class _Env:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.org, self.other_org = self.mk_org("P"), self.mk_org("O")
        self.da = self.mk(om.Department, {"name": "DA"})
        self.db_ = self.mk(om.Department, {"name": "DB"})
        mg = frozenset({self.da.id})
        self.mgr_u, self.mgr_e, self.mgr_p = self._p("M", self.da.id, mg)
        self.sub_u, self.sub_e, _ = self._p("S", self.da.id)
        self.peer_u, self.peer_e, _ = self._p("P", self.db_.id)
        self.other_u, self.other_emp_id, _ = self._p("O", None, oid=self.other_org.id)

    def mk_org(self, nm: str) -> om.Organization:
        r = om.Organization(name=nm, slug=f"pa-{u().hex[:8]}")
        self.db.add(r)
        self.db.flush()
        return r

    def mk(self, cls: type[Any], d: dict[str, Any], oid: UUID | None = None) -> Any:
        r = cls(org_id=oid or self.org.id, **d)
        self.db.add(r)
        self.db.flush()
        return r

    def _p(self, nm: str, dp: UUID | None, mg: Any = None, oid: Any = None) -> Any:
        uid, mail, org = u(), f"{u().hex[:8]}@t.local", oid or self.org.id
        self.db.add(User(id=uid, username=mail, email=mail, hashed_password="x"))
        self.db.flush()
        emp = self.mk(om.Employee, {"department_id": dp, "display_name": nm}, org)
        self.mk(om.OrgMembership, {"user_id": uid, "employee_id": emp.id}, org)
        pr = Principal(ActorKind.USER, org, uid, emp.id, False, mg or frozenset())
        return uid, emp.id, pr

    def goal(
        self, title: str = "G", oid: Any = None, owner: Any = None
    ) -> cm.CollabGoal:
        st_ = cm.GoalStatus.ACTIVE
        d = {"title": title, "target_start": W1, "target_end": W4, "status": st_}
        return self.mk(cm.CollabGoal, d | {"owner_user_id": owner or self.mgr_u}, oid)

    def pr(self, gid: UUID) -> cm.CollabPatch:
        d = {"goal_id": gid, "kind": cm.PatchKind.PROPOSE, "ops": []}
        d |= {"status": cm.PatchStatus.PENDING, "proposed_by_user_id": self.mgr_u}
        return self.mk(cm.CollabPatch, d)

    def work(
        self, gid: UUID, t: str, p: Any = None, e: date = W2, oid: Any = None
    ) -> cm.CollabWork:
        d = {"goal_id": gid, "parent_work_id": p, "title": t, "window_start": W1}
        return self.mk(cm.CollabWork, d | {"window_end": e}, oid)

    def cmt(
        self, gid: UUID, wid: UUID, eid: UUID, pct: int = 20, **kw: Any
    ) -> cm.CollabCommitment:
        st_ = kw.pop("st_", cm.CommitmentStatus.ACTIVE)
        d: dict[str, Any] = {"goal_id": gid, "work_id": wid, "employee_id": eid}
        d |= {"allocation_percent": pct, "start_date": W1, "end_date": W1}
        d |= {"status": st_, "closed_at": kw.pop("ca", None)}
        return self.mk(cm.CollabCommitment, d, kw.pop("oid", None))

    def rel(self, gid: UUID, d: dict[str, Any]) -> cm.CollabRelation:
        return self.mk(cm.CollabRelation, d | {"goal_id": gid})

    def fc(self, eid: UUID, pct: int) -> None:
        d = {"employee_id": eid, "week_start": W1, "forecast_other_percent": pct}
        fs = cap.ForecastSource.AGENT_AUTO
        self.mk(cap.CapacityWeekForecast, d | {"source": fs, "basis_summary": "a"})

    def weeks(self) -> dict[tuple[UUID, date], int]:
        rows = self.db.exec(
            select(cap.CapacityWeek).where(cap.CapacityWeek.org_id == self.org.id)
        ).all()
        return {(w.employee_id, w.week_start): w.other_percent for w in rows}

    def audits(self) -> list[AuditEvent]:
        act = "capacity.workload_confirmed_from_forecast"
        q = select(AuditEvent).where(
            AuditEvent.org_id == self.org.id, AuditEvent.action == act
        )
        return list(self.db.exec(q).all())

    def apply(self, g: cm.CollabGoal, pr: cm.CollabPatch, ops: Any) -> None:
        pa.apply_patch_to_db(self.db, self.org.id, g, pr, sp.GraphPatch(ops=ops), NOW)

    def confirm(self, g: Any, pr: Any, b: Any, a: Any, p: Any, eids: Any) -> None:
        lk = {i: r for i in eids if (r := self.db.get(om.Employee, i)) is not None}
        pa.confirm_manager_forecasts(
            self.db, self.org.id, g, pr, b, a, p, (self.mgr_p,), lk, "web"
        )

    def load(self, gid: UUID) -> st.WorldGraph:
        f, o = graph_store.load_world_graph, self.org.id
        return f(self.db, o, goal_ids=(gid,), window_start=W1, window_end=W4, now=NOW)


def _wn(wid: UUID | str, gid: UUID, t: str, p: UUID | str | None = None) -> st.WorkNode:
    rq = (st.CapabilityRequirement("backend", "routine", True),)
    return st.WorkNode(
        str(wid), str(gid), t, "d", W1, W2, rq, parent_work_id=str(p) if p else None
    )


def _ce(
    cid: UUID | str,
    eid: UUID,
    wid: UUID | str,
    pct: int = 30,
    s: date = W1,
    e: date = W1,
) -> st.CommitmentEdge:
    return st.CommitmentEdge(str(cid), str(eid), str(wid), pct, s, e)


def _dep(s: UUID, t: UUID, k: str = "start_to_start") -> st.RelationEdge:
    return st.RelationEdge(str(u()), "work_dependency", str(s), str(t), k)  # type: ignore[arg-type]


def _col(s: UUID, t: UUID, w: UUID) -> st.RelationEdge:
    return st.RelationEdge(
        str(u()), "person_collaboration", str(s), str(t), "mentor_review", str(w)
    )


def test_collect_touched_employee_ids(tx_db: Session) -> None:
    E, GP = _Env(tx_db), sp.GraphPatch
    g1 = E.goal("G1")
    w_rm, w_sh, w_mg = E.work(g1.id, "Rm"), E.work(g1.id, "Sh"), E.work(g1.id, "Mg")
    e1 = E.mk(om.Employee, {"display_name": "E1"}).id
    e2 = E.mk(om.Employee, {"display_name": "E2"}).id
    c_rm = E.cmt(g1.id, w_rm.id, E.sub_e)
    E.cmt(g1.id, w_sh.id, e1)
    rd = {"work_id": w_mg.id, "source_employee_id": E.peer_e, "target_employee_id": e2}
    rd |= {"relation_kind": cm.RelationKind.PERSON_COLLABORATION}
    rd |= {"collaboration_kind": cm.CollaborationKind.CO_CREATE}
    rel = E.rel(g1.id, rd)
    og = E.goal("OG", E.other_org.id, E.other_u)
    ow = E.work(og.id, "OW", oid=E.other_org.id)
    E.cmt(og.id, ow.id, E.other_emp_id, 10, oid=E.other_org.id)
    rt = sp.InjectRTFeedback("leave", person_id=str(E.sub_e), week_start=W1)
    ops = (
        sp.RemoveWork(str(w_rm.id)),
        sp.ShiftWorkWindow(str(w_sh.id), 7),
        sp.RemoveRelation(str(rel.id)),
        sp.RemoveCommitment(str(c_rm.id)),
        sp.UpsertCommitment(_ce(u(), E.mgr_e, u())),
        rt,
    )
    got = pa.collect_touched_employee_ids(tx_db, E.org.id, GP(ops=ops))
    assert got == {E.mgr_e, E.sub_e, E.peer_e, e1, e2}
    with pytest.raises(PatchInvalid) as exc:
        bad = GP(ops=(sp.RemoveCommitment(f"{u()}::hold::{u()}"),))
        pa.collect_touched_employee_ids(tx_db, E.org.id, bad)
    assert exc.value.status_code == 422


@pytest.mark.parametrize("kind", ["remove", "shift"])
def test_collect_single_work_op(tx_db: Session, kind: str) -> None:
    E = _Env(tx_db)
    g = E.goal()
    w = E.work(g.id, "W")
    E.cmt(g.id, w.id, E.sub_e)
    w_id = str(w.id)
    op = sp.RemoveWork(w_id) if kind == "remove" else sp.ShiftWorkWindow(w_id, 7)
    got = pa.collect_touched_employee_ids(tx_db, E.org.id, sp.GraphPatch((op,)))
    assert got == {E.sub_e}


def test_a1_all_10_primitives_and_world_graph_parity(tx_db: Session) -> None:
    E, GP = _Env(tx_db), sp.GraphPatch
    goal = E.goal("Full10")
    pr = E.pr(goal.id)
    w_rm, w_sp = E.work(goal.id, "Drop"), E.work(goal.id, "Split")
    w_rc, w_sc = E.work(goal.id, "Orph", w_rm.id), E.work(goal.id, "SpCh", w_sp.id)
    w_m1 = E.work(goal.id, "M1")
    w_m2, w_sh = E.work(goal.id, "M2", w_m1.id), E.work(goal.id, "Sh")
    c_can = E.cmt(goal.id, w_sh.id, E.sub_e, 20)
    c_shf, c_upd = (
        E.cmt(goal.id, w_sh.id, E.peer_e, 25),
        E.cmt(goal.id, w_rc.id, E.sub_e, 15),
    )
    cd = {"st_": cm.CommitmentStatus.CANCELLED, "ca": NOW - timedelta(days=1)}
    c_old = E.cmt(goal.id, w_sh.id, E.mgr_e, 10, **cd)
    rd: dict[str, Any] = {"source_work_id": w_rc.id, "target_work_id": w_sh.id}
    rd |= {
        "relation_kind": cm.RelationKind.WORK_DEPENDENCY,
        "dependency_kind": cm.DependencyKind.START_TO_START,
    }
    r_drop = E.rel(goal.id, rd)

    before = E.load(goal.id)
    wn, ws1, ws2, wmg = u(), u(), u(), u()
    sp_op = sp.SplitWork(
        str(w_sp.id),
        (_wn(ws1, goal.id, "S1"), _wn(ws2, goal.id, "S2", ws1)),
        (_dep(ws1, ws2),),
        (_ce(u(), E.sub_e, ws1, 20),),
    )
    mg_op = sp.MergeWorks((str(w_m1.id), str(w_m2.id)), _wn(wmg, goal.id, "Merged"))
    rt_op = sp.InjectRTFeedback("work_delay", work_id=str(w_sh.id), delay_days=7)
    ops = (
        sp.AddWork(_wn(wn, goal.id, "Add")),
        sp.RemoveWork(str(w_rm.id)),
        sp_op,
        mg_op,
        sp.ShiftWorkWindow(str(w_sh.id), 7),
        sp.AddRelation(_dep(wn, w_sh.id, "finish_to_start")),
        sp.AddRelation(_col(E.sub_e, E.peer_e, wn)),
        sp.RemoveRelation(str(r_drop.id)),
        sp.UpsertCommitment(_ce(c_upd.id, E.sub_e, w_rc.id, 35, W2, W2)),
        sp.UpsertCommitment(_ce(u(), E.mgr_e, wn, 20, W1, W2)),
        sp.RemoveCommitment(str(c_can.id)),
        rt_op,
    )
    patch = GP(ops=ops)
    expected = sp.apply_patch(before, patch)
    pa.apply_patch_to_db(tx_db, E.org.id, goal, pr, patch, NOW)
    reloaded = E.load(goal.id)
    for attr in ("works", "relations", "commitments"):
        fn = attrgetter(f"{attr[:-1]}_id")
        assert sorted(getattr(reloaded, attr), key=fn) == sorted(
            getattr(expected, attr), key=fn
        )

    tx_db.expire_all()
    assert tx_db.get(cm.CollabWork, w_rc.id).parent_work_id is None  # type: ignore[union-attr]
    assert tx_db.get(cm.CollabWork, w_sc.id).parent_work_id is None  # type: ignore[union-attr]
    c1, c2, c3 = [
        tx_db.get(cm.CollabCommitment, i) for i in (c_can.id, c_old.id, c_shf.id)
    ]
    assert c1 and c1.status == cm.CommitmentStatus.CANCELLED and c1.closed_at == NOW
    assert c2 and c2.start_date == W1 and c3 and c3.start_date == W3
    for kind in ("leave", "load_change", "person_offboard"):
        rt_op_b = sp.InjectRTFeedback(kind, person_id=str(E.sub_e), week_start=W1)  # type: ignore[arg-type]
        with pytest.raises(PatchInvalid) as exc:
            E.apply(goal, pr, (rt_op_b,))
        assert exc.value.status_code == 422


def test_remove_unknown_relation(tx_db: Session) -> None:
    E = _Env(tx_db)
    g = E.goal()
    ops = (sp.RemoveRelation(str(u())),)
    with pytest.raises(sp.PatchError):
        sp.apply_patch(E.load(g.id), sp.GraphPatch(ops))
    with pytest.raises(PatchInvalid) as exc:
        E.apply(g, E.pr(g.id), ops)
    assert exc.value.status_code == 422


def test_a2_savepoint_rollback_leaves_zero_partial_writes(tx_db: Session) -> None:
    E = _Env(tx_db)
    ga, gb = E.goal("GA"), E.goal("GB")
    wb, pr = E.work(gb.id, "WB"), E.pr(ga.id)
    ops = (
        sp.AddWork(_wn(u(), ga.id, "RB")),
        sp.UpsertCommitment(_ce(u(), E.sub_e, wb.id)),
    )
    with pytest.raises(PatchInvalid), tx_db.begin_nested() as sp_tx:
        try:
            E.apply(ga, pr, ops)
        except Exception:
            sp_tx.rollback()
            raise
    assert not tx_db.exec(
        select(cm.CollabWork).where(cm.CollabWork.goal_id == ga.id)
    ).all()
    assert not tx_db.exec(
        select(cm.CollabCommitment).where(cm.CollabCommitment.goal_id == ga.id)
    ).all()


@pytest.mark.parametrize(
    "case", ["xw_up", "xc_up", "xc_rm", "xw_sh", "h_up", "h_rm", "h_w"]
)
def test_a3_rejects_cross_goal_and_synthetic_hold_ids(
    tx_db: Session, case: str
) -> None:
    E = _Env(tx_db)
    ga, gb = E.goal("GA"), E.goal("GB")
    wa, wb = E.work(ga.id, "WA"), E.work(gb.id, "WB")
    cb, pr = E.cmt(gb.id, wb.id, E.sub_e, 30), E.pr(ga.id)
    hold = f"{cb.id}::hold::{pr.id}::2026-12-07"
    ops: dict[str, sp.PatchOp] = {
        "xw_up": sp.UpsertCommitment(_ce(u(), E.sub_e, wb.id)),
        "xc_up": sp.UpsertCommitment(_ce(cb.id, E.sub_e, wa.id, 50)),
        "xc_rm": sp.RemoveCommitment(str(cb.id)),
        "xw_sh": sp.ShiftWorkWindow(str(wb.id), 7),
        "h_up": sp.UpsertCommitment(_ce(hold, E.sub_e, wa.id)),
        "h_rm": sp.RemoveCommitment(hold),
        "h_w": sp.AddWork(_wn(f"{wa.id}::hold::x", ga.id, "BadHold")),
    }
    with pytest.raises(PatchInvalid) as exc:
        E.apply(ga, pr, (ops[case],))
    assert exc.value.status_code == 422
    tx_db.expire_all()
    wb_a, cb_a = tx_db.get(cm.CollabWork, wb.id), tx_db.get(cm.CollabCommitment, cb.id)
    assert wb_a and wb_a.window_start == W1
    assert cb_a and cb_a.status == cm.CommitmentStatus.ACTIVE
    assert cb_a.allocation_percent == 30


def test_a4_adr0046_confirm_manager_forecasts_four_boundaries(tx_db: Session) -> None:
    E = _Env(tx_db)
    goal = E.goal("FG")
    work, pr = E.work(goal.id, "W1", e=W4), E.pr(goal.id)
    for eid, pct in ((E.sub_e, 30), (E.mgr_e, 25), (E.peer_e, 20)):
        E.fc(eid, pct)
    cw_d = {"employee_id": E.sub_e, "week_start": W3, "other_percent": 15}
    E.mk(cap.CapacityWeek, cw_d | {"confirmed_by_user_id": E.mgr_u})

    before = E.load(goal.id)
    ops = (
        sp.UpsertCommitment(_ce(u(), E.sub_e, work.id, 20, W1, W3)),
        sp.UpsertCommitment(_ce(u(), E.mgr_e, work.id, 20, W1, W1)),
        sp.UpsertCommitment(_ce(u(), E.peer_e, work.id, 20, W1, W1)),
    )
    patch = sp.GraphPatch(ops=ops)
    after = sp.apply_patch(before, patch)
    E.apply(goal, pr, ops)
    E.confirm(goal, pr, before, after, patch, (E.sub_e, E.mgr_e, E.peer_e))
    wmap = E.weeks()
    assert wmap == {(E.sub_e, W1): 30, (E.sub_e, W3): 15}
    assert not {(E.mgr_e, W1), (E.peer_e, W1), (E.sub_e, W2)} & wmap.keys()
    audits = E.audits()
    assert len(audits) == 1 and audits[0].target_type == "employee"
    assert audits[0].target_id == str(E.sub_e)
    assert audits[0].details["after_percent"] == 30
    assert audits[0].details["week_start"] == W1.isoformat()


def test_forecast_not_confirmed_for_cancelled_op(tx_db: Session) -> None:
    E = _Env(tx_db)
    g = E.goal()
    w, pr = E.work(g.id, "W"), E.pr(g.id)
    E.fc(E.sub_e, 30)
    before = E.load(g.id)
    c = _ce(u(), E.sub_e, w.id, 20)
    p = sp.GraphPatch((sp.UpsertCommitment(c), sp.RemoveCommitment(c.commitment_id)))
    after = sp.apply_patch(before, p)
    assert after == before
    E.apply(g, pr, p.ops)
    E.confirm(g, pr, before, after, p, (E.sub_e,))
    assert not E.weeks() and not E.audits()


def test_forecast_not_confirmed_for_other_pending_hold(tx_db: Session) -> None:
    e = _Env(tx_db)
    g = e.goal()
    w, pr, pending = e.work(g.id, "W"), e.pr(g.id), e.pr(g.id)
    rd: dict[str, Any] = {
        "work_id": w.id,
        "source_employee_id": e.sub_e,
        "target_employee_id": e.peer_e,
        "relation_kind": cm.RelationKind.PERSON_COLLABORATION,
        "collaboration_kind": cm.CollaborationKind.CO_CREATE,
    }
    e.rel(g.id, rd)
    e.mk(
        cap.CapacityWeekForecast,
        {
            "employee_id": e.sub_e,
            "week_start": W2,
            "forecast_other_percent": 30,
            "source": cap.ForecastSource.AGENT_AUTO,
            "basis_summary": "a",
        },
    )
    c = _ce(u(), e.sub_e, w.id, 20)
    pending.ops = encode_patch(sp.GraphPatch((sp.UpsertCommitment(c),)))
    pending.hold_expires_at = NOW + timedelta(hours=72)
    tx_db.add(pending)
    tx_db.flush()
    before = e.load(g.id)
    hold_id = f"{c.commitment_id}::hold::{pending.id}"
    expected_hold = replace(c, commitment_id=hold_id, is_hold=True)
    assert before.commitment(expected_hold.commitment_id) == expected_hold
    p = sp.GraphPatch((sp.ShiftWorkWindow(str(w.id), 7),))
    after = sp.apply_patch(before, p)
    assert pa.collect_touched_employee_ids(tx_db, e.org.id, p) == {e.sub_e, e.peer_e}
    e.apply(g, pr, p.ops)
    e.confirm(g, pr, before, after, p, (e.sub_e, e.peer_e))
    assert not e.weeks() and not e.audits()


@pytest.mark.parametrize("days", [1_000_000_000, -1_000_000_000])
def test_shift_delta_overflow(tx_db: Session, days: int) -> None:
    e = _Env(tx_db)
    g = e.goal()
    w = e.work(g.id, "W")
    ops = (sp.ShiftWorkWindow(str(w.id), days),)
    with pytest.raises(PatchInvalid) as exc:
        e.apply(g, e.pr(g.id), ops)
    assert exc.value.status_code == 422
    tx_db.refresh(w)
    assert (w.window_start, w.window_end) == (W1, W2)


def test_zero_day_shift_keeps_source_patch(tx_db: Session) -> None:
    e = _Env(tx_db)
    g = e.goal()
    w, pr_old, pr_new = e.work(g.id, "W"), e.pr(g.id), e.pr(g.id)
    c = e.cmt(g.id, w.id, e.sub_e, 20)
    c.source_patch_id = pr_old.id
    tx_db.add(c)
    tx_db.flush()
    e.apply(g, pr_new, (sp.ShiftWorkWindow(str(w.id), 0),))
    tx_db.refresh(c)
    assert c.source_patch_id == pr_old.id
