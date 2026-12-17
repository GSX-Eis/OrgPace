"""Spec-First transaction, concurrency, and privacy tests (C1-C10) for CommitGate."""

from __future__ import annotations

import json
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any, Self, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.audit.service import list_events
from app.domains.capacity import models as cap
from app.domains.collab import commit_gate as cg
from app.domains.collab import models as cm
from app.domains.collab import patch_apply, policy, queries
from app.domains.collab.commit_gate import (
    PatchConflict,
    PatchFailed,
    PatchValidationFailed,
)
from app.domains.evidence import models as em
from app.domains.inbox.models import InboxItem, InboxKind, InboxTargetType
from app.domains.inbox.service import my_inbox
from app.domains.org import models as om
from app.i18n import use_locale
from app.models import User
from tests.utils.org import delete_test_organization

W1, W1_END, u = date(2026, 12, 7), date(2026, 12, 13), uuid4
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
CG, CW, CC = cm.CollabGoal, cm.CollabWork, cm.CollabCommitment
CP, CA, PS = cm.CollabPatch, cm.CollabPatchApproval, cm.PatchStatus
AD, CWk, AE = cm.ApprovalDecision, cap.CapacityWeek, AuditEvent
GP, WN, CE, SW = sc.GraphPatch, sc.WorkNode, sc.CommitmentEdge, sc.ShiftWorkWindow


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
        self.da = self.mk(om.Department, name=f"{nm}-A").id
        self.db_ = self.mk(om.Department, name=f"{nm}-B").id

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: Any) -> None:
        delete_test_organization(self.db, self.oid)

    def mk[T](self, cls: type[T], **kw: Any) -> T:
        row = cast(Any, cls)(org_id=self.oid, **kw)
        self.db.add(row)
        self.db.flush()
        return cast(T, row)

    def emp(self, nm: str, did: UUID, **kw: Any) -> tuple[UUID, UUID, Principal]:
        adm, mgr = bool(kw.get("adm", False)), bool(kw.get("mgr", False))
        uid, emp_id, ml = u(), kw.get("eid") or u(), f"{u().hex[:8]}@t.local"
        self.db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
        self.db.flush()
        self.mk(om.Employee, id=emp_id, department_id=did, display_name=nm)
        m = self.mk(om.OrgMembership, user_id=uid, employee_id=emp_id)
        if not self._cs:
            self._cs = True
            self.mk(
                cap.CapacitySetting, approval_mode=self._app, updated_by_user_id=uid
            )
        RG, DM = om.RoleGrant, om.Role.DEPT_MANAGER
        if adm:
            self.mk(RG, membership_id=m.id, role=om.Role.ORG_ADMIN)
        md = frozenset({did}) if mgr else frozenset()
        if mgr:
            self.mk(RG, membership_id=m.id, role=DM, department_id=did)
        return uid, emp_id, Principal(ActorKind.USER, self.oid, uid, emp_id, adm, md)

    def week(self, eid: UUID, pct: int, uid: UUID, ws: date = W1) -> CWk:
        kv = {"employee_id": eid, "week_start": ws, "other_percent": pct}
        return self.mk(CWk, **kv, confirmed_by_user_id=uid)

    def fc(self, eid: UUID, pct: int) -> None:
        fs = cap.ForecastSource.AGENT_AUTO
        kv = {"employee_id": eid, "week_start": W1, "forecast_other_percent": pct}
        self.mk(cap.CapacityWeekForecast, **kv, source=fs, basis_summary="a")

    def gw(self, uid: UUID) -> tuple[cm.CollabGoal, cm.CollabWork]:
        g = self.mk(
            CG, title="G", target_start=W1, target_end=W1_END, owner_user_id=uid
        )
        w = self.mk(CW, goal_id=g.id, title="W", window_start=W1, window_end=W1_END)
        return g, w


def _p(eid: UUID, wid: UUID | str, pct: int) -> GP:
    edge = CE(str(u()), str(eid), str(wid), pct, W1, W1_END)
    return GP(ops=(sc.UpsertCommitment(edge),))


def _pp(p: Principal, s: Session, gid: UUID, pt: GP, now: datetime = NOW) -> CP:
    return cg.propose_patch(p, s, gid, pt, now=now)


def _dp(
    p: Any,
    s: Session,
    pid: UUID,
    d: Any = AD.APPROVED,
    r: str | None = None,
    now: Any = NOW,
) -> CP:
    reason = r if r is not None or d != AD.REJECTED else "合成拒绝理由"
    return cg.decide_patch(p, s, pid, decision=d, reason=reason, now=now)


def _race(fn1: Any, fn2: Any) -> list[str]:
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(fn1), pool.submit(fn2)
        return sorted(f.result(timeout=15) for f in (f1, f2))


def test_c1_concurrent_double_spend_allows_only_one_commit(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "C1") as env:
        um, _, pm = env.emp("Mgr", env.da, mgr=True)
        eu, ee, pe = env.emp("Emp", env.da)
        env.week(ee, 20, eu)
        (g1, w1), (g2, w2) = env.gw(um), env.gw(um)
        (g1_id, w1_id), (g2_id, w2_id), bar = (g1.id, w1.id), (g2.id, w2.id), Barrier(2)
        db.commit()

        def w(gid: UUID, wid: UUID) -> str:
            with Session(bind) as s:
                bar.wait(timeout=10)
                try:
                    st = _pp(pm, s, gid, _p(ee, wid, 40)).status.value
                    s.commit()
                    return str(st)
                except PatchValidationFailed:
                    s.rollback()
                    return "failed"

        res = _race(lambda: w(g1_id, w1_id), lambda: w(g2_id, w2_id))
        assert res == ["failed", "pending"]
        db.expire_all()
        pending = _q(db, CP, org_id=env.oid, status=PS.PENDING)
        assert len(pending) == 1
        assert _dp(pe, db, pending[0].id).status == PS.COMMITTED
        db.commit()
        cmts = _q(db, CC, org_id=env.oid)
        wk = _q(db, CWk, org_id=env.oid, employee_id=ee)[0]
        assert len(cmts) == 1 and cmts[0].allocation_percent == 40
        assert wk.other_percent + 40 <= 70


def test_c2_reverse_employee_order_locking_no_deadlock(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "C2") as env:
        ea, eb = sorted([u(), u()])
        um, _, pm = env.emp("Mgr", env.da, mgr=True)
        ua, _, pa = env.emp("EmpA", env.da, eid=ea)
        ub, _, pb = env.emp("EmpB", env.da, eid=eb)
        env.week(ea, 10, ua)
        env.week(eb, 10, ub)
        (g1, w1), (g2, w2) = env.gw(um), env.gw(um)
        (g1_id, w1_id), (g2_id, w2_id), bar = (g1.id, w1.id), (g2.id, w2.id), Barrier(2)
        db.commit()

        def w(gid: UUID, wid: UUID, e1: UUID, e2: UUID) -> str:
            ops = (_p(e1, wid, 20).ops[0], _p(e2, wid, 20).ops[0])
            with Session(bind) as s:
                bar.wait(timeout=10)
                st = _pp(pm, s, gid, GP(ops=ops)).status.value
                s.commit()
                return str(st)

        res = _race(lambda: w(g1_id, w1_id, ea, eb), lambda: w(g2_id, w2_id, eb, ea))
        assert res == ["pending", "pending"]
        db.expire_all()
        for pr in _q(db, CP, org_id=env.oid):
            _dp(pa, db, pr.id)
            _dp(pb, db, pr.id)
        db.commit()
        assert len(_q(db, CC, org_id=env.oid)) == 4


def _q(s: Session, cls: Any, **f: Any) -> list[Any]:
    q = select(cls)
    for k, v in f.items():
        q = q.where(getattr(cls, k) == v)
    return list(s.exec(q).all())


def _assert_persisted_fail(bind: Any, oid: UUID, pid: UUID, reason: str) -> Session:
    s2 = Session(bind)
    got = s2.get(CP, pid)
    assert got and got.status == PS.FAILED and got.fail_reason == reason
    evs = _q(s2, AE, org_id=oid, action="collab.patch_failed")
    assert any(a.target_id == str(pid) for a in evs)
    return s2


def test_c3_partial_failure_rolls_back_savepoint_atomically(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "C3", "direct_consent") as env:
        uo, _, po = env.emp("Owner", env.da)
        ua, ea, pa = env.emp("EmpA", env.da)
        ub, eb, pb = env.emp("EmpB", env.da)
        env.week(ea, 10, ua)
        wb = env.week(eb, 10, ub)
        g, _ = env.gw(uo)
        nwid = u()
        nw = WN(str(nwid), str(g.id), "N", "D", W1, W1_END)
        ops = (sc.AddWork(nw), _p(ea, nwid, 20).ops[0], _p(eb, nwid, 30).ops[0])
        pr = _dp(pa, db, _pp(po, db, g.id, GP(ops=ops)).id)
        wb.other_percent = 50
        db.add(wb)
        db.commit()
        with pytest.raises(PatchFailed) as ei:
            _dp(pb, db, pr.id)
        assert ei.value.status_code == 409 and "over_capacity" in ei.value.codes
        assert str(eb) not in json.dumps(ei.value.detail)
        db.commit()
        with _assert_persisted_fail(bind, env.oid, pr.id, "over_capacity") as s2:
            assert s2.get(CW, nwid) is None and not _q(s2, CC, org_id=env.oid)


