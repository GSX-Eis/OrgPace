"""Spec-First transaction, concurrency, and privacy tests (C1-C10) for CommitGate."""

from __future__ import annotations

import json
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.collab import policy
from app.domains.collab.commit_gate import (
    CollabNotFound,
    PatchConflict,
    PatchValidationFailed,
    commit_patch,
    decide_patch,
    propose_patch,
)
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.models import User
from tests.utils.org import delete_test_organization

W1, W1_END = date(2026, 12, 7), date(2026, 12, 13)
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4
CG, CW, CC, CP, CA = (
    cm.CollabGoal,
    cm.CollabWork,
    cm.CollabCommitment,
    cm.CollabPatch,
    cm.CollabPatchApproval,
)
AD, PS, CWk = cm.ApprovalDecision, cm.PatchStatus, cap.CapacityWeek


@pytest.fixture
def tx_db(db: Session) -> Generator[Session]:
    with db.begin_nested() as sp:
        yield db
        sp.rollback()


class _Env:
    def __init__(self, db: Session, nm: str, app: str = "manager_routed") -> None:
        self.db, self.oid, self._app, self._cs = db, u(), app, False
        db.add(om.Organization(id=self.oid, slug=f"cg-{self.oid.hex[:6]}", name=nm))
        db.flush()
        self.da = self.mk(om.Department, {"name": f"{nm}-A"}).id
        self.db_ = self.mk(om.Department, {"name": f"{nm}-B"}).id

    def mk[T](self, cls: type[T], d: dict[str, Any]) -> T:
        row = cast(Any, cls)(org_id=self.oid, **d)
        self.db.add(row)
        self.db.flush()
        return cast(T, row)

    def emp(
        self,
        nm: str,
        did: UUID,
        *,
        adm: bool = False,
        mgr: frozenset[UUID] = frozenset(),
        eid: UUID | None = None,
    ) -> tuple[UUID, UUID, Principal]:
        uid, emp_id, ml = u(), eid or u(), f"{u().hex[:8]}@t.local"
        self.db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
        self.db.flush()
        self.mk(om.Employee, {"id": emp_id, "department_id": did, "display_name": nm})
        m = self.mk(om.OrgMembership, {"user_id": uid, "employee_id": emp_id})
        if not self._cs:
            self._cs = True
            self.mk(
                cap.CapacitySetting,
                {"approval_mode": self._app, "updated_by_user_id": uid},
            )
        if adm:
            self.mk(om.RoleGrant, {"membership_id": m.id, "role": om.Role.ORG_ADMIN})
        for dept in mgr:
            d = {"membership_id": m.id, "role": om.Role.DEPT_MANAGER}
            self.mk(om.RoleGrant, d | {"department_id": dept})
        return uid, emp_id, Principal(ActorKind.USER, self.oid, uid, emp_id, adm, mgr)

    def week(self, eid: UUID, pct: int, uid: UUID) -> CWk:
        d = {"employee_id": eid, "week_start": W1, "other_percent": pct}
        return self.mk(CWk, d | {"confirmed_by_user_id": uid})

    def fc(self, eid: UUID, pct: int) -> None:
        d = {"employee_id": eid, "week_start": W1, "forecast_other_percent": pct}
        fs = cap.ForecastSource.AGENT_AUTO
        self.mk(cap.CapacityWeekForecast, d | {"source": fs, "basis_summary": "a"})

    def gw(self, uid: UUID) -> tuple[cm.CollabGoal, cm.CollabWork]:
        gd = {"title": "G", "target_start": W1, "target_end": W1_END}
        g = self.mk(CG, gd | {"owner_user_id": uid})
        wd = {"goal_id": g.id, "title": "W", "window_start": W1, "window_end": W1_END}
        return g, self.mk(CW, wd)


def _p(eid: UUID, wid: UUID | str, pct: int) -> sc.GraphPatch:
    edge = sc.CommitmentEdge(str(u()), str(eid), str(wid), pct, W1, W1_END)
    return sc.GraphPatch(ops=(sc.UpsertCommitment(edge),))