def test_c4_rejection_releases_hold_and_redacts_private_reason(tx_db: Session) -> None:
    env = _Env(tx_db, "C4", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    _, _, pp = env.emp("Proposer", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    _, _, pmgr = env.emp("Mgr", env.da, mgr=True)
    _, _, padm = env.emp("Admin", env.da, adm=True)
    env.week(ee, 20, eu)
    g, w = env.gw(uo)
    pr = _pp(pp, tx_db, g.id, _p(ee, w.id, 40))
    with pytest.raises(PatchValidationFailed) as pei:
        _pp(po, tx_db, g.id, _p(ee, w.id, 30))
    ok = not isinstance(pei.value, PatchFailed)
    assert ok and str(ee) not in json.dumps(pei.value.detail)
    assert _dp(po, tx_db, pr.id).status == PS.PENDING
    sec = "私人家庭事务"
    for blank in ("", "   ", None):  # NERE-2779: rejection reason is mandatory
        with pytest.raises(cg.PatchInvalid):
            cg.decide_patch(pe, tx_db, pr.id, decision=AD.REJECTED, reason=blank)
    pr = _dp(pe, tx_db, pr.id, AD.REJECTED, sec)
    assert pr.status == PS.FAILED and pr.fail_reason == "not_reached"
    assert not (_q(tx_db, CC, org_id=env.oid) or _q(tx_db, em.Evidence, org_id=env.oid))
    feed = list_events(
        tx_db, env.oid, target_type="collab_patch", target_ids=[str(pr.id)]
    )
    ns = ("collab.patch_failed", "not_reached")
    df = [e for e in feed.data if e.action in ns or e.details.get("decision") in ns]
    assert len(df) == 2 and all(e.actor is None for e in df)
    dump = json.dumps([e.details for e in feed.data], ensure_ascii=False)
    assert sec not in dump and "rejected" not in dump

    ap = _q(tx_db, CA, patch_id=pr.id, decision=AD.REJECTED)[0]
    kw: dict[str, Any] = {
        "subject_employee_id": ee,
        "org_id": env.oid,
        "reason": ap.reason,
    }
    kw |= {"approval_role": ap.approval_role.value, "decision": ap.decision.value}
    red = policy.VisibilityPolicy.redact_rejection_for_viewer
    assert red(pe, **kw).decision == "rejected" and red(pe, **kw).reason == sec
    for viewer in (pp, po, pmgr, padm):
        assert (rv := red(viewer, **kw)).decision == "not_reached" and rv.reason is None
    pr2 = _pp(po, tx_db, g.id, _p(ee, w.id, 30))
    assert _dp(pe, tx_db, pr2.id, AD.REJECTED, "x").fail_reason == "not_reached"
    pr3 = _dp(po, tx_db, _pp(pp, tx_db, g.id, _p(ee, w.id, 30)).id, AD.REJECTED, "m")
    assert pr3.status == PS.FAILED and pr3.fail_reason == "rejected"


def test_c5_expired_hold_decide_marks_failed_and_releases_capacity(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "C5", "direct_consent") as env:
        uo, _, po = env.emp("Owner", env.da)
        eu, ee, pe = env.emp("Emp", env.da)
        env.week(ee, 20, eu)
        g, w = env.gw(uo)
        pr = _pp(po, db, g.id, _p(ee, w.id, 40))
        db.commit()
        exp = NOW + timedelta(hours=72)
        with pytest.raises(PatchFailed) as ei:
            _dp(pe, db, pr.id, now=exp)
        assert ei.value.status_code == 409 and ei.value.fail_reason == "expired"
        db.commit()
        with _assert_persisted_fail(bind, env.oid, pr.id, "expired") as s2:
            assert _pp(po, s2, g.id, _p(ee, w.id, 40), exp).status == PS.PENDING


@pytest.mark.parametrize(
    ("known", "self_pct", "rejects"),
    [(0, 25, True), (0, 20, False), (10, 11, True), (10, 10, False)],
)
def test_nere2824_projected_week_cap_matches_the_write_gate(
    tx_db: Session, known: int, self_pct: int, rejects: bool
) -> None:
    """S1/S2 + known load: what the invitation card gates on is what the write path enforces."""
    env = _Env(tx_db, "CB1", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    _q(tx_db, cap.CapacitySetting, org_id=env.oid)[0].enabled = True
    # Two days of leave: a 60% week whose load the employee has not confirmed.
    env.mk(
        cap.CapacityUnavailability,
        employee_id=ee,
        start_date=W1,
        end_date=W1 + timedelta(days=1),
        created_by_user_id=eu,
    )
    g, w = env.gw(uo)
    if known:
        env.mk(
            CC,
            goal_id=g.id,
            work_id=w.id,
            employee_id=ee,
            allocation_percent=known,
            start_date=W1,
            end_date=W1_END,
        )
    pr = cg.propose_patch(
        po, tx_db, g.id, _p(ee, w.id, 40), now=NOW, allow_unknown_workload=True
    )
    outs = queries.list_patches(pe, tx_db, goal_id=g.id, now=NOW)
    (out,) = [o for o in outs if o.id == pr.id]
    (row,) = [r for r in out.load_impact if r.employee_id == ee and r.week_start == W1]
    assert (row.regular_cap, row.before_percent, row.load_state) == (
        60,
        None,
        "unconfirmed",
    )
    assert row.self_report_base_percent == known
    # What the card computes from the projection: self-reported + known + invited > cap.
    card_locks = self_pct + (row.self_report_base_percent or 0) + 40 > row.regular_cap
    try:
        cg.decide_patch(
            pe,
            tx_db,
            pr.id,
            decision=AD.APPROVED,
            self_workload_percent=self_pct,
            now=NOW,
        )
        gate_rejects = False
    except PatchValidationFailed as exc:
        assert exc.codes == ("over_capacity",)
        gate_rejects = True
    assert gate_rejects is card_locks is rejects


def test_c6_approval_commit_guards_and_dynamic_revalidation(tx_db: Session) -> None:
    env = _Env(tx_db, "C6")
    um, em_, pm = env.emp("Mgr", env.da, mgr=True)
    _, es, ps = env.emp("Sub", env.da)
    _, _, pm_old = env.emp("OldMgr", env.da, mgr=True)
    _, _, pp = env.emp("Proposer", env.db_)
    uother, _, pother = env.emp("Other", env.db_)
    (env.week(em_, 10, um), env.week(es, 10, um))
    (g, w), (g2, w2) = env.gw(um), env.gw(uother)
    pr, p_api = _pp(pp, tx_db, g.id, _p(em_, w.id, 20)), _p(em_, w.id, 5)
    for exc, fn in (
        (policy.SelfApprovalForbidden, lambda: _dp(pp, tx_db, pr.id)),
        (
            policy.CollabForbidden,
            lambda: cg.propose_patch(pm, tx_db, g.id, p_api, via="api"),
        ),
        (
            policy.CollabForbidden,
            lambda: cg.commit_patch(pother, tx_db, pr.id, now=NOW),
        ),
    ):
        with pytest.raises(exc):
            fn()
    with pytest.raises(PatchConflict) as ci:
        cg.commit_patch(pp, tx_db, pr.id, now=NOW)
    assert not isinstance(ci.value, PatchFailed)
    pr2 = _pp(pp, tx_db, g2.id, _p(es, w2.id, 20))
    _dp(pm_old, tx_db, pr2.id)
    _dp(ps, tx_db, pr2.id)
    mid = _q(tx_db, om.OrgMembership, user_id=pm_old.user_id)[0].id
    [tx_db.delete(rg) for rg in _q(tx_db, om.RoleGrant, membership_id=mid)]
    tx_db.flush()
    assert _dp(pother, tx_db, pr2.id).status == PS.PENDING
    assert _dp(pm, tx_db, pr2.id).status == PS.COMMITTED


def test_nere2819_delegate_approval_audits_acting_for(
    tx_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _Env(tx_db, "CB9")
    managers = sorted(
        (env.emp(f"Mgr{i}", env.da, mgr=True) for i in range(2)),
        key=lambda m: str(m[0]),
    )
    (um_lo, _, pm_lo), (um_hi, em_hi, _) = managers
    _, eb, pb = env.emp("Boss", env.da)
    _, es, _ = env.emp("Sub", env.da)
    _, _, pp = env.emp("Proposer", env.db_)
    # The boss is the superior of the manager with the LARGER user id only, so the
    # smallest-id manager (the old pick) is the wrong answer.
    env.mk(om.ReportingLine, employee_id=em_hi, manager_employee_id=eb)
    env.week(es, 10, um_hi)
    g, w = env.gw(um_hi)
    pr = _pp(pp, tx_db, g.id, _p(es, w.id, 20))
    setting = _q(tx_db, cap.CapacitySetting, org_id=env.oid)[0]
    setting.enabled, setting.visibility_mode = True, cap.VisibilityMode.OPEN
    hi_name = _q(tx_db, om.Employee, id=em_hi)[0].display_name

    def badge(viewer: Principal, patch_id: UUID) -> str | None:
        outs = queries.list_patches(
            viewer, tx_db, goal_id=g.id, pending_for_me=True, now=NOW
        )
        return next(o.acting_for_name for o in outs if o.id == patch_id)

    # S4/S6: the read-only badge names the manager the audit will record, and a
    # primary reviewer acts for nobody.
    assert badge(pb, pr.id) == hi_name
    assert badge(pm_lo, pr.id) is None
    real, calls = cg.reviewable_employees, []

    def once(*args: Any) -> dict[UUID, UUID | None]:
        # Any later resolution (e.g. after the signature is written) sees a changed org.
        calls.append(1)
        return real(*args) if len(calls) == 1 else {}

    monkeypatch.setattr(cg, "reviewable_employees", once)
    _dp(pb, tx_db, pr.id)  # the superior signs through the reporting line
    assert len(calls) == 1  # authorization and audit share one resolution
    monkeypatch.setattr(cg, "reviewable_employees", real)
    pr2 = _pp(pp, tx_db, g.id, _p(es, w.id, 10), now=NOW + timedelta(minutes=1))
    _dp(pm_lo, tx_db, pr2.id)  # a manager signs personally
    feed = list_events(
        tx_db, env.oid, action="collab.patch_decided", target_type="collab_patch"
    ).data
    by_target = {e.target_id: e for e in feed}
    delegated, personal = by_target[str(pr.id)], by_target[str(pr2.id)]
    assert delegated.details["acting_for_user_id"] == str(um_hi) != str(um_lo)
    assert delegated.details["delegation_mode"] == "org_hierarchy"
    assert delegated.acting_for_name == _q(tx_db, User, id=um_hi)[0].username
    assert delegated.details["acting_for"] == [
        {"subject_employee_id": str(es), "acting_for_user_id": str(um_hi)}
    ]
    assert delegated.acting_for_names == [delegated.acting_for_name]
    assert "acting_for_user_id" not in personal.details
    assert "acting_for" not in personal.details
    assert personal.acting_for_name is None and personal.acting_for_names == []


def test_nere2824_one_signature_keeps_each_duty_original_manager(
    tx_db: Session,
) -> None:
    env = _Env(tx_db, "CB9B")
    um_a, em_a, _ = env.emp("MgrA", env.da, mgr=True)
    um_b, em_b, _ = env.emp("MgrB", env.db_, mgr=True)
    _, eb, pb = env.emp("Boss", env.da)
    _, ex, _ = env.emp("SubX", env.da)
    _, ey, _ = env.emp("SubY", env.db_)
    _, _, pp = env.emp("Proposer", env.db_)
    # One superior covers both managers, so one signature carries two duties.
    for mgr in (em_a, em_b):
        env.mk(om.ReportingLine, employee_id=mgr, manager_employee_id=eb)
    for emp, uid in ((ex, um_a), (ey, um_b)):
        env.week(emp, 10, uid)
    g, w = env.gw(um_a)
    ops = (_p(ex, w.id, 20).ops[0], _p(ey, w.id, 20).ops[0])
    pr = _pp(pp, tx_db, g.id, GP(ops=ops))
    _dp(pb, tx_db, pr.id)
    (event,) = list_events(
        tx_db, env.oid, action="collab.patch_decided", target_type="collab_patch"
    ).data
    owners = {str(ex): str(um_a), str(ey): str(um_b)}
    assert sorted(
        (r["subject_employee_id"], r["acting_for_user_id"])
        for r in event.details["acting_for"]
    ) == sorted(owners.items())
    assert event.details["acting_for_user_id"] == min(owners.values())
    names = {_q(tx_db, User, id=x)[0].username for x in (um_a, um_b)}
    assert set(event.acting_for_names) == names and len(event.acting_for_names) == 2


def test_c7_adr0046_confirms_only_managed_subordinate_forecast(tx_db: Session) -> None:
    env = _Env(tx_db, "C7")
    um, em_, pm = env.emp("Mgr", env.da, mgr=True)
    _, es, ps = env.emp("Sub", env.da)
    _, ep, pp_ep = env.emp("Peer", env.db_)
    _, _, padm = env.emp("Admin", env.db_, adm=True)
    for eid, pct in ((es, 20), (em_, 10), (ep, 15)):
        env.fc(eid, pct)
    g, w = env.gw(um)
    ops = (_p(es, w.id, 20).ops[0], _p(em_, w.id, 10).ops[0], _p(ep, w.id, 10).ops[0])
    pr_mix = _pp(pm, tx_db, g.id, GP(ops=ops))
    assert pr_mix.status == PS.PENDING
    assert _dp(ps, tx_db, pr_mix.id).status == PS.PENDING
    assert _dp(pp_ep, tx_db, pr_mix.id).status == PS.PENDING
    assert _dp(padm, tx_db, pr_mix.id).status == PS.COMMITTED
    cws = _q(tx_db, CWk, org_id=env.oid)
    assert [(r.employee_id, r.other_percent) for r in cws] == [(es, 20)]
    act = "capacity.workload_confirmed_from_forecast"
    aud = _q(tx_db, AE, org_id=env.oid, action=act)
    assert len(aud) == 1 and aud[0].target_id == str(es)


def test_c9_recompute_pending_delta_after_formal_reduction(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "C9Delta") as env:
        um, _, pm = env.emp("Manager", env.da, mgr=True)
        _, _, po = env.emp("Requester", env.da)
        eu, ee, pe = env.emp("Employee", env.da)
        wb, (g, w), cid = env.week(ee, 20, eu), env.gw(um), str(u())

        def op(pct: int) -> sc.UpsertCommitment:
            return sc.UpsertCommitment(CE(cid, str(ee), str(w.id), pct, W1, W1_END))

        assert (
            _dp(pe, db, _pp(pm, db, g.id, GP(ops=(op(40),))).id).status == PS.COMMITTED
        )
        pend = _pp(po, db, g.id, GP(ops=(op(50),)))
        assert pend.status == PS.PENDING
        before_n = len(_q(db, CP, org_id=env.oid))
        for ops in (
            (op(30), _p(ee, w.id, 10).ops[0]),
            (sc.RemoveCommitment(cid), _p(ee, w.id, 40).ops[0]),
        ):
            prev = cg.preview_patch(pm, db, g.id, GP(ops=ops), now=NOW)
            assert not prev.is_feasible
            assert any(f.code == "over_capacity" for f in prev.hard_findings)
            with pytest.raises(PatchValidationFailed) as ei:
                _pp(pm, db, g.id, GP(ops=ops))
            assert "over_capacity" in ei.value.codes
        assert len(_q(db, CP, org_id=env.oid)) == before_n
        assert [r.allocation_percent for r in _q(db, CC, org_id=env.oid)] == [40]
        assert pend.status == PS.PENDING

        wb.other_percent = 10
        db.flush()
        p_drop = _pp(po, db, g.id, GP(ops=(op(10), _p(ee, w.id, 5).ops[0])))
        wb.other_percent, p_drop_id, pend_id = 25, p_drop.id, pend.id
        db.commit()
        assert _dp(pe, db, p_drop_id).status == PS.PENDING
        with pytest.raises(PatchFailed) as fei:
            _dp(pm, db, p_drop_id)
        assert "over_capacity" in fei.value.codes
        db.commit()
        with _assert_persisted_fail(bind, env.oid, p_drop_id, "over_capacity") as s2:
            assert [r.allocation_percent for r in _q(s2, CC, org_id=env.oid)] == [40]
            assert (p2 := s2.get(CP, pend_id)) and p2.status == PS.PENDING


def test_c9_preview_agrees_with_propose_on_shift(tx_db: Session) -> None:
    env = _Env(tx_db, "C9Preview")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    _, _, po = env.emp("Requester", env.da)
    eu, ee, pe = env.emp("Employee", env.da)
    w2 = W1 + timedelta(days=7)
    (env.week(ee, 10, eu), env.week(ee, 10, eu, w2))
    g, w = env.gw(um)
    g.target_end = w2 + timedelta(days=6)
    _pp(po, tx_db, g.id, _p(ee, w.id, 40))
    new = WN(str(u()), str(g.id), "N", "D", W1, W1_END)
    bad = GP(ops=(SW(str(w.id), 7), sc.AddWork(new), _p(ee, new.work_id, 60).ops[0]))
    edge = CE(str(u()), str(ee), str(w.id), 60, w2, w2 + timedelta(days=6))
    good = GP(ops=(SW(str(w.id), 7), sc.UpsertCommitment(edge)))
    prev = cg.preview_patch(pm, tx_db, g.id, bad, now=NOW)
    assert not prev.is_feasible and any(
        f.code == "over_capacity" for f in prev.hard_findings
    )
    assert cg.preview_patch(pm, tx_db, g.id, good, now=NOW).is_feasible
    with pytest.raises(PatchValidationFailed) as ei:
        _pp(pm, tx_db, g.id, bad)
    assert "over_capacity" in ei.value.codes
    assert _dp(pe, tx_db, _pp(pm, tx_db, g.id, good).id).status == PS.COMMITTED


def test_c9_dual_draft_same_temp_id_accumulates_independently(tx_db: Session) -> None:
    env = _Env(tx_db, "C9Tmp")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    _, _, po = env.emp("Requester", env.da)
    eu, ee, _ = env.emp("Employee", env.da)
    env.week(ee, 10, eu)
    g, w = env.gw(um)
    tmp = GP(
        ops=(sc.UpsertCommitment(CE("tmp-c1", str(ee), str(w.id), 40, W1, W1_END)),)
    )
    assert _pp(po, tx_db, g.id, tmp).status == PS.PENDING
    prev = cg.preview_patch(pm, tx_db, g.id, tmp, now=NOW)
    assert not prev.is_feasible and any(
        f.code == "over_capacity" for f in prev.hard_findings
    )
    assert len(_q(tx_db, CP, org_id=env.oid)) == 1
    with pytest.raises(PatchValidationFailed) as ei:
        _pp(pm, tx_db, g.id, tmp)
    assert "over_capacity" in ei.value.codes


def test_c3_final_savepoint_failure_persists_failed_and_rolls_back(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind = db.get_bind()
    with _Env(db, "C3SP") as env:
        um, _, pm = env.emp("Mgr", env.da, mgr=True)
        _, es, ps = env.emp("Sub", env.da)
        env.fc(es, 20)
        g, w = env.gw(um)
        gid, wid = g.id, w.id

        def _boom(*_: Any) -> None:
            raise IntegrityError("stmt", {}, Exception("forced"))

        pr0 = _pp(pm, db, gid, _p(es, wid, 20))
        monkeypatch.setattr(patch_apply, "confirm_manager_forecasts", _boom)
        db.commit()
        with pytest.raises(PatchFailed) as ei:
            _dp(ps, db, pr0.id)
        assert "integrity_error" in ei.value.codes
        db.commit()
        with Session(bind) as s2:
            pr = _q(s2, CP, org_id=env.oid)[0]
            assert pr.status == PS.FAILED and pr.committed_at is None
            assert pr.fail_reason == "integrity_error"
            evs = _q(s2, AE, org_id=env.oid, action="collab.patch_failed")
            assert any(a.target_id == str(pr.id) for a in evs)
            assert not _q(s2, CC, org_id=env.oid) and not _q(s2, CWk, org_id=env.oid)
            assert (g2 := s2.get(CG, gid)) and g2.revision == 1


def test_c8_cross_tenant_returns_404_with_zero_mutation(tx_db: Session) -> None:
    ea, eb = _Env(tx_db, "C8A", "direct_consent"), _Env(tx_db, "C8B")
    ua, emp_a, _ = ea.emp("Alice", ea.da)
    _, _, po = ea.emp("Proposer", ea.da)
    _, _, pb = eb.emp("AdminB", eb.db_, adm=True)
    ea.week(emp_a, 10, ua)
    ga, wa = ea.gw(ua)
    pr = _pp(po, tx_db, ga.id, _p(emp_a, wa.id, 20))
    for fn in (
        lambda: _pp(pb, tx_db, ga.id, _p(emp_a, wa.id, 10)),
        lambda: _dp(pb, tx_db, pr.id),
        lambda: cg.commit_patch(pb, tx_db, pr.id, now=NOW),
    ):
        with pytest.raises(cg.CollabNotFound) as ei:
            fn()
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
        raw = (root / f"frontend/src/i18n/locales/{loc}/audit.json").read_text()
        assert all(json.loads(raw)["actions"].get(ev.replace(".", "_")) for ev in evs)


def test_cb1_scoped_validation_isolates_unrelated_and_breaks_deadlock(
    tx_db: Session,
) -> None:
    env = _Env(tx_db, "CB1")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    uo, _, _ = env.emp("Owner", env.da)
    u_ok, e_ok, p_ok = env.emp("OkEmp", env.da)
    u_ov, e_ov, p_ov = env.emp("OverEmp", env.da)
    u_off, e_off, _ = env.emp("OffEmp", env.da)
    _, e_nofc, _ = env.emp("NoFcEmp", env.da)
    env.week(e_ok, 10, u_ok)
    w_ov = env.week(e_ov, 10, u_ov)
    env.week(e_off, 10, u_off)

    (g1, work1), (g2, work2), (g3, work3) = env.gw(um), env.gw(uo), env.gw(uo)
    c_ov = env.mk(
        CC,
        goal_id=g2.id,
        work_id=work2.id,
        employee_id=e_ov,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )
    env.mk(
        CC,
        goal_id=g3.id,
        work_id=work3.id,
        employee_id=e_off,
        allocation_percent=20,
        start_date=W1,
        end_date=W1_END,
    )
    env.mk(
        CC,
        goal_id=g3.id,
        work_id=work3.id,
        employee_id=e_nofc,
        allocation_percent=20,
        start_date=W1,
        end_date=W1_END,
    )
    off_row = tx_db.get(om.Employee, e_off)
    assert off_row is not None
    off_row.employment_status = om.EmploymentStatus.INACTIVE
    w_ov.other_percent = 50
    tx_db.add_all([off_row, w_ov])
    tx_db.flush()

    assert cg.preview_patch(
        pm, tx_db, g1.id, _p(e_ok, work1.id, 20), now=NOW
    ).is_feasible
    assert (
        _dp(p_ok, tx_db, _pp(pm, tx_db, g1.id, _p(e_ok, work1.id, 20)).id).status
        == PS.COMMITTED
    )

    c_ok = env.mk(
        CC,
        goal_id=g1.id,
        work_id=work1.id,
        employee_id=e_ok,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )
    w_ok = _q(tx_db, CWk, org_id=env.oid, employee_id=e_ok)[0]
    w_ok.other_percent = 50
    tx_db.add(w_ok)
    tx_db.flush()
    assert (
        _dp(
            p_ok,
            tx_db,
            _pp(pm, tx_db, g1.id, GP(ops=(sc.RemoveCommitment(str(c_ok.id)),))).id,
        ).status
        == PS.COMMITTED
    )
    _, _, po2 = env.emp("Owner2", env.da, mgr=True)
    assert po2.user_id is not None
    g2.owner_user_id = po2.user_id
    tx_db.add(g2)
    tx_db.flush()
    assert (
        _dp(
            p_ov,
            tx_db,
            _pp(po2, tx_db, g2.id, GP(ops=(sc.RemoveCommitment(str(c_ov.id)),))).id,
        ).status
        == PS.COMMITTED
    )

    w_ov.other_percent = 20
    tx_db.add(w_ov)
    tx_db.flush()
    env.mk(
        CC,
        goal_id=g2.id,
        work_id=work2.id,
        employee_id=e_ov,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )
    with pytest.raises(PatchValidationFailed) as ei:
        _pp(pm, tx_db, g1.id, _p(e_ov, work1.id, 20))
    assert "over_capacity" in ei.value.codes


def test_cb2_direct_consent_self_proposal_and_no_zombie_hold(tx_db: Session) -> None:
    env = _Env(tx_db, "CB2", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    env.week(ee, 10, eu)
    g, w = env.gw(uo)
    pr = _pp(pe, tx_db, g.id, _p(ee, w.id, 20))
    assert pr.status == PS.PENDING
    assert _dp(po, tx_db, pr.id).status == PS.COMMITTED

    env2 = _Env(tx_db, "CB2Dead", "direct_consent")
    u_sole, e_sole, p_sole = env2.emp("SoleOwner", env2.da)
    env2.week(e_sole, 10, u_sole)
    g2, w2 = env2.gw(u_sole)
    with pytest.raises(PatchConflict):
        _pp(p_sole, tx_db, g2.id, _p(e_sole, w2.id, 20))
    assert _q(tx_db, CP, org_id=env2.oid) == []


@pytest.mark.parametrize("kind", ["shift", "work_delay"])
def test_cb3_pending_shift_and_delay_block_double_spend(
    tx_db: Session, kind: str
) -> None:
    env = _Env(tx_db, f"CB3-{kind}")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    _, _, po = env.emp("Req", env.da)
    eu, ee, _ = env.emp("Emp", env.da)
    w2 = W1 + timedelta(days=7)
    (env.week(ee, 10, eu), env.week(ee, 10, eu, w2))
    (g1, work1), (g2, work2) = env.gw(um), env.gw(um)
    g1.target_end = w2 + timedelta(days=6)
    g2.target_end = w2 + timedelta(days=6)
    work2.window_start, work2.window_end = w2, w2 + timedelta(days=6)
    tx_db.add_all([g1, g2, work2])
    env.mk(
        CC,
        goal_id=g1.id,
        work_id=work1.id,
        employee_id=ee,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )
    op: sc.PatchOp = (
        SW(str(work1.id), 7, True)
        if kind == "shift"
        else sc.InjectRTFeedback("work_delay", work_id=str(work1.id), delay_days=7)
    )
    assert _pp(po, tx_db, g1.id, GP(ops=(op,))).status == PS.PENDING
    edge2 = CE(str(u()), str(ee), str(work2.id), 40, w2, w2 + timedelta(days=6))
    p_double = GP(ops=(sc.UpsertCommitment(edge2),))
    pv = cg.preview_patch(pm, tx_db, g2.id, p_double, now=NOW)
    assert not pv.is_feasible and any(
        f.code == "over_capacity" for f in pv.hard_findings
    )
    with pytest.raises(PatchValidationFailed) as ei:
        _pp(pm, tx_db, g2.id, p_double)
    assert "over_capacity" in ei.value.codes


def test_cb4_cross_goal_same_temp_id_proposes_and_commits(tx_db: Session) -> None:
    env = _Env(tx_db, "CB4", "direct_consent")
    uo, _, po = env.emp("Owner", env.da)
    _, _, pp = env.emp("Req", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    env.week(ee, 10, eu)
    (g1, w1), (g2, w2) = env.gw(uo), env.gw(uo)
    p1 = _pp(
        pp,
        tx_db,
        g1.id,
        GP(
            ops=(
                sc.UpsertCommitment(CE("tmp-c1", str(ee), str(w1.id), 20, W1, W1_END)),
            )
        ),
    )
    p2 = _pp(
        pp,
        tx_db,
        g2.id,
        GP(
            ops=(
                sc.UpsertCommitment(CE("tmp-c1", str(ee), str(w2.id), 20, W1, W1_END)),
            )
        ),
    )
    assert p1.status == PS.PENDING and p2.status == PS.PENDING
    assert _dp(po, tx_db, p1.id).status == PS.PENDING
    assert _dp(pe, tx_db, p1.id).status == PS.COMMITTED
    assert _dp(po, tx_db, p2.id).status == PS.PENDING
    assert _dp(pe, tx_db, p2.id).status == PS.COMMITTED


def test_cb5_all_done_rejects_empty_approvals_vacuous_truth(
    tx_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_plan = policy.ApprovalPlan(
        policy.ApprovalMode.MANAGER_ROUTED, (), False, frozenset(), False
    )
    assert not cg._all_done(empty_plan, set())
    env = _Env(tx_db, "CB5")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    g, _ = env.gw(um)
    nw = WN(str(u()), str(g.id), "Out", "D", W1, W1_END + timedelta(days=7))
    pr = env.mk(
        CP,
        goal_id=g.id,
        kind=cm.PatchKind.PROPOSE,
        status=PS.PENDING,
        ops=cg.encode_patch(GP(ops=(sc.AddWork(nw),))),
        proposed_by_user_id=um,
        hold_expires_at=NOW + timedelta(hours=1),
    )
    monkeypatch.setattr(cg, "_resolve_plan", lambda *_: empty_plan)
    with pytest.raises(PatchConflict):
        cg.commit_patch(pm, tx_db, pr.id, now=NOW)
    tx_db.refresh(pr)
    assert pr.status == PS.PENDING


@pytest.mark.parametrize(
    "kind,cid,delta,ok",
    [
        ("shift", None, 7, False),
        ("work_delay", None, 7, False),
        ("shift", "tmp-c1", 1, True),
        ("work_delay", "tmp-c1", 1, True),
        ("shift", "tmp-c1", 3, False),
        ("shift", "tmp-c1", 7, False),
    ],
)
def test_cb3_same_goal_new_commitment_with_pending_shift(
    tx_db: Session, kind: str, cid: str | None, delta: int, ok: bool
) -> None:
    env = _Env(tx_db, f"CB3Same-{kind}-{cid}-{delta}")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    _, _, req = env.emp("Req", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    w2 = W1 + timedelta(days=7)
    (env.week(ee, 10, eu), env.week(ee, 40, eu, w2))
    g, work = env.gw(um)
    g.target_end = W1_END + timedelta(days=7)
    tx_db.add(g)
    tx_db.flush()
    op: sc.PatchOp = (
        SW(str(work.id), delta, True)
        if kind == "shift"
        else sc.InjectRTFeedback("work_delay", work_id=str(work.id), delay_days=delta)
    )
    assert _pp(req, tx_db, g.id, GP(ops=(op,))).status == PS.PENDING
    edge = CE(cid or str(u()), str(ee), str(work.id), 40, W1, W1 + timedelta(days=4))
    patch = GP(ops=(sc.UpsertCommitment(edge),))
    pv = cg.preview_patch(pm, tx_db, g.id, patch, now=NOW)
    assert pv.is_feasible is ok
    if ok:
        assert not any(f.code == "over_capacity" for f in pv.hard_findings)
        assert _dp(pe, tx_db, _pp(pm, tx_db, g.id, patch).id).status == PS.COMMITTED
    else:
        ov = [f for f in pv.hard_findings if f.code == "over_capacity"]
        assert ov and all(f.week_start == w2 for f in ov)
        with pytest.raises(PatchValidationFailed) as exc:
            _pp(pm, tx_db, g.id, patch)
        assert "over_capacity" in exc.value.codes


def test_cb3_same_goal_compound_shift_and_same_temp_id(tx_db: Session) -> None:
    env = _Env(tx_db, "CB3Compound")
    um, _, pm = env.emp("Mgr", env.da, mgr=True)
    _, _, req = env.emp("Req", env.da)
    eu, ee, pe = env.emp("Emp", env.da)
    env.week(ee, 10, eu)
    g, work = env.gw(um)
    g.target_end = W1_END + timedelta(days=7)
    tx_db.add(g)
    tx_db.flush()
    pend = GP(
        ops=(
            sc.UpsertCommitment(
                CE("tmp-c1", str(ee), str(work.id), 40, W1, W1 + timedelta(days=4))
            ),
            SW(str(work.id), 1, True),
        )
    )
    assert _pp(req, tx_db, g.id, pend).status == PS.PENDING

    def _mk(pct: int) -> GP:
        return GP(
            ops=(
                sc.UpsertCommitment(
                    CE("tmp-c1", str(ee), str(work.id), pct, W1, W1 + timedelta(days=4))
                ),
            )
        )

    pv_bad = cg.preview_patch(pm, tx_db, g.id, _mk(30), now=NOW)
    assert not pv_bad.is_feasible
    assert any(f.code == "over_capacity" for f in pv_bad.hard_findings)
    with pytest.raises(PatchValidationFailed) as exc:
        _pp(pm, tx_db, g.id, _mk(30))
    assert "over_capacity" in exc.value.codes
    pv_ok = cg.preview_patch(pm, tx_db, g.id, _mk(20), now=NOW)
    assert pv_ok.is_feasible
    assert _dp(pe, tx_db, _pp(pm, tx_db, g.id, _mk(20)).id).status == PS.COMMITTED


def test_b1_new_goal_commit_gate_lifecycle_and_rollback(tx_db: Session) -> None:
    env = _Env(tx_db, "B1NewGoal")
    _, _, pa = env.emp("MgrA", env.da, mgr=True)
    _, _, pmb = env.emp("MgrB", env.db_, mgr=True)
    eu_a, ee_a, pe_a = env.emp("EmpA", env.da)
    eu_b, ee_b, pe_b = env.emp("EmpB", env.db_)
    (env.week(ee_a, 20, eu_a), env.week(ee_b, 20, eu_b))
    ng = cg.NewGoalDraftInput(
        title="新建协同目标", target_start=W1, target_end=W1_END, priority=5
    )
    _gp = lambda eid, pct: GP(  # noqa: E731
        ops=(
            sc.AddWork(WN("tw", "d", "拆", "交", W1, W1_END)),
            sc.UpsertCommitment(CE("tc", str(eid), "tw", pct, W1, W1_END)),
        ),
        note="草案",
    )
    for gv, nv in ((u(), ng), (None, None)):
        for fn in (cg.preview_patch, cg.propose_patch):
            with pytest.raises(cg.PatchInvalid):
                fn(pa, tx_db, gv, _gp(ee_a, 30), new_goal=nv, now=NOW)
    cnt = lambda: len(tx_db.exec(select(CG).where(CG.org_id == env.oid)).all())  # noqa: E731
    g0 = cnt()
    pv1 = cg.preview_patch(pa, tx_db, None, _gp(ee_a, 30), new_goal=ng, now=NOW)
    pv2 = cg.preview_patch(pa, tx_db, None, _gp(ee_a, 30), new_goal=ng, now=NOW)
    assert pv1.is_feasible and cnt() == g0
    assert (pv1.goal_id, pv1.graph_fingerprint) == (pv2.goal_id, pv2.graph_fingerprint)

    pw = cg.propose_patch(pa, tx_db, None, _gp(ee_b, 30), new_goal=ng, now=NOW)
    assert pw.status == PS.PENDING and pw.goal_id is None
    cg.withdraw_patch(pa, tx_db, pw.id, now=NOW)
    pe = cg.propose_patch(pa, tx_db, None, _gp(ee_b, 30), new_goal=ng, now=NOW)
    assert cg.expire_patches(tx_db, org_id=env.oid, now=NOW + timedelta(hours=73)) >= 1
    assert (tx_db.get_one(CP, pw.id).status, tx_db.get_one(CP, pe.id).status) == (
        PS.WITHDRAWN,
        PS.FAILED,
    )
    assert cnt() == g0

    pf = cg.propose_patch(pa, tx_db, None, _gp(ee_b, 50), new_goal=ng, now=NOW)
    with pytest.raises(PatchValidationFailed):
        cg.propose_patch(pa, tx_db, None, _gp(ee_b, 40), new_goal=ng, now=NOW)
    with pytest.raises(policy.SelfApprovalForbidden):
        _dp(pa, tx_db, pf.id, AD.APPROVED, now=NOW)
    _dp(pmb, tx_db, pf.id, AD.APPROVED, now=NOW)
    wk_b = tx_db.exec(
        select(CWk).where(CWk.org_id == env.oid, CWk.employee_id == ee_b)
    ).one()
    wk_b.other_percent = 60
    tx_db.flush()
    with pytest.raises(PatchFailed):
        _dp(pe_b, tx_db, pf.id, AD.APPROVED, now=NOW)
    tx_db.refresh(pf)
    assert pf.status == PS.FAILED and pf.goal_id is None and cnt() == g0

    wk_b.other_percent = 20
    tx_db.flush()
    pa2 = cg.propose_patch(pa, tx_db, None, _gp(ee_b, 30), new_goal=ng, now=NOW)
    _dp(pmb, tx_db, pa2.id, AD.APPROVED, now=NOW)
    cm_p = _dp(pe_b, tx_db, pa2.id, AD.APPROVED, now=NOW)
    assert cm_p.status == PS.COMMITTED and cm_p.goal_id is not None
    cr = tx_db.get_one(CG, cm_p.goal_id)
    assert cr.status == cm.GoalStatus.ACTIVE and cr.origin == "assistant"
    assert cr.owner_user_id == pa.user_id
    wks = tx_db.exec(select(CW).where(CW.goal_id == cr.id)).all()
    cts = tx_db.exec(select(CC).where(CC.goal_id == cr.id)).all()
    assert len(wks) == 1 and len(cts) == 1 and cts[0].work_id == wks[0].id
    aw = [o for o in cg.decode_patch(cm_p.ops).ops if isinstance(o, sc.AddWork)]
    assert aw and all(o.work.goal_id == str(cr.id) for o in aw)
    dc_pend = cg.propose_patch(pa, tx_db, None, _gp(ee_a, 30), new_goal=ng, now=NOW)
    assert dc_pend.status == PS.PENDING and dc_pend.goal_id is None
    dc = _dp(pe_a, tx_db, dc_pend.id, AD.APPROVED, now=NOW)
    assert dc.status == PS.COMMITTED and dc.goal_id
    assert tx_db.get_one(CG, dc.goal_id).status == cm.GoalStatus.ACTIVE
    zp_gp = GP(ops=(sc.AddWork(WN("tw-z", "d", "零人项", "交", W1, W1_END)),))
    zp = cg.propose_patch(pa, tx_db, None, zp_gp, new_goal=ng, now=NOW)
    assert zp.status == PS.COMMITTED and zp.goal_id


@pytest.mark.parametrize("same_work", [False, True])
@pytest.mark.parametrize("same_cmt", [False, True])
def test_b1_draft_hold_identity(
    tx_db: Session, same_work: bool, same_cmt: bool
) -> None:
    env = _Env(tx_db, "DraftHold")
    _, _, p = env.emp("AdminA", env.da, adm=True, mgr=True)
    env.emp("MgrB", env.db_, mgr=True)
    uid, eid, _ = env.emp("EmpB", env.db_)
    env.week(eid, 20, uid)
    ng = cg.NewGoalDraftInput(title="A", target_start=W1, target_end=W1_END)
    wid, cid = str(u()), str(u())

    def _pl(w: str, c: str, pct: int) -> GP:
        ce = CE(c, str(eid), w, pct, W1, W1_END)
        ops = (sc.AddWork(WN(w, "d", "W", "D", W1, W1_END)), sc.UpsertCommitment(ce))
        return GP(ops=ops)

    r = cg.propose_patch(p, tx_db, None, _pl(wid, cid, 40), new_goal=ng, now=NOW)
    assert r.status == PS.PENDING and r.goal_id is None
    ng2 = ng.model_copy(update={"title": "B"})
    nw = _pl(wid if same_work else str(u()), cid if same_cmt else str(u()), 30)
    assert not cg.preview_patch(p, tx_db, None, nw, new_goal=ng2, now=NOW).is_feasible
    with pytest.raises(PatchValidationFailed):
        cg.propose_patch(p, tx_db, None, nw, new_goal=ng2, now=NOW)


@pytest.mark.parametrize("both", [False, True])
def test_b1_draft_card_target_xor(tx_db: Session, both: bool) -> None:
    from app.domains.collab import queries

    p = Principal(ActorKind.USER, u(), u(), u(), False, frozenset())
    ng = {
        "title": "A",
        "target_start": W1.isoformat(),
        "target_end": W1_END.isoformat(),
    }
    args: dict[str, Any] = {"goal_id": str(u()), "new_goal": ng} if both else {}
    with pytest.raises(cg.PatchInvalid) as ex:
        queries.resolve_draft_card_payload(p, tx_db, {"arguments": args})
    assert ex.value.status_code == 422


def _ng_spec(title: str, eid: UUID, wid_s: str, pct: int) -> cg.PatchGroupMemberSpec:
    ng = cg.NewGoalDraftInput(title=title, target_start=W1, target_end=W1_END)
    pt = GP(
        ops=(
            sc.AddWork(WN(wid_s, "draft", title, "交付", W1, W1_END)),
            _p(eid, wid_s, pct).ops[0],
        )
    )
    return cg.PatchGroupMemberSpec(patch=pt, new_goal=ng)


def test_b2_1_linked_replacement_joint_feasible_and_commit(tx_db: Session) -> None:
    env = _Env(tx_db, "B21", "direct_consent")
    uo, _, po = env.emp("OwnA", env.da)
    uob, _, pob = env.emp("OwnB", env.db_)
    u_emp, ee, pe = env.emp("Emp", env.db_)
    env.week(ee, 0, u_emp)
    (ga, wa), (gb, wb) = env.gw(uo), env.gw(uob)
    cb = env.mk(
        CC,
        id=u(),
        goal_id=gb.id,
        work_id=wb.id,
        employee_id=ee,
        allocation_percent=50,
        start_date=W1,
        end_date=W1_END,
    )
    pa_op = _p(ee, wa.id, 60)
    assert not cg.preview_patch(
        po, tx_db, ga.id, pa_op, is_authorized_global_planner=True, now=NOW
    ).is_feasible
    reduce_b = GP(
        ops=(sc.UpsertCommitment(CE(str(cb.id), str(ee), str(wb.id), 10, W1, W1_END)),)
    )
    specs = [
        cg.PatchGroupMemberSpec(goal_id=gb.id, patch=reduce_b),
        cg.PatchGroupMemberSpec(goal_id=ga.id, patch=pa_op),
    ]
    pv, _, _, _ = cg.preview_patch_group_with_impact(
        po, tx_db, specs, is_authorized_global_planner=True, now=NOW
    )
    assert pv.is_feasible and not pv.can_direct_commit and len(pv.members) == 2
    prs = cg.propose_patch_group(po, tx_db, specs, now=NOW)
    assert prs[0].patch_group_id and prs[0].patch_group_id == prs[1].patch_group_id
    assert prs[0].hold_expires_at == prs[1].hold_expires_at == NOW + cg.HOLD_DURATION
    assert all(r.status == PS.PENDING for r in prs)
    _dp(pob, tx_db, prs[0].id)
    _dp(pe, tx_db, prs[1].id)
    assert all(tx_db.get_one(CP, r.id).status == PS.PENDING for r in prs)
    _dp(pe, tx_db, prs[0].id)
    assert all(tx_db.get_one(CP, r.id).status == PS.COMMITTED for r in prs)
    tx_db.refresh(cb)
    assert cb.allocation_percent == 10
    assert sum(c.allocation_percent for c in _q(tx_db, CC, employee_id=ee)) == 70


def test_b2_2_direct_commit_member_waits_for_pending_sibling(tx_db: Session) -> None:
    env = _Env(tx_db, "B22", "manager_routed")
    uo, _, po = env.emp("OwnMgrA", env.da, mgr=True)
    _, _, pmb = env.emp("MgrB", env.db_, mgr=True)
    ub, eb, pb = env.emp("EmpB", env.db_)
    env.week(eb, 10, ub)
    (g1, _), (g2, w2) = env.gw(uo), env.gw(uo)
    zero_person_work = GP(
        ops=(sc.AddWork(WN(str(u()), str(g1.id), "W0", "D", W1, W1_END)),)
    )
    specs = [
        cg.PatchGroupMemberSpec(goal_id=g1.id, patch=zero_person_work),
        cg.PatchGroupMemberSpec(goal_id=g2.id, patch=_p(eb, w2.id, 30)),
    ]
    pv, _, _, _ = cg.preview_patch_group_with_impact(po, tx_db, specs, now=NOW)
    assert pv.members[0].can_direct_commit and not pv.members[1].can_direct_commit
    assert not pv.can_direct_commit
    prs = cg.propose_patch_group(po, tx_db, specs, now=NOW)
    assert all(r.status == PS.PENDING and r.committed_at is None for r in prs)
    assert not _q(tx_db, CC, org_id=env.oid)
    _dp(pmb, tx_db, prs[1].id)
    assert all(tx_db.get_one(CP, r.id).status == PS.PENDING for r in prs)
    _dp(pb, tx_db, prs[1].id)
    assert all(tx_db.get_one(CP, r.id).status == PS.COMMITTED for r in prs)
    assert len(_q(tx_db, CC, org_id=env.oid)) == 1


def test_b2_3_rejection_cascades_and_redacts_private_reason(tx_db: Session) -> None:
    from app.domains.collab import queries

    env = _Env(tx_db, "B23", "direct_consent")
    uo, _, po = env.emp("Own", env.da)
    cs = _q(tx_db, cap.CapacitySetting, org_id=env.oid)[0]
    cs.enabled = True
    tx_db.add(cs)
    _, _, pm = env.emp("Mgr", env.db_, mgr=True)
    ua, ea, pa = env.emp("EmpA", env.da)
    ub, eb, pb = env.emp("EmpB", env.db_)
    (env.week(ea, 10, ua), env.week(eb, 10, ub))
    (ga, wa), (gb, wb) = env.gw(uo), env.gw(uo)
    prs = cg.propose_patch_group(
        po,
        tx_db,
        [
            cg.PatchGroupMemberSpec(goal_id=ga.id, patch=_p(ea, wa.id, 30)),
            cg.PatchGroupMemberSpec(goal_id=gb.id, patch=_p(eb, wb.id, 30)),
        ],
        now=NOW,
    )
    _dp(pa, tx_db, prs[0].id)
    _dp(pb, tx_db, prs[1].id, d=AD.REJECTED, r="近期身体不适")
    assert all(
        (got := tx_db.get_one(CP, r.id)).status == PS.FAILED
        and got.fail_reason == "not_reached"
        for r in prs
    )
    assert not _q(tx_db, CC, org_id=env.oid)
    assert (
        queries.get_patch_detail(pb, tx_db, prs[1].id, now=NOW).approvals[0].reason
        == "近期身体不适"
    )
    for viewer in (po, pm, pa):
        for r in prs:
            p_out = queries.get_patch_detail(viewer, tx_db, r.id, now=NOW)
            assert p_out.fail_reason == "not_reached"
            assert all(
                a.reason is None
                and a.id is None
                and a.via is None
                and a.approver_user_id is None
                and a.subject_employee_id is None
                and a.subject_employee_name is None
                for a in p_out.approvals
                if a.is_redacted
            )
    assert all(
        "近期身体不适" not in json.dumps(ev.details)
        for ev in _q(tx_db, AE, org_id=env.oid)
    )
    # B4: MANAGER_OF_PERSON rejection in a group must also hide reason & stay neutral
    em2 = _Env(tx_db, "B23M", "manager_routed")
    uo2, _, po2 = em2.emp("Own2", em2.da, mgr=True)
    _, _, adm2 = em2.emp("Adm2", em2.da, adm=True)
    _, _, pmb2 = em2.emp("MgrB2", em2.db_, mgr=True)
    ub2, eb2, _ = em2.emp("EmpB2", em2.db_)
    cs2 = _q(tx_db, cap.CapacitySetting, org_id=em2.oid)[0]
    cs2.enabled = True
    tx_db.add(cs2)
    em2.week(eb2, 10, ub2)
    (g2a, w2a), (g2b, w2b) = em2.gw(uo2), em2.gw(uo2)
    mprs = cg.propose_patch_group(
        po2,
        tx_db,
        [
            cg.PatchGroupMemberSpec(goal_id=g2a.id, patch=_p(eb2, w2a.id, 10)),
            cg.PatchGroupMemberSpec(goal_id=g2b.id, patch=_p(eb2, w2b.id, 10)),
        ],
        now=NOW,
    )
    _dp(pmb2, tx_db, mprs[1].id, d=AD.REJECTED, r="保密事由")
    assert all(tx_db.get_one(CP, r.id).fail_reason == "not_reached" for r in mprs)
    assert (
        queries.get_patch_detail(pmb2, tx_db, mprs[1].id, now=NOW).approvals[0].reason
        == "保密事由"
    )
    for vis_mode in (
        cap.VisibilityMode.DEPARTMENT_SCOPED,
        cap.VisibilityMode.OPEN,
    ):
        cs2.visibility_mode = vis_mode
        tx_db.add(cs2)
        tx_db.flush()
        for v2 in (po2, adm2):
            p_o = queries.get_patch_detail(v2, tx_db, mprs[1].id, now=NOW)
            ap = p_o.approvals[0]
            assert (
                ap.decision == "not_reached"
                and ap.reason is None
                and ap.is_redacted
                and ap.id is None
                and ap.via is None
                and ap.approver_user_id is None
                and ap.subject_employee_id is None
                and ap.subject_employee_name is None
            )
            assert all(m.fail_reason == "not_reached" for m in p_o.group_members)


def test_b2_4_final_failure_rolls_back_group_and_new_goal(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "B24", "direct_consent") as env:
        uo, _, po = env.emp("Own", env.da)
        ub, eb, pb = env.emp("EmpB", env.db_)
        env.week(eb, 20, ub)
        ga, wa = env.gw(uo)
        go, wo = env.gw(uo)
        g0 = len(_q(db, CG, org_id=env.oid))
        prs = cg.propose_patch_group(
            po,
            db,
            [
                cg.PatchGroupMemberSpec(goal_id=ga.id, patch=_p(eb, wa.id, 20)),
                _ng_spec("新目标B24", eb, "wng24", 30),
            ],
            now=NOW,
        )
        _dp(pb, db, prs[0].id)
        ext_c = env.mk(
            CC,
            id=u(),
            goal_id=go.id,
            work_id=wo.id,
            employee_id=eb,
            allocation_percent=30,
            start_date=W1,
            end_date=W1_END,
        )
        db.commit()
        with pytest.raises(PatchFailed) as ei:
            _dp(pb, db, prs[1].id)
        assert ei.value.status_code == 409 and "over_capacity" in ei.value.codes
        db.commit()
        with _assert_persisted_fail(bind, env.oid, prs[0].id, "over_capacity") as s2:
            r1 = s2.get_one(CP, prs[1].id)
            assert r1.status == PS.FAILED and r1.fail_reason == "over_capacity"
            assert len(_q(s2, CG, org_id=env.oid)) == g0 and [
                c.id for c in _q(s2, CC, org_id=env.oid)
            ] == [ext_c.id]


def test_b2_5_and_b2_7_guards_and_validation(tx_db: Session) -> None:
    for mode, use_mgr in (("direct_consent", False), ("manager_routed", True)):
        env = _Env(tx_db, f"B25{mode[:2]}", mode)
        uo, _, po = env.emp("Own", env.da, mgr=use_mgr)
        _, _, pm = env.emp("MgrB", env.db_, mgr=True)
        ub, eb, pb = env.emp("EmpB", env.db_)
        env.week(eb, 10, ub)
        (g1, w1), (g2, w2) = env.gw(uo), env.gw(uo)
        specs = [
            cg.PatchGroupMemberSpec(goal_id=g1.id, patch=_p(eb, w1.id, 20)),
            cg.PatchGroupMemberSpec(goal_id=g2.id, patch=_p(eb, w2.id, 20)),
        ]
        prs = cg.propose_patch_group(po, tx_db, specs, now=NOW)
        with pytest.raises(policy.SelfApprovalForbidden):
            _dp(po, tx_db, prs[0].id)
        with pytest.raises(cg.PatchInvalid):
            cg.propose_patch_group(po, tx_db, specs[:1], now=NOW)
        with pytest.raises(cg.PatchInvalid):
            cg.propose_patch_group(po, tx_db, [specs[0], specs[0]], now=NOW)
        assert pm and pb
    env2 = _Env(tx_db, "B27Other")
    uo2, _, _ = env2.emp("Other", env2.da)
    og, ow = env2.gw(uo2)
    bad = [
        cg.PatchGroupMemberSpec(goal_id=g1.id, patch=_p(eb, w1.id, 10)),
        cg.PatchGroupMemberSpec(goal_id=og.id, patch=_p(eb, ow.id, 10)),
    ]
    for fn in (cg.preview_patch_group_with_impact, cg.propose_patch_group):
        with pytest.raises(cg.CollabNotFound):
            fn(po, tx_db, bad, now=NOW)


def test_b2_6_withdraw_and_expire_close_entire_group(tx_db: Session) -> None:
    env = _Env(tx_db, "B26", "direct_consent")
    uo, _, po = env.emp("Own", env.da)
    ua, ea, _ = env.emp("EmpA", env.da)
    env.week(ea, 10, ua)
    (g1, w1), (g2, w2) = env.gw(uo), env.gw(uo)
    specs = [
        cg.PatchGroupMemberSpec(goal_id=g1.id, patch=_p(ea, w1.id, 30)),
        cg.PatchGroupMemberSpec(goal_id=g2.id, patch=_p(ea, w2.id, 20)),
    ]
    pw = cg.propose_patch_group(po, tx_db, specs, now=NOW)
    cg.withdraw_patch(po, tx_db, pw[0].id, now=NOW)
    assert all(
        (r := tx_db.get_one(CP, x.id)).status == PS.WITHDRAWN
        and r.hold_expires_at is None
        for x in pw
    )
    pe = cg.propose_patch_group(po, tx_db, specs, now=NOW)
    with pytest.raises(PatchValidationFailed):
        cg.propose_patch(po, tx_db, g1.id, _p(ea, w1.id, 20), now=NOW)
    assert (
        cg.expire_patches(
            tx_db, org_id=env.oid, now=NOW + cg.HOLD_DURATION + timedelta(seconds=1)
        )
        == 2
    )
    assert all(
        (r := tx_db.get_one(CP, x.id)).status == PS.FAILED
        and r.fail_reason == "expired"
        for x in pe
    )
    env2 = _Env(tx_db, "B26Multi", "direct_consent")
    uo2, _, po2 = env2.emp("Own2", env2.da)
    ua2, ea2, _ = env2.emp("Emp2", env2.da)
    env2.week(ea2, 10, ua2)
    (o2g1, o2w1), (o2g2, o2w2) = env2.gw(uo2), env2.gw(uo2)
    p2 = cg.propose_patch_group(
        po2,
        tx_db,
        [
            cg.PatchGroupMemberSpec(goal_id=o2g1.id, patch=_p(ea2, o2w1.id, 20)),
            cg.PatchGroupMemberSpec(goal_id=o2g2.id, patch=_p(ea2, o2w2.id, 20)),
        ],
        now=NOW,
    )
    assert (
        cg.expire_patches(tx_db, now=NOW + cg.HOLD_DURATION + timedelta(seconds=1)) >= 2
    )
    assert all(tx_db.get_one(CP, x.id).status == PS.FAILED for x in p2)
    assert (
        cg.propose_patch(
            po,
            tx_db,
            g1.id,
            _p(ea, w1.id, 20),
            now=NOW + cg.HOLD_DURATION + timedelta(seconds=2),
        ).status
        == PS.PENDING
    )


def test_b2_concurrent_reverse_order_decide_no_deadlock(db: Session) -> None:
    bind = db.get_bind()
    with _Env(db, "B2Race", "direct_consent") as env:
        uo, _, po = env.emp("Own", env.da)
        ua, ea, pa = env.emp("EmpA", env.da)
        ub, eb, pb = env.emp("EmpB", env.db_)
        (env.week(ea, 10, ua), env.week(eb, 10, ub))
        (ga, wa), (gb, wb) = env.gw(uo), env.gw(uo)
        prs = cg.propose_patch_group(
            po,
            db,
            [
                cg.PatchGroupMemberSpec(goal_id=ga.id, patch=_p(ea, wa.id, 30)),
                cg.PatchGroupMemberSpec(goal_id=gb.id, patch=_p(eb, wb.id, 30)),
            ],
            now=NOW,
        )
        p0_id, p1_id, bar = prs[0].id, prs[1].id, Barrier(2)
        db.commit()

        def act(actor: Principal, pid: UUID) -> str:
            with Session(bind) as s:
                bar.wait(timeout=10)
                st = _dp(actor, s, pid).status.value
                s.commit()
                return str(st)

        assert _race(lambda: act(pa, p0_id), lambda: act(pb, p1_id)) == [
            "committed",
            "pending",
        ]
        db.expire_all()
        sts = [db.get_one(CP, i).status for i in (p0_id, p1_id)]
        assert (
            sts == [PS.COMMITTED, PS.COMMITTED] and len(_q(db, CC, org_id=env.oid)) == 2
        )


@pytest.mark.parametrize("pct", [30, 40])
def test_b2_member_local_ids(tx_db: Session, pct: int) -> None:
    env = _Env(tx_db, f"B2Loc{pct}", "direct_consent")
    uid, _, owner = env.emp("Owner", env.da)
    u_emp, ee, _ = env.emp("Emp", env.da)
    env.week(ee, 0, u_emp)
    specs = []
    for _ in range(2):
        g, _ = env.gw(uid)
        ops = (
            sc.AddWork(WN("draft-work", str(g.id), "W", "D", W1, W1_END)),
            sc.UpsertCommitment(CE("tmp-c1", str(ee), "draft-work", pct, W1, W1_END)),
        )
        specs.append(cg.PatchGroupMemberSpec(goal_id=g.id, patch=GP(ops)))
    pv, _, _, _ = cg.preview_patch_group_with_impact(
        owner, tx_db, specs, is_authorized_global_planner=True, now=NOW
    )
    assert pv.is_feasible == (2 * pct <= 70)
    if pct == 40:
        with pytest.raises(PatchValidationFailed):
            cg.propose_patch_group(owner, tx_db, specs, now=NOW)
    else:
        assert len(cg.propose_patch_group(owner, tx_db, specs, now=NOW)) == 2


def test_b2_stale_member_conflict(tx_db: Session) -> None:
    env = _Env(tx_db, "B2Rev", "direct_consent")
    uid, _, po = env.emp("Owner", env.da)
    u_emp, ee, pe = env.emp("Emp", env.da)
    env.week(ee, 0, u_emp)
    (ga, wa), (gb, wb) = env.gw(uid), env.gw(uid)
    c = env.mk(
        CC,
        id=u(),
        goal_id=ga.id,
        work_id=wa.id,
        employee_id=ee,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )

    def change(n: int) -> GP:
        return GP(
            (sc.UpsertCommitment(CE(str(c.id), str(ee), str(wa.id), n, W1, W1_END)),)
        )

    prs = cg.propose_patch_group(
        po,
        tx_db,
        [
            cg.PatchGroupMemberSpec(goal_id=ga.id, patch=change(30)),
            cg.PatchGroupMemberSpec(goal_id=gb.id, patch=_p(ee, wb.id, 10)),
        ],
        now=NOW,
    )
    _dp(pe, tx_db, prs[1].id)
    other = _pp(po, tx_db, ga.id, change(20))
    assert _dp(pe, tx_db, other.id).status == PS.COMMITTED
    with pytest.raises(PatchFailed) as ei:
        _dp(pe, tx_db, prs[0].id)
    assert ei.value.status_code == 409 and ei.value.fail_reason == "revision_conflict"
    assert all(
        (r := tx_db.get_one(CP, x.id)).status == PS.FAILED
        and r.fail_reason == "revision_conflict"
        for x in prs
    )
    tx_db.refresh(c)
    assert c.allocation_percent == 20


@pytest.mark.parametrize("op", ["decide", "withdraw"])
def test_b2_concurrent_expire_and_decide_withdraw(db: Session, op: str) -> None:
    bind = db.get_bind()
    with _Env(db, f"B2Exp{op[:3]}", "direct_consent") as env:
        uo, _, po = env.emp("Own", env.da)
        ua, ea, pa = env.emp("EmpA", env.da)
        env.week(ea, 10, ua)
        (ga, wa), (gb, wb) = env.gw(uo), env.gw(uo)
        prs = cg.propose_patch_group(
            po,
            db,
            [
                cg.PatchGroupMemberSpec(goal_id=ga.id, patch=_p(ea, wa.id, 20)),
                cg.PatchGroupMemberSpec(goal_id=gb.id, patch=_p(ea, wb.id, 20)),
            ],
            now=NOW,
        )
        p0_id, p1_id, bar, exp_t = (
            prs[0].id,
            prs[1].id,
            Barrier(2),
            NOW + cg.HOLD_DURATION + timedelta(seconds=1),
        )
        db.commit()

        def r_exp() -> str:
            with Session(bind) as s:
                bar.wait(timeout=10)
                n = cg.expire_patches(s, org_id=env.oid, now=exp_t)
                s.commit()
                return f"exp:{n}"

        def r_op() -> str:
            with Session(bind) as s:
                bar.wait(timeout=10)
                try:
                    _dp(
                        pa, s, p0_id, now=exp_t
                    ) if op == "decide" else cg.withdraw_patch(po, s, p0_id, now=exp_t)
                except PatchFailed:
                    s.commit()
                    return "expired"
                except PatchConflict:
                    s.rollback()
                    return "conflict"
                return "unexpected"

        assert _race(r_exp, r_op) in (["conflict", "exp:2"], ["exp:0", "expired"])
        db.expire_all()
        assert all(
            (r := db.get_one(CP, i)).status == PS.FAILED and r.fail_reason == "expired"
            for i in (p0_id, p1_id)
        )
        assert not _q(db, CC, org_id=env.oid)


def test_nere1911_draft_goal_uuid_salt_roundtrip_single_and_isomorphic_group(
    tx_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NERE-1911: deterministic draft goal UUIDs across preview/propose/query/decide/commit."""
    env = _Env(tx_db, "N1911Salt", "direct_consent")
    _, _, po = env.emp("Own", env.da)
    cs = _q(tx_db, cap.CapacitySetting, org_id=env.oid)[0]
    cs.enabled = True
    tx_db.add(cs)
    ua, ea, pa = env.emp("EmpA", env.da)
    ub, eb, pb = env.emp("EmpB", env.db_)
    (env.week(ea, 10, ua), env.week(eb, 10, ub))
    ng = cg.NewGoalDraftInput(
        title="同构草稿目标",
        description="desc",
        target_start=W1,
        target_end=W1_END,
        priority=1,
    )

    def mk_patch(emp_id: UUID, w_tmp: str, c_tmp: str) -> GP:
        return GP(
            (
                sc.AddWork(WN(w_tmp, str(u()), "W", "D", W1, W1_END)),
                sc.UpsertCommitment(CE(c_tmp, str(emp_id), w_tmp, 20, W1, W1_END)),
            )
        )

    seen: list[tuple[UUID, ...]] = []
    original = cg._load_graph_multi

    def observe(*args: Any, **kwargs: Any) -> Any:
        if ngs := kwargs.get("ngs"):
            seen.append(tuple(gid for gid, _ in ngs))
        return original(*args, **kwargs)

    monkeypatch.setattr(cg, "_load_graph_multi", observe)

    # 1. Single patch: preview -> propose -> query -> decide -> commit all use salt=None
    s_pt = mk_patch(eb, "ws-1", "cs-1")
    s_pv = cg.preview_patch(po, tx_db, None, s_pt, new_goal=ng, now=NOW)
    expected_single = cg._draft_goal_uuid(env.oid, ng, salt=None)
    assert s_pv.goal_id == expected_single
    assert seen == [(expected_single,)]
    seen.clear()
    s_pr = cg.propose_patch(po, tx_db, None, s_pt, new_goal=ng, now=NOW)
    assert cg.decode_patch(s_pr.ops).ops[0].work.goal_id == str(expected_single)  # type: ignore[union-attr]
    assert seen == [(expected_single,), (expected_single,)]
    seen.clear()
    s_detail = queries.get_patch_detail(pb, tx_db, s_pr.id, now=NOW)
    assert s_detail.my_pending_roles == (cm.ApprovalRole.SELF_CONSENT,)
    # NERE-2711: get_patch_detail also previews load_impact for goal_id=None patches,
    # adding one more _load_graph_multi(ngs=...) call -- still deterministic (same salt).
    assert seen == [(expected_single,), (expected_single,)]
    seen.clear()
    # Deterministic clock boundary around 72h hold TTL (HOLD_DURATION)
    assert queries.get_patch_detail(
        pb, tx_db, s_pr.id, now=NOW + cg.HOLD_DURATION - timedelta(seconds=1)
    ).my_pending_roles == (cm.ApprovalRole.SELF_CONSENT,)
    assert seen == [(expected_single,), (expected_single,)]
    seen.clear()
    for expired_now in (NOW + cg.HOLD_DURATION, NOW + timedelta(hours=73)):
        assert (
            queries.get_patch_detail(
                pb, tx_db, s_pr.id, now=expired_now
            ).my_pending_roles
            == ()
        )
        # Still status=PENDING (not yet expired by the worker): required_approvals
        # and load_impact stay populated for the still-genuinely-pending patch.
        assert seen == [(expected_single,), (expected_single,)]
        seen.clear()
    _dp(pb, tx_db, s_pr.id)
    assert tx_db.get_one(CP, s_pr.id).status == PS.COMMITTED
    # approval state + live graph + NERE-2750 external goal-owner gate preview
    assert seen == [(expected_single,)] * 3
    seen.clear()

    # 2. Group patch with 2 isomorphic NewGoalDraftInput members: distinct non-colliding salts
    specs = [
        cg.PatchGroupMemberSpec(patch=mk_patch(ea, "wg-0", "cg-0"), new_goal=ng),
        cg.PatchGroupMemberSpec(patch=mk_patch(eb, "wg-1", "cg-1"), new_goal=ng),
    ]
    g_pv, _, _, _ = cg.preview_patch_group_with_impact(po, tx_db, specs, now=NOW)
    g0_exp = cg._draft_goal_uuid(env.oid, ng, salt="grp:0")
    g1_exp = cg._draft_goal_uuid(env.oid, ng, salt="grp:1")
    assert g0_exp != g1_exp and g0_exp != expected_single and g1_exp != expected_single
    assert [m.goal_id for m in g_pv.members] == [g0_exp, g1_exp]
    assert seen == [(g0_exp, g1_exp)]
    seen.clear()

    g_prs = cg.propose_patch_group(po, tx_db, specs, now=NOW)
    assert cg.decode_patch(g_prs[0].ops).ops[0].work.goal_id == str(g0_exp)  # type: ignore[union-attr]
    assert cg.decode_patch(g_prs[1].ops).ops[0].work.goal_id == str(g1_exp)  # type: ignore[union-attr]
    assert seen == [(g0_exp, g1_exp), (g0_exp, g1_exp)]
    seen.clear()

    # Query pending roles, reverse-order decide, and explicit _approval_state consistency
    assert queries.get_patch_detail(
        pa, tx_db, g_prs[0].id, now=NOW
    ).my_pending_roles == (cm.ApprovalRole.SELF_CONSENT,)
    assert seen == [(g0_exp,), (g0_exp, g1_exp)]
    seen.clear()
    assert (
        queries.get_patch_detail(
            pa, tx_db, g_prs[0].id, now=NOW + timedelta(hours=73)
        ).my_pending_roles
        == ()
    )
    assert seen == [(g0_exp,), (g0_exp, g1_exp)]
    seen.clear()
    assert queries.get_patch_detail(
        pb, tx_db, g_prs[1].id, now=NOW
    ).my_pending_roles == (cm.ApprovalRole.SELF_CONSENT,)
    assert seen == [(g1_exp,), (g0_exp, g1_exp)]
    seen.clear()
    # Decide member 1 first, then member 0 to commit
    _dp(pb, tx_db, g_prs[1].id)
    assert tx_db.get_one(CP, g_prs[1].id).status == PS.PENDING
    assert seen == [(g1_exp,), (g0_exp,)]
    seen.clear()
    _dp(pa, tx_db, g_prs[0].id)
    assert seen == [(g0_exp,), (g1_exp,), (g0_exp, g1_exp), (g0_exp, g1_exp)]
    seen.clear()
    assert all(tx_db.get_one(CP, r.id).status == PS.COMMITTED for r in g_prs)
    g0_real, g1_real = (
        tx_db.get_one(CP, g_prs[0].id).goal_id,
        tx_db.get_one(CP, g_prs[1].id).goal_id,
    )
    assert g0_real is not None and g1_real is not None and g0_real != g1_real

    # 3. Also verify explicit commit_patch path on isomorphic group
    g_prs2 = cg.propose_patch_group(po, tx_db, specs, now=NOW + timedelta(seconds=5))
    assert seen == [(g0_exp, g1_exp), (g0_exp, g1_exp)]
    seen.clear()
    assert (
        cg._approval_state(
            tx_db, env.oid, None, g_prs2[0], cg.decode_patch(g_prs2[0].ops), NOW
        )[1]
        .required_approvals[0]
        .subject_employee_id
        == ea
    )
    assert seen == [(g0_exp,)]
    seen.clear()
    assert (
        cg._approval_state(
            tx_db, env.oid, None, g_prs2[1], cg.decode_patch(g_prs2[1].ops), NOW
        )[1]
        .required_approvals[0]
        .subject_employee_id
        == eb
    )
    assert seen == [(g1_exp,)]
    seen.clear()
    _dp(pb, tx_db, g_prs2[1].id)
    assert seen == [(g1_exp,), (g0_exp,)]
    seen.clear()
    with pytest.raises(PatchConflict):
        cg.commit_patch(po, tx_db, g_prs2[0].id, now=NOW)
    assert seen == [(g0_exp,), (g1_exp,)]
    seen.clear()
    tx_db.add(
        cm.CollabPatchApproval(
            org_id=env.oid,
            patch_id=g_prs2[0].id,
            approver_user_id=ua,
            subject_employee_id=ea,
            approval_role=cm.ApprovalRole.SELF_CONSENT,
            decision=cm.ApprovalDecision.APPROVED,
            via="web",
        )
    )
    tx_db.flush()
    committed_p = cg.commit_patch(po, tx_db, g_prs2[0].id, now=NOW)
    assert committed_p.status == PS.COMMITTED
    assert seen == [(g0_exp,), (g1_exp,), (g0_exp, g1_exp), (g0_exp, g1_exp)]
    assert all(tx_db.get_one(CP, r.id).status == PS.COMMITTED for r in g_prs2)
    assert (
        tx_db.get_one(CP, g_prs2[0].id).goal_id
        != tx_db.get_one(CP, g_prs2[1].id).goal_id
    )


def test_nere2015_collab_patch_inbox_lifecycle_and_privacy(tx_db: Session) -> None:
    """NERE-2015: pending collab_patch inbox items, partial close, terminal close, and redaction."""
    env = _Env(tx_db, "N2015", "manager_routed")
    up, ep, pp = env.emp("Proposer", env.da)
    uo, _, po = env.emp("Owner", env.da)
    um, _, pm = env.emp("MgrB", env.db_, mgr=True)
    udel, _, pdel = env.emp("MgrB2", env.db_, mgr=True)
    ub, eb, pb = env.emp("EmpB", env.db_)
    env.week(eb, 10, ub)
    g, w = env.gw(uo)

    def _items(pid: UUID) -> list[InboxItem]:
        return list(
            tx_db.exec(
                select(InboxItem)
                .where(
                    InboxItem.org_id == env.oid,
                    InboxItem.kind == InboxKind.CAPACITY,
                    InboxItem.target_type == InboxTargetType.COLLAB_PATCH,
                    InboxItem.target_id == pid,
                )
                .order_by(InboxItem.recipient_user_id)  # type: ignore[arg-type]
            ).all()
        )

    # 1. Direct-commit zero-person patch creates zero inbox items.
    zp = _pp(
        po,
        tx_db,
        g.id,
        GP(ops=(sc.AddWork(WN(str(u()), str(g.id), "Z", "D", W1, W1_END)),)),
    )
    assert zp.status == PS.COMMITTED and _items(zp.id) == []

    # 2. Pending patch notifies all eligible approvers (excluding proposer), visible in pending_only.
    pr = _pp(pp, tx_db, g.id, _p(eb, w.id, 20))
    items = _items(pr.id)
    assert {i.recipient_user_id for i in items} == {uo, um, udel, ub}
    assert up not in {i.recipient_user_id for i in items}
    assert all(i.done_at is None and i.message and i.message_en for i in items)
    for actor in (pb, po, pm, pdel):
        box = my_inbox(actor, tx_db, pending_only=True)
        hit = next(x for x in box.data if x.target_id == pr.id)
        assert hit.target_type == InboxTargetType.COLLAB_PATCH and hit.goal_id == g.id
        assert box.pending_count >= 1
    assert not any(
        x.target_id == pr.id for x in my_inbox(pp, tx_db, pending_only=True).data
    )
    with use_locale("en"):
        en_hit = next(
            x
            for x in my_inbox(pb, tx_db, pending_only=True).data
            if x.target_id == pr.id
        )
        assert "awaiting your confirmation on the web" in en_hit.message

    # 3. Partial approval closes signed-off user (and co-managers for that role) immediately.
    _dp(pb, tx_db, pr.id)
    assert tx_db.get_one(CP, pr.id).status == PS.PENDING
    assert [i.recipient_user_id for i in _items(pr.id) if i.done_at is not None] == [ub]
    assert not any(
        x.target_id == pr.id for x in my_inbox(pb, tx_db, pending_only=True).data
    )
    assert any(
        x.target_id == pr.id for x in my_inbox(po, tx_db, pending_only=True).data
    )

    # Manager approval closes co-manager (pdel) too while leaving GOAL_OWNER open.
    _dp(pm, tx_db, pr.id)
    assert {i.recipient_user_id for i in _items(pr.id) if i.done_at is None} == {uo}
    assert not any(
        x.target_id == pr.id for x in my_inbox(pdel, tx_db, pending_only=True).data
    )

    # Rejection by owner closes remaining open inbox item without leaking reason.
    secret = "绝密拒绝理由_N2015"
    _dp(po, tx_db, pr.id, AD.REJECTED, secret)
    assert all(i.done_at is not None for i in _items(pr.id))
    assert all(secret not in (i.message + (i.message_en or "")) for i in _items(pr.id))

    # 4. Commit, withdraw, expire_patches, and _fail_if_expired_group all close open inbox items.
    p_com = _pp(pp, tx_db, g.id, _p(eb, w.id, 15))
    assert len(_items(p_com.id)) == 4
    _dp(pb, tx_db, p_com.id)
    _dp(pm, tx_db, p_com.id)
    _dp(po, tx_db, p_com.id)
    assert tx_db.get_one(CP, p_com.id).status == PS.COMMITTED
    assert all(i.done_at is not None for i in _items(p_com.id))

    ng = cg.NewGoalDraftInput(title="草稿", target_start=W1, target_end=W1_END)
    ng_pt = GP(
        ops=(
            sc.AddWork(WN("nw", "d", "W", "D", W1, W1_END)),
            _p(eb, "nw", 15).ops[0],
        )
    )
    p_wd = cg.propose_patch(po, tx_db, None, ng_pt, new_goal=ng, now=NOW)
    assert len(_items(p_wd.id)) == 3
    assert (
        next(
            x
            for x in my_inbox(pb, tx_db, pending_only=True).data
            if x.target_id == p_wd.id
        ).goal_id
        is None
    )
    cg.withdraw_patch(po, tx_db, p_wd.id, now=NOW)
    assert all(i.done_at is not None for i in _items(p_wd.id))

    p_exp = _pp(pp, tx_db, g.id, _p(eb, w.id, 15))
    assert cg.expire_patches(tx_db, org_id=env.oid, now=NOW + cg.HOLD_DURATION) == 1
    assert all(i.done_at is not None for i in _items(p_exp.id))

    p_exp2 = _pp(pp, tx_db, g.id, _p(eb, w.id, 15))
    with pytest.raises(PatchFailed):
        _dp(pb, tx_db, p_exp2.id, now=NOW + cg.HOLD_DURATION)
    assert all(i.done_at is not None for i in _items(p_exp2.id))
    assert ep and um and udel and pdel


def test_legacy_invite_requires_known_load_at_commit(db: Session) -> None:
    """Blocker #5: legacy propose_patch rejects hard_insufficient_data at commit unless published via canvas."""
    with _Env(db, "N2535_B5", "direct_consent") as env:
        uo, _, po = env.emp("Owner", env.da, adm=True)
        ub, eb, pb = env.emp("EmpB", env.db_)
        env.week(eb, 10, ub)
        g, w = env.gw(uo)
        pr = _pp(po, db, g.id, _p(eb, w.id, 15))
        db.exec(
            CWk.__table__.delete().where(CWk.org_id == env.oid, CWk.employee_id == eb)
        )  # type: ignore[attr-defined]
        db.commit()
        with pytest.raises(PatchFailed) as exc:
            _dp(pb, db, pr.id)
        assert "insufficient_data" in exc.value.codes
        db.commit()


def test_publish_goal_locks_all_employees_sorted_upfront(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocker #6: publish_goal vacate_one acquires employee FOR UPDATE locks in sorted order upfront."""
    with _Env(db, "N2535_B6", "direct_consent") as env:
        uo, _, po = env.emp("Owner", env.da, adm=True)
        db.exec(
            cap.CapacitySetting.__table__.update()
            .where(cap.CapacitySetting.org_id == env.oid)
            .values(enabled=True)
        )  # type: ignore[attr-defined]
        _, eb, _ = env.emp("EmpB", env.db_)
        _, ep, _ = env.emp("Peer", env.da)
        g = env.mk(
            CG,
            title="LockOrder",
            status=cm.GoalStatus.DRAFT,
            target_start=W1,
            target_end=W1_END,
            owner_user_id=uo,
        )
        env.mk(
            CW,
            goal_id=g.id,
            title="W1",
            window_start=W1,
            window_end=W1_END,
            draft_spec={"candidate_id": str(max(eb, ep))},
        )
        env.mk(
            CW,
            goal_id=g.id,
            title="W2",
            window_start=W1,
            window_end=W1_END,
            draft_spec={"candidate_id": str(min(eb, ep))},
        )
        db.commit()
        events: list[tuple[str, Any]] = []
        orig_lock, orig_prop = cg._lock_emps, cg.propose_patch
        monkeypatch.setattr(
            cg,
            "_lock_emps",
            lambda s, oid, eids: (
                events.append(("lock", sorted(eids, key=str))),
                orig_lock(s, oid, eids),
            )[1],
        )
        monkeypatch.setattr(
            queries.commit_gate,
            "propose_patch",
            lambda *a, **kw: (
                events.append(("propose", len(events))),
                orig_prop(*a, **kw),
            )[1],
        )
        out = queries.publish_goal(
            po, db, g.id, queries.PublishPlanInput(rejection_mode="vacate_one")
        )
        assert (
            len(out.patches) == 2
            and events[0] == ("lock", sorted([eb, ep], key=str))
            and events[1][0] == "propose"
        )
        db.commit()


@pytest.mark.parametrize(
    ("opct", "os_", "oe", "npct", "ns", "ne", "expected"),
    [
        (40, W1, W1_END, 20, W1, W1_END, True),
        (40, W1, W1_END, 40, W1, W1_END - timedelta(days=1), True),
        (40, W1, W1_END, 40, W1 + timedelta(days=1), W1_END, True),
        (40, W1, W1_END, 20, W1 + timedelta(days=1), W1_END - timedelta(days=1), True),
        (40, W1, W1_END, 40, W1, W1_END, False),
        (20, W1, W1_END, 40, W1, W1_END, False),
        (40, W1, W1_END, 60, W1 + timedelta(days=1), W1_END - timedelta(days=1), False),
        (40, W1, W1_END, 20, W1, W1_END + timedelta(days=1), False),
        (40, W1, W1_END, 20, W1 - timedelta(days=1), W1_END, False),
    ],
)
@pytest.mark.unit
def test_nere2536_commitment_reduction_invariant(
    opct: int, os_: date, oe: date, npct: int, ns: date, ne: date, expected: bool
) -> None:
    assert (
        cg.is_commitment_reduction_or_shortening(opct, os_, oe, npct, ns, ne)
        is expected
    )


def test_nere2536_c2_differential_updates_and_c3_feedback_append_only(
    tx_db: Session,
) -> None:
    from app.domains.capability.models import CapabilityDefinition as CD
    from app.domains.capability.models import CapabilitySchemaVersion as CSV
    from app.domains.capability.models import SchemaStatus
    from app.domains.change_request.assignment_feedback import FeedbackInput
    from app.domains.change_request.models import ProfileChangeRequest, RequestStatus
    from app.domains.collab import feedback as cf
    from app.domains.evidence.models import Evidence
    from app.domains.inbox.models import InboxItem
    from app.domains.profile.models import ProfileClaim, ProfileVersion

    env = _Env(tx_db, "N2536C2", "direct_consent")
    uo, _, po = env.emp("OwnMgr", env.da, mgr=True, adm=True)
    ua, ea, pa = env.emp("EmpA", env.da)
    ub, eb, pb = env.emp("EmpB", env.db_)
    uc, ec, _ = env.emp("EmpC", env.da)
    for ex, wk, ux in [(ea, 0, ua), (eb, 40, ub), (ec, 0, uc)]:
        env.week(ex, wk, ux)
    _q(tx_db, cap.CapacitySetting, org_id=env.oid)[0].enabled = True
    g, w1 = env.gw(uo)
    g.status = cm.GoalStatus.ACTIVE
    tx_db.flush()
    w2 = env.mk(CW, goal_id=g.id, title="Unrelated", window_start=W1, window_end=W1_END)

    def cmk(wk: Any, eid: UUID, p: int, s: date = W1, e: date = W1_END) -> Any:
        return env.mk(
            CC,
            goal_id=g.id,
            work_id=wk.id,
            employee_id=eid,
            allocation_percent=p,
            start_date=s,
            end_date=e,
        )

    ca = cmk(w1, ea, 40)
    cmk(w2, ec, 20)
    ap = cg.apply_active_plan_changes

    # 1) C2 shrink (40% -> 20%): direct effect, zero CollabPatch, notify EmpA only
    cu1 = {"commitment_id": str(ca.id), "allocation_percent": 20}
    _, ps_shrink, not_u = ap(po, tx_db, g.id, {"commitment_updates": [cu1]}, now=NOW)
    tx_db.refresh(ca)
    assert ps_shrink == [] and ca.allocation_percent == 20 and not_u == [ua]
    assert not _q(tx_db, CP, goal_id=g.id)
    assert len(_q(tx_db, InboxItem, recipient_user_id=ua)) == 1
    assert not _q(tx_db, InboxItem, recipient_user_id=uc)

    # 2) C2 combo (shorten window + raise effort 20% -> 40%): MUST create pending patch
    e_m1 = (W1_END - timedelta(days=1)).isoformat()
    cu2 = {"commitment_id": str(ca.id), "allocation_percent": 40, "end_date": e_m1}
    ps_combo = ap(po, tx_db, g.id, {"commitment_updates": [cu2]}, now=NOW)[1]
    assert len(ps_combo) == 1 and ps_combo[0].status == PS.PENDING
    tx_db.refresh(ca)
    assert ca.allocation_percent == 20 and not _q(
        tx_db, InboxItem, recipient_user_id=uc
    )
    _dp(pa, tx_db, ps_combo[0].id)
    tx_db.refresh(ca)
    assert ca.allocation_percent == 40

    # 3) C2 add collaborator (>100% hard blocked; valid add requires consent)
    def ac_fn(eid: UUID, p: int, wk: Any = w1) -> dict[str, Any]:
        return {
            "add_commitments": [
                {
                    "work_id": str(wk.id),
                    "employee_id": str(eid),
                    "allocation_percent": p,
                }
            ]
        }

    with pytest.raises(PatchValidationFailed) as ov_exc:
        ap(po, tx_db, g.id, ac_fn(eb, 80), now=NOW)
    assert ov_exc.value.status_code == 409 and "over_capacity" in ov_exc.value.codes
    _, ps_add, add_not = ap(po, tx_db, g.id, ac_fn(eb, 20), now=NOW)
    assert len(ps_add) == 1 and ps_add[0].status == PS.PENDING and add_not == [ua]
    assert not _q(tx_db, InboxItem, recipient_user_id=uc)
    with pytest.raises(policy.SelfApprovalForbidden):
        _dp(po, tx_db, ps_add[0].id)
    _dp(pb, tx_db, ps_add[0].id)

    # 4) C2 authz & cross-tenant isolation
    with pytest.raises(policy.CollabForbidden):
        ap(pa, tx_db, g.id, {"commitment_updates": []}, now=NOW)
    other_p = Principal(ActorKind.USER, u(), uo, ea, True, frozenset())
    with pytest.raises(cg.CollabNotFound):
        ap(other_p, tx_db, g.id, {"commitment_updates": []}, now=NOW)

    # 4b) Dependent stage+works shift (w_s -> w_d1 -> w_d2): single combined patch
    td = lambda d: timedelta(days=d)  # noqa: E731

    def sh(x: Any, a: date, b: date) -> dict[str, str]:
        return {
            "id": str(x.id),
            "window_start": a.isoformat(),
            "window_end": b.isoformat(),
        }

    def wmk(ttl: str, a: date, b: date, **kw: Any) -> Any:
        return env.mk(CW, goal_id=g.id, title=ttl, window_start=a, window_end=b, **kw)

    w_s = wmk("Stage2", W1, W1_END, is_stage=True)
    w_d1 = wmk("Dep1", W1, W1 + td(1), parent_work_id=w_s.id)
    w_d2 = wmk("Dep2", W1 + td(2), W1_END, parent_work_id=w_s.id)
    env.mk(
        cm.CollabRelation,
        goal_id=g.id,
        relation_kind=cm.RelationKind.WORK_DEPENDENCY,
        dependency_kind=cm.DependencyKind.FINISH_TO_START,
        source_work_id=w_d1.id,
        target_work_id=w_d2.id,
    )
    cmk(w_d1, ea, 10, W1, W1 + td(1))
    sh_body = {
        "target_end": (g.target_end + td(2)).isoformat(),
        "stage_updates": [sh(w_s, W1 + td(2), W1_END + td(2))],
        "work_updates": [
            sh(w_d1, W1 + td(2), W1 + td(3)),
            sh(w_d2, W1 + td(4), W1_END + td(2)),
        ],
    }
    ps_sh = ap(po, tx_db, g.id, sh_body, now=NOW)[1]
    assert len(ps_sh) == 1 and ps_sh[0].status == PS.PENDING
    for obj in (g, w_s, w_d1, w_d2):
        tx_db.refresh(obj)
    assert (w_s.window_start, w_d1.window_start, w_d2.window_start) == (
        W1,
        W1,
        W1 + td(2),
    )
    _dp(pa, tx_db, ps_sh[0].id, AD.REJECTED)
    for obj in (w_s, w_d1, w_d2):
        tx_db.refresh(obj)
    assert (w_s.window_start, w_d2.window_start) == (W1, W1 + td(2))

    # 4c) Direct add_works + cancel_commitment_ids + work_updates shrink/rename
    new_wid = u()
    c_w2 = _q(tx_db, CC, work_id=w2.id, status=cm.CommitmentStatus.ACTIVE)[0]
    add_w = {
        **sh(type("X", (), {"id": new_wid})(), W1, W1_END),
        "parent_work_id": str(w_s.id),
        "title": "NewTask",
    }
    wu = {**sh(w_d2, W1 + td(2), W1_END - td(1)), "title": "Dep2Renamed"}
    ap(
        po,
        tx_db,
        g.id,
        {
            "add_works": [add_w],
            "cancel_commitment_ids": [str(c_w2.id)],
            "work_updates": [wu],
        },
        now=NOW,
    )
    tx_db.refresh(c_w2)
    tx_db.refresh(w_d2)
    assert c_w2.status == cm.CommitmentStatus.CANCELLED and tx_db.get(CW, new_wid)
    assert w_d2.title == "Dep2Renamed" and w_d2.window_end == W1_END - td(1)

    # 5) C3: complete + feedback appends Evidence + creates PENDING_OWNER request
    sch = env.mk(CSV, version=1, status=SchemaStatus.ACTIVE)
    env.mk(
        CD,
        schema_version_id=sch.id,
        key="be",
        position=0,
        name="Backend",
        level_rubric={"levels": [{"key": "mid", "label": "Mid", "description": "d"}]},
    )
    pv0 = env.mk(
        ProfileVersion,
        subject_employee_id=ea,
        revision=1,
        schema_version_id=sch.id,
        snapshot={},
        published_at=NOW,
        published_by={"user_id": str(uo)},
    )
    ev0 = env.mk(
        Evidence,
        subject_employee_id=ea,
        kind="manager_review",
        source="seed",
        source_ref="s0",
        title="Existing",
        content={"comment": "old"},
        visibility="restricted",
        provenance={},
        content_hash="h0",
    )
    cf.complete_commitment(po, tx_db, ca.id)
    req_id = cf.submit_commitment_feedback(
        po,
        tx_db,
        ca.id,
        FeedbackInput(
            text="员工高效完成跨部门后端接口联调并按时交付验收。",
            capability_keys=["be"],
        ),
    )
    tx_db.refresh(ev0)
    assert ev0.content == {"comment": "old"} and ev0.status == "active"
    evs, pvs = (
        _q(tx_db, Evidence, subject_employee_id=ea),
        _q(tx_db, ProfileVersion, subject_employee_id=ea),
    )
    req = tx_db.get_one(ProfileChangeRequest, req_id)
    assert len(evs) == 2 and len(pvs) == 1 and pvs[0].id == pv0.id
    assert req.status == RequestStatus.PENDING_OWNER and pvs[0].snapshot == {}
    assert not _q(tx_db, ProfileClaim, subject_employee_id=ea)
    # 5) Blockers #3a/#3b/#4: disjoint shrink cancels w/ notice; explicit commitment_updates -> SELF_CONSENT; allow_elastic=False; hidden 422
    from fastapi import HTTPException

    w_b3 = env.mk(CW, goal_id=g.id, title="W3", window_start=W1, window_end=W1_END)
    c_d = env.mk(
        CC,
        goal_id=g.id,
        work_id=w1.id,
        employee_id=ea,
        allocation_percent=10,
        start_date=W1,
        end_date=W1 + timedelta(days=1),
    )
    m_p, ap = (
        Principal(ActorKind.USER, env.oid, uo, None, False, frozenset({env.da})),
        cg.apply_active_plan_changes,
    )
    dis = {"work_updates": [sh(w1, W1 + td(4), W1_END)]}
    _, ps_d, dis_notified = ap(m_p, tx_db, g.id, dis, now=NOW)
    tx_db.refresh(c_d)
    assert (
        not ps_d
        and ua in dis_notified
        and c_d.status == cm.CommitmentStatus.CANCELLED
        and (c_d.start_date, c_d.end_date) == (W1, W1 + timedelta(days=1))
    )
    c_m = cmk(w_b3, ea, 10, W1, W1 + td(1))
    cu_dis = {
        "commitment_updates": [
            {
                "commitment_id": str(c_m.id),
                "start_date": (W1 + td(4)).isoformat(),
                "end_date": W1_END.isoformat(),
            }
        ]
    }
    ps_cu = ap(m_p, tx_db, g.id, cu_dis, now=NOW)[1]
    tx_db.refresh(c_m)
    assert (
        len(ps_cu) == 1
        and ps_cu[0].status == PS.PENDING
        and c_m.status == cm.CommitmentStatus.ACTIVE
        and c_m.start_date == W1
    )
    _dp(pa, tx_db, ps_cu[0].id, AD.REJECTED)
    tx_db.refresh(c_m)
    assert c_m.status == cm.CommitmentStatus.ACTIVE and c_m.start_date == W1
    ov = ac_fn(ea, 70, w_b3)
    with pytest.raises(PatchValidationFailed) as re_:
        ap(m_p, tx_db, g.id, ov, now=NOW)
    assert "over_regular_cap" in re_.value.codes
    assert len(ap(m_p, tx_db, g.id, ov, allow_elastic=True, now=NOW)[1]) == 1
    with pytest.raises(HTTPException) as ve:
        ap(m_p, tx_db, g.id, ac_fn(eb, 10, w_b3), now=NOW)
    assert ve.value.status_code == 422


def _b_env(db: Session, tag: str) -> Any:
    env = _Env(db, tag, "direct_consent")
    uo, _, po = env.emp("OwnMgr", env.da, mgr=True, adm=True)
    emps = [
        env.emp("EmpA", env.da),
        env.emp("Alice", env.db_),
        env.emp("Carol", env.db_),
    ]
    for ux, ex, _ in emps:
        env.week(ex, 0, ux)
        env.week(ex, 0, ux, W1 + timedelta(days=7))
    _q(db, cap.CapacitySetting, org_id=env.oid)[0].enabled = True
    g, w1 = env.gw(uo)
    g.status = cm.GoalStatus.ACTIVE
    db.flush()
    return env, po, g, w1, emps


def test_active_extension_preserves_start_and_applies_both_changes(
    tx_db: Session,
) -> None:
    """Blocker #1: extend end + raise effort keeps start & commits atomically."""
    env, po, g, w1, emps = _b_env(tx_db, "N2536B1")
    _, ea, pa = emps[0]
    ne = w1.window_end + timedelta(days=3)
    c1 = env.mk(
        CC,
        goal_id=g.id,
        work_id=w1.id,
        employee_id=ea,
        allocation_percent=40,
        start_date=W1,
        end_date=w1.window_end,
    )
    body = {
        "target_end": ne.isoformat(),
        "work_updates": [{"id": str(w1.id), "window_end": ne.isoformat()}],
        "commitment_updates": [
            {
                "commitment_id": str(c1.id),
                "end_date": ne.isoformat(),
                "allocation_percent": 60,
            }
        ],
    }
    ps = cg.apply_active_plan_changes(po, tx_db, g.id, body, now=NOW)[1]
    _dp(pa, tx_db, ps[0].id)
    for o in (g, w1, c1):
        tx_db.refresh(o)
    assert (w1.window_start, w1.window_end, g.target_end) == (W1, ne, ne)
    assert (c1.start_date, c1.allocation_percent, c1.end_date) == (W1, 60, ne)


def test_active_replacement_rejection_keeps_current_assignment(tx_db: Session) -> None:
    """Blocker #2: swap cancel+add stays atomic; reject keeps ACTIVE, commit cancels & notifies."""
    from app.domains.inbox.models import InboxItem

    env, po, g, w1, emps = _b_env(tx_db, "N2536B2")
    (ua, ea, _), (_, eb, pb), (_, ec, pc) = emps
    c_old = env.mk(
        CC,
        goal_id=g.id,
        work_id=w1.id,
        employee_id=ea,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )

    def swp(eid: UUID) -> dict[str, Any]:
        ac = {"work_id": str(w1.id), "employee_id": str(eid), "allocation_percent": 40}
        return {"cancel_commitment_ids": [str(c_old.id)], "add_commitments": [ac]}

    _, ps_r, nu = cg.apply_active_plan_changes(po, tx_db, g.id, swp(eb), now=NOW)
    assert ua not in nu and not _q(tx_db, InboxItem, recipient_user_id=ua)
    _dp(pb, tx_db, ps_r[0].id, AD.REJECTED)
    tx_db.refresh(c_old)
    assert c_old.status == cm.CommitmentStatus.ACTIVE
    ps_k = cg.apply_active_plan_changes(po, tx_db, g.id, swp(ec), now=NOW)[1]
    assert not _q(tx_db, InboxItem, recipient_user_id=ua)
    _dp(pc, tx_db, ps_k[0].id, AD.APPROVED)
    tx_db.refresh(c_old)
    assert c_old.status == cm.CommitmentStatus.CANCELLED
    assert len(_q(tx_db, InboxItem, recipient_user_id=ua)) == 1


def test_two_replacements_keep_the_assignment_whose_successor_declines(
    tx_db: Session,
) -> None:
    """Commit 5 #1 & #5: 1-to-1 binding keeps B active when D declines; patch_meta strips internal keys."""
    from app.domains.collab import queries as cq

    env, po, g, w, people = _b_env(tx_db, "N2536TwoSwaps")
    (_, ea, _), (_, eb, _), (_, ec, pc) = people
    ud, ed, pd = env.emp("D", env.da)
    env.week(ed, 0, ud)
    old = [
        env.mk(
            CC,
            goal_id=g.id,
            work_id=w.id,
            employee_id=eid,
            allocation_percent=20,
            start_date=W1,
            end_date=W1_END,
        )
        for eid in (ea, eb)
    ]
    _, patches, _ = cg.apply_active_plan_changes(
        po,
        tx_db,
        g.id,
        {
            "cancel_commitment_ids": [str(c.id) for c in old],
            "add_commitments": [
                {
                    "work_id": str(w.id),
                    "employee_id": str(eid),
                    "allocation_percent": 20,
                }
                for eid in (ec, ed)
            ],
        },
        now=NOW,
    )
    # Commit 5 #5: verify internal cancel_commitments/work_windows/goal_target_end stripped even for proposer.
    for viewer in (po, pc):
        for p_out in cq.list_patches(viewer, tx_db, goal_id=g.id):
            for op in p_out.ops:
                if op.get("op") == "patch_meta":
                    assert not (
                        {
                            "cancel_commitments",
                            "expected_commitments",
                            "work_windows",
                            "goal_target_end",
                        }
                        & set(op)
                    )
    _dp(pc, tx_db, patches[0].id)
    _dp(pd, tx_db, patches[-1].id, AD.REJECTED)
    tx_db.refresh(old[0])
    tx_db.refresh(old[1])
    assert old[0].status == cm.CommitmentStatus.CANCELLED
    assert old[1].status == cm.CommitmentStatus.ACTIVE


def test_pending_extension_preserves_later_committed_goal_end(tx_db: Session) -> None:
    """Commit 5 #2: approving older pending extension must never shrink later goal.target_end."""
    env, po, g, w, people = _b_env(tx_db, "N2536PendingEnd")
    _, eid, employee = people[0]
    env.mk(
        CC,
        goal_id=g.id,
        work_id=w.id,
        employee_id=eid,
        allocation_percent=20,
        start_date=W1,
        end_date=W1_END,
    )
    old_proposal_end = W1_END + timedelta(days=2)
    later_end = W1_END + timedelta(days=5)
    _, [pending], _ = cg.apply_active_plan_changes(
        po,
        tx_db,
        g.id,
        {
            "target_end": old_proposal_end.isoformat(),
            "work_updates": [
                {"id": str(w.id), "window_end": old_proposal_end.isoformat()}
            ],
        },
        now=NOW,
    )
    assert pending.status == PS.PENDING
    cg.apply_active_plan_changes(
        po, tx_db, g.id, {"target_end": later_end.isoformat()}, now=NOW
    )
    try:
        _dp(employee, tx_db, pending.id)
    except cg.PatchConflict:
        pass
    tx_db.refresh(g)
    assert g.target_end == later_end


def test_adding_helper_does_not_remove_assignee_waiting_for_replacement(
    tx_db: Session,
) -> None:
    """Commit 6 #1: add_only never steals replacement cancel; cross-work cancel stays immediate."""
    from app.domains.bot import plan_tools as pt
    from app.domains.collab import queries as cq

    env, po, g, w, emps = _b_env(tx_db, "N2536R3A")
    (_, ea, _), (_, ec, pc), (_, ed, pd) = emps
    a = env.mk(
        CC,
        goal_id=g.id,
        work_id=w.id,
        employee_id=ea,
        allocation_percent=30,
        start_date=W1,
        end_date=W1_END,
    )
    detail = cq.get_goal_detail(po, tx_db, g.id, plan_scope=True)
    cards: list[Any] = []
    res = pt._propose_active_plan_changes(
        tx_db,
        po,
        detail,
        pt.ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=g.id,
            summary="add+replace",
            upsert_works=[
                pt.PlanWorkChangeInput(
                    id=w.id,
                    add_assignee=True,
                    candidate_id=ec,
                    allocation_percent=30,
                ),
                pt.PlanWorkChangeInput(
                    id=w.id,
                    replace_employee_id=ea,
                    candidate_id=ed,
                    allocation_percent=30,
                ),
            ],
        ),
        cards,
        None,
    )
    assert isinstance(res, dict) and res.get("card_id") and len(cards) == 1
    payload = cast(dict[str, Any], cards[0]._plan_patch_payload)
    ps_ar = cg.apply_active_plan_changes(
        po, tx_db, g.id, payload["active_ops"], now=NOW
    )[1]
    by_eid = {
        next(
            op["commitment"]["person_id"]
            for op in p.ops
            if op.get("op") == "upsert_commitment"
        ): p.id
        for p in ps_ar
    }
    _dp(pc, tx_db, by_eid[str(ec)], AD.APPROVED)
    tx_db.refresh(a)
    assert a.status == cm.CommitmentStatus.ACTIVE
    _dp(pd, tx_db, by_eid[str(ed)], AD.REJECTED)
    tx_db.refresh(a)
    assert a.status == cm.CommitmentStatus.ACTIVE
    w2 = env.mk(CW, goal_id=g.id, title="W2", window_start=W1, window_end=W1_END)
    ps_cross = cg.apply_active_plan_changes(
        po,
        tx_db,
        g.id,
        {
            "cancel_commitment_ids": [str(a.id)],
            "add_commitments": [
                {
                    "work_id": str(w2.id),
                    "employee_id": str(ed),
                    "allocation_percent": 30,
                    "add_only": True,
                }
            ],
        },
        now=NOW,
    )[1]
    tx_db.refresh(a)
    assert a.status == cm.CommitmentStatus.CANCELLED
    assert not any(
        isinstance(op, dict)
        and op.get("op") == "patch_meta"
        and op.get("cancel_commitments")
        for p in ps_cross
        for op in p.ops
    )


def test_older_approval_preserves_newer_work_and_commitment_dates(
    tx_db: Session,
) -> None:
    """Commit 6 #2: fine-grained work/commitment CAS blocks older end date from overwriting newer."""
    env, po, g, w, emps = _b_env(tx_db, "N2536R3B")
    _, ea, emp_p = emps[0]
    c = env.mk(
        CC,
        goal_id=g.id,
        work_id=w.id,
        employee_id=ea,
        allocation_percent=30,
        start_date=W1,
        end_date=W1_END,
    )
    older_end = W1_END + timedelta(days=2)
    newer_end = W1_END + timedelta(days=5)

    def _prop(end: date) -> CP:
        return cg.apply_active_plan_changes(
            po,
            tx_db,
            g.id,
            {
                "target_end": end.isoformat(),
                "work_updates": [{"id": str(w.id), "window_end": end.isoformat()}],
                "commitment_updates": [
                    {"commitment_id": str(c.id), "end_date": end.isoformat()}
                ],
            },
            now=NOW,
        )[1][0]

    older, newer = _prop(older_end), _prop(newer_end)
    _dp(emp_p, tx_db, newer.id, AD.APPROVED)
    with pytest.raises(cg.PatchConflict):
        _dp(emp_p, tx_db, older.id, AD.APPROVED)
    for row in (g, w, c):
        tx_db.refresh(row)
    assert (g.target_end, w.window_end, c.end_date) == (newer_end,) * 3


def test_pending_stage_shift_checks_unstaffed_work_window(tx_db: Session) -> None:
    """Commit 7 #1: ShiftWorkWindow checks original window CAS for stages and unstaffed works."""
    env, po, g, staffed, people = _b_env(tx_db, "N2536ShiftCas")
    _, eid, employee = people[0]
    t = timedelta
    g.target_end = W1_END + t(days=7)
    stage = env.mk(
        CW,
        goal_id=g.id,
        title="Stage",
        is_stage=True,
        window_start=W1,
        window_end=W1_END,
    )
    staffed.parent_work_id = stage.id
    vacant = env.mk(
        CW,
        goal_id=g.id,
        parent_work_id=stage.id,
        title="Vacant",
        window_start=W1,
        window_end=W1_END,
    )
    env.mk(
        CC,
        goal_id=g.id,
        work_id=staffed.id,
        employee_id=eid,
        allocation_percent=20,
        start_date=W1,
        end_date=W1_END,
    )

    def window(row: cm.CollabWork, days: int) -> dict[str, str]:
        return {
            "id": str(row.id),
            "window_start": str(W1 + t(days=days)),
            "window_end": str(W1_END + t(days=days)),
        }

    _, [pending], _ = cg.apply_active_plan_changes(
        po,
        tx_db,
        g.id,
        {
            "stage_updates": [window(stage, 2)],
            "work_updates": [window(staffed, 2), window(vacant, 2)],
        },
        now=NOW,
    )
    cg.apply_active_plan_changes(
        po, tx_db, g.id, {"work_updates": [window(vacant, 1)]}, now=NOW
    )
    with pytest.raises(cg.PatchConflict):
        _dp(employee, tx_db, pending.id)
    tx_db.refresh(vacant)
    assert (vacant.window_start, vacant.window_end) == (
        W1 + t(days=1),
        W1_END + t(days=1),
    )


def test_active_plan_boundary_validation_and_explicit_expansion(
    tx_db: Session,
) -> None:
    """NERE-2622 CB1: direct & deferred branches reject out-of-bounds without explicit expand; support explicit target_start."""
    from fastapi import HTTPException

    env, po, g, staffed, people = _b_env(tx_db, "N2622CB1Bounds")
    _, eid, emp_p = people[0]
    t = timedelta
    st = env.mk(
        CW, goal_id=g.id, title="S1", is_stage=True, window_start=W1, window_end=W1_END
    )
    staffed.parent_work_id = st.id
    unstaffed = env.mk(
        CW,
        goal_id=g.id,
        parent_work_id=st.id,
        title="Unstaffed",
        window_start=W1,
        window_end=W1_END,
    )
    env.mk(
        CC,
        goal_id=g.id,
        work_id=staffed.id,
        employee_id=eid,
        allocation_percent=20,
        start_date=W1,
        end_date=W1_END,
    )
    tx_db.flush()

    def win_up(row: Any, s: date, e: date) -> dict[str, str]:
        return {
            "id": str(row.id),
            "window_start": s.isoformat(),
            "window_end": e.isoformat(),
        }

    for bad_w, bad_ws, bad_we in (
        (unstaffed, W1 - t(days=7), W1_END - t(days=7)),
        (unstaffed, W1, W1_END + t(days=3)),
        (staffed, W1, W1_END + t(days=3)),
    ):
        with pytest.raises(HTTPException) as exc:
            cg.apply_active_plan_changes(
                po,
                tx_db,
                g.id,
                {"work_updates": [win_up(bad_w, bad_ws, bad_we)]},
                now=NOW,
            )
        assert exc.value.status_code == 422
    tx_db.refresh(unstaffed)
    assert (unstaffed.window_start, unstaffed.window_end) == (W1, W1_END)

    early_s, early_e = W1 - t(days=2), W1_END - t(days=2)
    early_body = {
        "target_start": early_s.isoformat(),
        "extend_project_dates": True,
        "stage_updates": [win_up(st, early_s, W1_END)],
        "work_updates": [win_up(staffed, early_s, early_e)],
    }
    _, [patch_early], _ = cg.apply_active_plan_changes(
        po, tx_db, g.id, early_body, now=NOW
    )
    _dp(emp_p, tx_db, patch_early.id, AD.APPROVED)
    for row in (g, st, staffed):
        tx_db.refresh(row)
    assert (
        g.target_start,
        st.window_start,
        staffed.window_start,
        staffed.window_end,
    ) == (early_s, early_s, early_s, early_e)


def test_stage_shortening_does_not_move_disjoint_commitment(tx_db: Session) -> None:
    env, po, g, w, people = _b_env(tx_db, "N2622Disjoint")
    _, eid, _ = people[0]
    new_end = W1 + timedelta(days=2)
    st = env.mk(
        CW, goal_id=g.id, is_stage=True, title="S", window_start=W1, window_end=W1_END
    )
    w.parent_work_id = st.id
    w.window_start = W1 + timedelta(days=4)
    c = env.mk(
        CC,
        goal_id=g.id,
        work_id=w.id,
        employee_id=eid,
        allocation_percent=40,
        start_date=w.window_start,
        end_date=W1_END,
    )
    body = {
        "stage_updates": [{"id": str(st.id), "window_end": str(new_end)}],
        "work_updates": [
            {"id": str(w.id), "window_start": str(new_end), "window_end": str(new_end)}
        ],
    }
    _, pending, notified = cg.apply_active_plan_changes(po, tx_db, g.id, body, now=NOW)
    assert not pending and people[0][0] in notified
    assert c.status != cm.CommitmentStatus.ACTIVE


def test_added_work_respects_committed_window_while_extension_pending(
    tx_db: Session,
) -> None:
    env, po, g, w, people = _b_env(tx_db, "N2622PendingAdd")
    _, eid, emp_p = people[0]
    st = env.mk(
        CW, goal_id=g.id, is_stage=True, title="S", window_start=W1, window_end=W1_END
    )
    w.parent_work_id = st.id
    env.mk(
        CC,
        goal_id=g.id,
        work_id=w.id,
        employee_id=eid,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )
    extra, end = u(), W1_END + timedelta(days=2)
    ops = {
        "target_end": str(end),
        "stage_updates": [{"id": str(st.id), "window_end": str(end)}],
        "work_updates": [{"id": str(w.id), "window_end": str(end)}],
        "add_works": [
            {
                "id": str(extra),
                "parent_work_id": str(st.id),
                "window_start": str(end - timedelta(days=1)),
                "window_end": str(end),
            }
        ],
    }
    _, [patch_ext], _ = cg.apply_active_plan_changes(po, tx_db, g.id, ops, now=NOW)
    tx_db.flush()
    added = tx_db.get(CW, extra)
    assert added is None or added.window_end <= min(g.target_end, st.window_end)
    _dp(emp_p, tx_db, patch_ext.id, AD.APPROVED)
    tx_db.flush()
    assert (
        added_after := tx_db.get(CW, extra)
    ) is not None and added_after.window_end == end


def test_stage_extension_and_add_assignee_can_be_confirmed(tx_db: Session) -> None:
    end_d = W1_END + timedelta(days=2)
    end = str(end_d)

    def _setup(tag: str) -> tuple[Any, Any, Any, Any, list[Any], Any]:
        env, po, g, w, ppl = _b_env(tx_db, tag)
        st = env.mk(
            CW,
            goal_id=g.id,
            is_stage=True,
            title="S",
            window_start=W1,
            window_end=W1_END,
        )
        w.parent_work_id = st.id
        env.mk(
            CC,
            goal_id=g.id,
            work_id=w.id,
            employee_id=ppl[0][1],
            allocation_percent=40,
            start_date=W1,
            end_date=W1_END,
        )
        ops = {
            "target_end": end,
            "stage_updates": [{"id": str(st.id), "window_end": end}],
            "work_updates": [{"id": str(w.id), "window_end": end}],
            "add_commitments": [
                {
                    "work_id": str(w.id),
                    "employee_id": str(ppl[1][1]),
                    "start_date": str(W1),
                    "end_date": end,
                    "allocation_percent": 40,
                    "add_only": True,
                }
            ],
        }
        _, pend, _ = cg.apply_active_plan_changes(po, tx_db, g.id, ops, now=NOW)
        assert len(pend) == 1 and g.target_end == W1_END
        return po, g, st, w, ppl, pend[0]

    _, g, st, w, ppl, p_ok = _setup("N2622ExtendAdd")
    _dp(ppl[0][2], tx_db, p_ok.id, AD.APPROVED)
    tx_db.refresh(g)
    assert g.target_end == W1_END
    _dp(ppl[1][2], tx_db, p_ok.id, AD.APPROVED)
    tx_db.flush()
    for row in (g, st, w):
        tx_db.refresh(row)
    assert (g.target_end, st.window_end, w.window_end) == (end_d, end_d, end_d)
    bob_c = tx_db.exec(
        select(CC).where(
            CC.goal_id == g.id,
            CC.work_id == w.id,
            CC.employee_id == ppl[1][1],
            CC.status == cm.CommitmentStatus.ACTIVE,
        )
    ).one_or_none()
    assert bob_c is not None and bob_c.end_date == end_d

    _, g_r, _, _, ppl_r, p_rej = _setup("N2622ExtendRej")
    _dp(ppl_r[1][2], tx_db, p_rej.id, AD.REJECTED)
    tx_db.refresh(g_r)
    assert g_r.target_end == W1_END


def test_extension_with_replacement_only_needs_successor_consent(
    tx_db: Session,
) -> None:
    env, po, g, w, people = _b_env(tx_db, "N2622ExtendReplace")
    _, alice, _ = people[0]
    _, bob, bob_p = people[1]
    old = env.mk(
        CC,
        goal_id=g.id,
        work_id=w.id,
        employee_id=alice,
        allocation_percent=40,
        start_date=W1,
        end_date=W1_END,
    )
    end = W1_END + timedelta(days=2)
    ops = {
        "target_end": str(end),
        "work_updates": [{"id": str(w.id), "window_end": str(end)}],
        "cancel_commitment_ids": [str(old.id)],
        "add_commitments": [
            {
                "work_id": str(w.id),
                "employee_id": str(bob),
                "start_date": str(W1),
                "end_date": str(end),
                "allocation_percent": 40,
                "replaces_commitment_ids": [str(old.id)],
            }
        ],
    }
    _, [pending], _ = cg.apply_active_plan_changes(po, tx_db, g.id, ops, now=NOW)
    assert old.status == cm.CommitmentStatus.ACTIVE and g.target_end == W1_END
    assert _dp(bob_p, tx_db, pending.id, AD.APPROVED).status == PS.COMMITTED
    tx_db.refresh(g)
    tx_db.refresh(old)
    assert (g.target_end, old.status) == (end, cm.CommitmentStatus.CANCELLED)


def test_final_decide_counts_external_load_for_existing_member(tx_db: Session) -> None:
    env = _Env(tx_db, "subgraph-closure", "direct_consent")
    owner, _, proposer = env.emp("Owner", env.da)
    ua, ea, pa = env.emp("A", env.da)
    ub, eb, _ = env.emp("B", env.da)
    env.week(ea, 20, ua)
    env.week(eb, 20, ub)
    (g, w), (external, ew) = env.gw(owner), env.gw(owner)
    dates = {"employee_id": eb, "start_date": W1, "end_date": W1_END}
    env.mk(CC, goal_id=g.id, work_id=w.id, allocation_percent=40, **dates)
    pending = cg.propose_patch(
        proposer, tx_db, g.id, _p(ea, w.id, 20), allow_elastic=True, now=NOW
    )
    assert pending.status == PS.PENDING
    env.mk(CC, goal_id=external.id, work_id=ew.id, allocation_percent=45, **dates)
    with pytest.raises(cg.PatchFailed) as err:
        _dp(pa, tx_db, pending.id)
    assert err.value.status_code == 409
    assert "over_capacity" in err.value.codes
    assert not _q(tx_db, CC, source_patch_id=pending.id)


def test_decide_retry_preserves_over_capacity_conflict(tx_db: Session) -> None:
    env = _Env(tx_db, "decide-replay", "direct_consent")
    owner, _, proposer = env.emp("Owner", env.da)
    uid, eid, approver = env.emp("Approver", env.da)
    week = env.week(eid, 20, uid)
    g, w = env.gw(owner)
    pending = cg.propose_patch(
        proposer, tx_db, g.id, _p(eid, w.id, 20), allow_elastic=True, now=NOW
    )
    pid = pending.id
    week.other_percent = 90
    tx_db.add(week)
    for _ in range(2):
        with pytest.raises(cg.PatchFailed) as err:
            cg.decide_patch(
                approver,
                tx_db,
                pid,
                decision=AD.APPROVED,
                idempotency_key="same-request",
                now=NOW,
            )
        assert err.value.status_code == 409
        assert "over_capacity" in err.value.codes
        tx_db.flush()
        assert len(_q(tx_db, CA, patch_id=pid)) == 1
        assert not _q(tx_db, CC, source_patch_id=pid)


def test_preview_excludes_nonoverlapping_external_goal(tx_db: Session) -> None:
    env = _Env(tx_db, "preview-overlap", "direct_consent")
    owner, _, proposer = env.emp("Owner", env.da, adm=True)
    uid, eid, _ = env.emp("Member", env.da)
    env.week(eid, 10, uid)
    goal, work = env.gw(owner)
    far = W1 + timedelta(weeks=26)
    end = far + timedelta(days=4)
    ext = env.mk(
        CG,
        title="Later",
        target_start=far,
        target_end=end,
        owner_user_id=owner,
        status=cm.GoalStatus.ACTIVE,
    )
    ew = env.mk(
        CW, goal_id=ext.id, title="Later work", window_start=far, window_end=end
    )
    env.mk(
        CC,
        goal_id=ext.id,
        work_id=ew.id,
        employee_id=eid,
        allocation_percent=20,
        start_date=far,
        end_date=end,
        status=cm.CommitmentStatus.ACTIVE,
    )
    _, impact, _, _ = cg.preview_patch_with_impact(
        proposer, tx_db, goal.id, _p(eid, work.id, 30), now=NOW
    )
    assert impact is not None
    assert str(ext.id) not in {g.goal_id for g in impact.goal_impacts}