def test_c1_concurrent_double_spend_allows_only_one_commit(db: Session) -> None:
    bind, env = db.get_bind(), _Env(db, "C1")
    um, _, pm = env.emp("Mgr", env.da, mgr=frozenset({env.da}))
    eu, ee, _ = env.emp("Emp", env.da)
    env.week(ee, 20, eu)
    g1, w1 = env.gw(um)
    g2, w2 = env.gw(um)
    oid, barrier = env.oid, Barrier(2)
    db.commit()

    def worker(gid: UUID, wid: UUID) -> str:
        with Session(bind) as s:
            barrier.wait(timeout=10)
            try:
                pr = propose_patch(pm, s, gid, _p(ee, wid, 40), now=NOW)
                s.commit()
                return str(pr.status.value)
            except PatchValidationFailed:
                s.rollback()
                return "failed"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs = (pool.submit(worker, g1.id, w1.id), pool.submit(worker, g2.id, w2.id))
            assert sorted(f.result(timeout=15) for f in fs) == ["committed", "failed"]
        db.expire_all()
        cmts = db.exec(select(CC).where(CC.org_id == oid, CC.employee_id == ee)).all()
        wk = db.exec(select(CWk).where(CWk.org_id == oid, CWk.employee_id == ee)).one()
        assert len(cmts) == 1 and cmts[0].allocation_percent == 40
        assert wk.other_percent + cmts[0].allocation_percent <= 70
    finally:
        delete_test_organization(db, oid)


def test_c2_reverse_employee_order_locking_no_deadlock(db: Session) -> None:
    bind, env = db.get_bind(), _Env(db, "C2")
    ea, eb = sorted([u(), u()])
    um, _, pm = env.emp("Mgr", env.da, mgr=frozenset({env.da}))
    ua, _, _ = env.emp("EmpA", env.da, eid=ea)
    ub, _, _ = env.emp("EmpB", env.da, eid=eb)
    env.week(ea, 10, ua)
    env.week(eb, 10, ub)
    g1, w1 = env.gw(um)
    g2, w2 = env.gw(um)
    oid, barrier = env.oid, Barrier(2)
    db.commit()

    def worker(gid: UUID, wid: UUID, order: tuple[UUID, UUID]) -> str:
        ops = (_p(order[0], wid, 20).ops[0], _p(order[1], wid, 20).ops[0])
        with Session(bind) as s:
            barrier.wait(timeout=10)
            pr = propose_patch(pm, s, gid, sc.GraphPatch(ops=ops), now=NOW)
            s.commit()
            return str(pr.status.value)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs = (
                pool.submit(worker, g1.id, w1.id, (ea, eb)),
                pool.submit(worker, g2.id, w2.id, (eb, ea)),
            )
            assert [f.result(timeout=15) for f in fs] == ["committed", "committed"]
        db.expire_all()
        assert len(db.exec(select(CC).where(CC.org_id == oid)).all()) == 4
    finally:
        delete_test_organization(db, oid)


def test_c3_partial_failure_rolls_back_savepoint_atomically(tx_db: Session) -> None:
    env = _Env(tx_db, "C3", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    ua, ea, _ = env.emp("EmpA", env.da)
    ub, eb, _ = env.emp("EmpB", env.da)
    env.week(ea, 10, ua)
    wb = env.week(eb, 10, ub)
    g, _ = env.gw(uo)
    nwid = u()
    nw = sc.WorkNode(str(nwid), str(g.id), "NewWork", "D", W1, W1_END)
    ops = (sc.AddWork(nw), _p(ea, nwid, 20).ops[0], _p(eb, nwid, 30).ops[0])
    pr = propose_patch(po, tx_db, g.id, sc.GraphPatch(ops=ops), now=NOW)
    wb.other_percent = 50
    tx_db.add(wb)
    tx_db.flush()

    with pytest.raises(PatchValidationFailed) as ei:
        commit_patch(po, tx_db, pr.id, now=NOW)
    assert ei.value.status_code == 409 and "over_capacity" in ei.value.codes
    tx_db.refresh(pr)
    assert pr.status == PS.FAILED and pr.fail_reason == "over_capacity"
    assert tx_db.get(CW, nwid) is None
    assert tx_db.exec(select(CC).where(CC.org_id == env.oid)).all() == []
    ev_q = select(AuditEvent).where(
        AuditEvent.org_id == env.oid, AuditEvent.action == "collab.patch_failed"
    )
    assert any(a.target_id == str(pr.id) for a in tx_db.exec(ev_q).all())


def test_c4_rejection_releases_hold_and_redacts_private_reason(tx_db: Session) -> None:
    env = _Env(tx_db, "C4", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    _, _, pp = env.emp("Proposer", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    _, _, pmgr = env.emp("Mgr", env.da, mgr=frozenset({env.da}))
    _, _, padm = env.emp("Admin", env.da, adm=True)
    env.week(ee, 20, eu)
    g, w = env.gw(uo)

    pr = propose_patch(pp, tx_db, g.id, _p(ee, w.id, 40), now=NOW)
    with pytest.raises(PatchValidationFailed):
        propose_patch(po, tx_db, g.id, _p(ee, w.id, 30), now=NOW)
    pr = decide_patch(po, tx_db, pr.id, decision=AD.APPROVED, now=NOW)
    assert pr.status == PS.PENDING

    sec = "私人家庭事务"
    pr = decide_patch(pe, tx_db, pr.id, decision=AD.REJECTED, reason=sec, now=NOW)
    assert pr.status == PS.FAILED and pr.fail_reason == "rejected"
    assert tx_db.exec(select(CC).where(CC.org_id == env.oid)).all() == []
    assert (
        tx_db.exec(select(em.Evidence).where(em.Evidence.org_id == env.oid)).all() == []
    )
    auds = tx_db.exec(select(AuditEvent).where(AuditEvent.org_id == env.oid)).all()
    assert sec not in json.dumps([a.details for a in auds], ensure_ascii=False)

    ap = tx_db.exec(
        select(CA).where(
            CA.org_id == env.oid,
            CA.patch_id == pr.id,
            CA.approval_role == cm.ApprovalRole.SELF_CONSENT,
        )
    ).one()
    kw: dict[str, Any] = {
        "subject_employee_id": ee,
        "approval_role": ap.approval_role.value,
        "decision": ap.decision.value,
        "reason": ap.reason,
        "org_id": env.oid,
    }
    red = policy.VisibilityPolicy.redact_rejection_for_viewer
    assert red(pe, **kw).decision == "rejected" and red(pe, **kw).reason == sec
    for viewer in (pp, po, pmgr, padm):
        rv = red(viewer, **kw)
        assert rv.decision == "not_reached" and rv.reason is None
    pr2 = propose_patch(po, tx_db, g.id, _p(ee, w.id, 30), now=NOW)
    assert pr2.status == PS.PENDING


def test_c5_expired_hold_decide_marks_failed_and_releases_capacity(
    tx_db: Session,
) -> None:
    env = _Env(tx_db, "C5", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    env.week(ee, 20, eu)
    g, w = env.gw(uo)
    pr = propose_patch(po, tx_db, g.id, _p(ee, w.id, 40), now=NOW)
    exp = NOW + timedelta(hours=72)
    with pytest.raises(PatchConflict) as ei:
        decide_patch(pe, tx_db, pr.id, decision=AD.APPROVED, now=exp)
    assert ei.value.status_code == 409
    tx_db.refresh(pr)
    assert pr.status == PS.FAILED and pr.fail_reason == "expired"
    pr2 = propose_patch(po, tx_db, g.id, _p(ee, w.id, 40), now=exp)
    assert pr2.status == PS.PENDING


def test_c6_forbids_self_approval_and_self_direct_commit(tx_db: Session) -> None:
    env = _Env(tx_db, "C6")
    um, em_, pm = env.emp("Mgr", env.da, mgr=frozenset({env.da}))
    env.week(em_, 10, um)
    g, w = env.gw(um)
    pr = propose_patch(pm, tx_db, g.id, _p(em_, w.id, 20), now=NOW)
    assert pr.status == PS.PENDING
    with pytest.raises(policy.SelfApprovalForbidden) as ei:
        decide_patch(pm, tx_db, pr.id, decision=AD.APPROVED, now=NOW)
    assert ei.value.status_code == 403


def test_c7_adr0046_confirms_only_managed_subordinate_forecast(tx_db: Session) -> None:
    env = _Env(tx_db, "C7")
    um, em_, pm = env.emp("Mgr", env.da, mgr=frozenset({env.da}))
    _, es, _ = env.emp("Sub", env.da)
    _, ep, _ = env.emp("Peer", env.db_)
    _, _, padm = env.emp("Admin", env.db_, adm=True)
    for eid, pct in ((es, 20), (em_, 10), (ep, 15)):
        env.fc(eid, pct)
    g, w = env.gw(um)

    pr_sub = propose_patch(pm, tx_db, g.id, _p(es, w.id, 20), now=NOW)
    assert pr_sub.status == PS.COMMITTED
    ops = (_p(em_, w.id, 10).ops[0], _p(ep, w.id, 10).ops[0])
    pr_mix = propose_patch(pm, tx_db, g.id, sc.GraphPatch(ops=ops), now=NOW)
    assert pr_mix.status == PS.PENDING
    commit_patch(padm, tx_db, pr_mix.id, now=NOW)
    wks = tx_db.exec(select(CWk).where(CWk.org_id == env.oid)).all()
    assert [(r.employee_id, r.other_percent) for r in wks] == [(es, 20)]
    act = "capacity.workload_confirmed_from_forecast"
    aud = tx_db.exec(
        select(AuditEvent).where(AuditEvent.org_id == env.oid, AuditEvent.action == act)
    ).all()
    assert len(aud) == 1 and aud[0].target_id == str(es)


def test_c8_cross_tenant_returns_404_with_zero_mutation(tx_db: Session) -> None:
    ea, eb = _Env(tx_db, "C8A", "direct_consent"), _Env(tx_db, "C8B")
    ua, emp_a, pa = ea.emp("Alice", ea.da)
    _, _, pb = eb.emp("AdminB", eb.db_, adm=True)
    ea.week(emp_a, 10, ua)
    ga, wa = ea.gw(ua)
    pr = propose_patch(pa, tx_db, ga.id, _p(emp_a, wa.id, 20), now=NOW)
    for call in (
        lambda: propose_patch(pb, tx_db, ga.id, _p(emp_a, wa.id, 10), now=NOW),
        lambda: decide_patch(pb, tx_db, pr.id, decision=AD.APPROVED, now=NOW),
        lambda: commit_patch(pb, tx_db, pr.id, now=NOW),
    ):
        with pytest.raises(CollabNotFound) as ei:
            call()
        assert ei.value.status_code == 404
    tx_db.refresh(ga)
    tx_db.refresh(pr)
    assert ga.revision == 1 and pr.status == PS.PENDING


def test_c10_audit_events_have_frontend_and_i18n_labels() -> None:
    root = Path(__file__).resolve().parents[4]
    lbls = (root / "frontend/src/components/Admin/auditLabels.ts").read_text()
    evs = [f"collab.patch_{s}" for s in ("proposed", "decided", "committed", "failed")]
    assert all(f'"{ev}"' in lbls for ev in evs)
    for loc in ("en", "zh-CN"):
        p = root / f"frontend/src/i18n/locales/{loc}/audit.json"
        acts = json.loads(p.read_text())["actions"]
        assert all(acts.get(ev.replace(".", "_")) for ev in evs)
