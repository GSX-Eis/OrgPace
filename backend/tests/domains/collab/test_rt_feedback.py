"""Integration and adversarial tests for NERE-1849 RT Feedback closed loop."""

import asyncio
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, select

from app.core.secrets import encrypt_secret
from app.domains.audit.models import ActorKind
from app.domains.capacity import (
    calendar,
    schemas,
    workload_carry_over,
    workload_requests,
    workload_weeks,
)
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.collab import rt_feedback as rf
from app.domains.collab.tracking import refresh_tracking_for_org
from app.domains.im import binding, notifications
from app.domains.im import models as im_m
from app.domains.im.adapters.slack import Slack
from app.domains.inbox import service as inbox_svc
from app.domains.org import models as om
from app.domains.org.roster import service, single
from app.worker import tasks as wt
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 13)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 20)
D10, LNK = date(2026, 12, 10), "/assistant?collab_goal="
_PM = {"week_start": W1.isoformat(), "capacity_deduction_percent": 60}
_LK = {"trigger_kind": "leave", "payload": _PM}
ww, wr, rs, r1, cs = workload_weeks, workload_requests, service, single, schemas


def _add[T](db: Session, row: T) -> T:
    db.add(row)
    db.flush()
    return row


def _wi(eid: UUID, pct: int) -> cs.WorkloadWeeksInput:
    it = cs.WorkloadWeekItem(employee_id=eid, other_percent=pct)
    return cs.WorkloadWeeksInput(start_week=W1, end_week=W1, items=[it])


def _cw(db: Session, oid: UUID, eid: UUID, ws: date, pct: int, mu: UUID) -> None:
    cw = cap.CapacityWeek(org_id=oid, employee_id=eid, week_start=ws, other_percent=pct)
    cw.confirmed_by_user_id = mu
    _add(db, cw)


def _emp(db: Session, o: UUID, nm: str, d: UUID, r: Any = None, cd: str = "") -> Any:
    uid, eid, ml = uuid4(), uuid4(), f"{uuid4().hex[:8]}@example.com"
    _add(db, rf.User(id=uid, username=ml, email=ml, hashed_password="x", full_name=nm))
    e = om.Employee(org_id=o, id=eid, department_id=d, display_name=nm)
    e.employee_code, e.work_email = cd or f"C-{eid.hex[:4]}", ml
    _add(db, e)
    m = _add(db, om.OrgMembership(org_id=o, user_id=uid, employee_id=eid))
    if r is not None:
        rg = om.RoleGrant(org_id=o, membership_id=m.id, role=r)
        rg.department_id = None if r == om.Role.ORG_ADMIN else d
        _add(db, rg)
    dps = frozenset({d} if r == om.Role.DEPT_MANAGER else ())
    pr = rf.Principal(ActorKind.USER, o, uid, eid, r == om.Role.ORG_ADMIN, dps)
    return uid, eid, pr


def _seed(db: Session, vis: str = "department_scoped", en: bool = True) -> Any:
    def mk(cls: Any, **kw: Any) -> Any:
        return _add(db, cls(org_id=oid, **kw))

    oid = uuid4()
    _add(db, om.Organization(id=oid, slug=f"rt-{oid.hex[:6]}", name="RT"))
    da, db_ = mk(om.Department, name="A").id, mk(om.Department, name="B").id
    au, _, ap = _emp(db, oid, "Admin", da, om.Role.ORG_ADMIN, "E00")
    mk(cap.CapacitySetting, enabled=en, visibility_mode=vis, updated_by_user_id=au)
    ou, _, op = _emp(db, oid, "OwnerA", da, om.Role.DEPT_MANAGER, "EA1")
    mu, _, mp = _emp(db, oid, "MgrB", db_, om.Role.DEPT_MANAGER, "EB0")
    _, eid, ep = _emp(db, oid, "SecretBobB", db_, cd="SECRET-EMP-99")
    _cw(db, oid, eid, W1, 10, mu)
    t = rf.Task(org_id=oid, source="jira", external_key="J-1", title="JT")
    t.attributes = {"status_category": "new"}
    g_kw = {"target_start": W1, "target_end": W1_E, "status": cm.GoalStatus.ACTIVE}
    g = cm.CollabGoal(org_id=oid, title="Alpha Goal", owner_user_id=ou, **g_kw)
    for row in (t, g):
        _add(db, row)
    w = mk(cm.CollabWork, goal_id=g.id, title="W1", window_start=W1, window_end=W1_E)
    c = cm.CollabCommitment(org_id=oid, goal_id=g.id, work_id=w.id, employee_id=eid)
    c.allocation_percent, c.linked_task_id = 50, t.id
    c.start_date, c.end_date = W1, W1_E
    _add(db, c)
    ns = SimpleNamespace(oid=oid, da=da, db_=db_, ap=ap, ou=ou, op=op, mu=mu, mp=mp)
    ns.eid, ns.ep, ns.t, ns.g, ns.w, ns.c = eid, ep, t, g, w, c
    return ns


@contextmanager
def _committed(db: Session, vis: str = "department_scoped") -> Iterator[Any]:
    ex_u, s = set(db.exec(select(rf.User.id)).all()), _seed(db, vis=vis)
    s.creds = {"app_token": "xapp-1-s", "bot_token": "xoxb-s"}
    s.enc = encrypt_secret(json.dumps(s.creds))
    im_s = im_m.ImSetting(org_id=s.oid, platform="slack", enabled=True)
    im_s.bot_identity, im_s.credentials, im_s.updated_by_user_id = "T:B", s.enc, s.ou
    _add(db, im_s)
    c1 = binding.create_code(db, s.op).code
    assert binding.bind(db, s.oid, "slack", "U1", "D1", "T:B", c1)
    db.commit()
    try:
        yield s
    finally:
        db.rollback()
        delete_test_organization(db, s.oid)
        cleanup_new_users(db, ex_u)
        db.commit()


def _alerts(db: Session, oid: UUID, uid: UUID | None = None) -> list[rf.InboxItem]:
    II = rf.InboxItem
    q = select(II).where(II.org_id == oid, II.target_type == rf.RT_FEEDBACK_TARGET_TYPE)
    return list(db.exec(q if uid is None else q.where(II.recipient_user_id == uid)))


def _drain(db: Session, oid: UUID) -> int:
    q = rf.text("SELECT id, args FROM procrastinate_jobs WHERE status='todo'")
    u = rf.text("UPDATE procrastinate_jobs SET status='succeeded' WHERE id=:id")
    ran = 0
    for jid, args in db.execute(q).all():
        d = json.loads(args) if isinstance(args, str) else args
        if d.get("org_id") == str(oid):
            eid = UUID(d["employee_id"]) if d.get("employee_id") else None
            kw = {"trigger_kind": d["trigger_kind"], "payload": d.get("payload")}
            rf.evaluate_rt_feedback_for_org(db, oid, employee_id=eid, **kw)
            db.execute(u, {"id": jid})
            ran += 1
    return ran


def _ho(db: Session, s: Any, dept: UUID, nm: str, xid: str, pct: int, mu: UUID) -> None:
    _, eid, _ = _emp(db, s.oid, nm, dept, cd=xid)
    _cw(db, s.oid, eid, W1, pct, mu)
    ei = om.ExternalIdentity(org_id=s.oid, source="jira", external_id=xid)
    ei.employee_id = eid
    _add(db, ei)
    pp = [{"id": xid, "role": "assignee"}]
    s.t.attributes = {"status_category": "indeterminate", "people": pp}
    _add(db, s.t)
    tn = datetime(2026, 12, 8, tzinfo=UTC)
    assert refresh_tracking_for_org(db, s.oid, now=tn) == 1


def _trig(db: Session, s: Any, kind: str) -> Any:
    oid, eid, rt = s.oid, s.eid, refresh_tracking_for_org
    if kind == "leave":
        ui = cs.UnavailabilityInput(employee_id=eid, start_date=W1, end_date=D10)
        return ww.register_unavailability(s.ep, db, ui)
    if kind == "set_weeks_up":
        return ww.set_weeks(s.mp, db, _wi(eid, 50))
    if kind == "workload_req":
        rq = cap.CapacityWorkloadRequest(org_id=oid, employee_id=eid, reason="s")
        rq.requested_percent, rq.start_week, rq.end_week = 50, W1, W1
        inp = cs.WorkloadDecisionInput(approve=True)
        return wr.decide_workload_request(s.mp, db, _add(db, rq).id, inp)
    if kind == "roster_batch":
        r = "工号,姓名,部门,职位,上级工号,邮箱\nE00,Admin,A,,,a@e.co\nEA1,OwnerA,A,,,o@e.co\nEB0,MgrB,B,,,m@e.co\n"
        imp = rs.create_import(db, s.ap, r.encode(), "r.csv", commit=False)
        kw_i = {"base_revision": imp.base_revision, "confirm_mass_deactivation": True}
        return rs.apply_import(db, s.ap, imp.id, rs.ApplyImport(**kw_i), commit=False)
    if kind == "roster_single":
        return r1.apply(db, s.ap, r1.Offboard(employee_ids=[eid]), commit=False)
    if kind == "handed":
        return _ho(db, s, s.db_, "Other", "x2", 40, s.mu)
    assert rt(db, oid, now=datetime(2026, 12, 15, tzinfo=UTC)) == 1


def test_rt_feedback_triggers_and_zero_mutation(db: Session) -> None:
    ks = "leave set_weeks_up workload_req roster_batch roster_single overdue handed"
    for kind in ks.split():
        with db.begin_nested() as sp:
            s = _seed(db, vis="open")
            g, w, c, pfx = s.g, s.w, s.c, f"{LNK}{s.g.id}&rt_event="
            snap = (g.target_end, w.window_end, c.allocation_percent, c.end_date)
            res = _trig(db, s, kind)
            assert _drain(db, s.oid) >= 1
            items = _alerts(db, s.oid)
            assert {i.recipient_user_id for i in items} == {s.ou, s.mu}
            assert all(i.target_id == g.id and pfx in i.message for i in items)
            assert kind != "handed" or all("顺延" not in i.message for i in items)
            db.expire_all()
            got = (g.target_end, w.window_end, c.allocation_percent, c.end_date)
            assert got == snap and c.status == cm.CommitmentStatus.ACTIVE
            if kind == "leave":
                ww.delete_unavailability(s.mp, db, res.id)
                assert _drain(db, s.oid) >= 1 and len(_alerts(db, s.oid)) == len(items)
            sp.rollback()


def _wg(lds: list[tuple[UUID, int]], cid: str = "c", wid: str = "a", *ew: Any) -> Any:
    sc, wa, kw = rf.sc, rf.sc.WeeklyAvailability, {"source": "confirmed"}
    ps = tuple(
        sc.PersonNode(str(e), (), (wa(W1, 100, other_percent=ld, **kw),))
        for e, ld in lds
    )
    g = sc.GoalNode("g", "G", W1, date(2026, 12, 31))
    w = sc.WorkNode(wid, "g", "A", "", W1, W1_E)
    c = sc.CommitmentEdge(cid, str(lds[0][0]), wid, 50, W1, W1_E)
    return sc, sc.WorldGraph(ps, (g,), (w, *ew), (), (c,)), c


def test_overdue_handover_keeps_new_assignee_impact() -> None:
    a, b, cid, wid = UUID(int=1), UUID(int=2), str(UUID(int=3)), str(UUID(int=4))
    sc, cur, _ = _wg([(a, 10), (b, 40)], cid, wid)
    pm: dict[str, Any] = {"commitment_id": cid, "work_id": wid}
    pm["new_employee_id"], pm["delay_days"] = str(b), 1
    pair = rf._before_after(cur, "tracking_handed_over", a, pm, 70)
    assert pair is not None and (mv := pair[1].commitment(cid)) is not None
    ov = sc.diff_impact(*pair).new_overloaded_weeks
    assert mv.person_id == str(b) and (str(b), W1) in ov


def test_rt_feedback_redaction_im_inbox_and_worker(
    db: Session, slack_server: dict, caplog: pytest.LogCaptureFixture
) -> None:
    nf, sp = notifications.collab_rt_feedback_notice, notifications.send_pending
    with _committed(db, "department_scoped") as s:

        async def _go() -> None:
            ad = Slack(s.oid, s.creds)
            try:
                await sp(wt.engine, {(s.oid, "slack"): (s.enc, ad)})
            finally:
                await ad.close()

        oid, g, eid, ds = s.oid, s.g, s.eid, frozenset({s.da})
        _trig(db, s, "leave")
        assert _drain(db, oid) == 1
        db.commit()
        oi, mi = _alerts(db, oid, s.ou)[0], _alerts(db, oid, s.mu)[0]
        sec = ("SecretBobB", "SECRET-EMP-99", str(eid), "80%", "10%", "WorldGraph")
        txt = oi.message + (oi.message_en or "") + mi.message + (mi.message_en or "")
        assert "Alpha Goal" in oi.message and "Alpha Goal" in mi.message
        assert all(x not in txt for x in sec)
        asyncio.run(_go())
        reqs, lk = slack_server["requests"], f"{LNK}{g.id}&rt_event="
        p1 = [b["text"] for m, b in reqs if m == "chat.postMessage"]
        pfx = f"{notifications.settings.FRONTEND_HOST.rstrip('/')}{lk}"
        assert len(p1) == 1 and pfx.replace("&", "&amp;") in p1[0]
        assert "SecretBobB" not in p1[0] and "SECRET-EMP-99" not in p1[0]

        def chk(pr: rf.Principal, u: UUID, it: rf.InboxItem, loc: bool = False) -> None:
            def bx(p: rf.Principal) -> Any:
                return [i for i in inbox_svc.my_inbox(p, db).data if i.id == it.id][0]

            hit = bx(pr)
            assert hit.target_id == g.id and "Alpha Goal" in hit.message
            assert lk in hit.message and "SecretC" not in hit.message
            assert "SecretBobB" not in hit.message
            rev = rf.Principal(ActorKind.USER, oid, u, pr.employee_id, False, ds)
            assert bx(rev).target_id is None and nf(db, it, rev) is None
            if loc:
                with notifications.use_locale("en"):
                    rd, CT = bx(rev), inbox_svc.InboxTargetType.CAPACITY
                    assert rd.target_type == CT and "Alpha Goal" not in rd.message

        chk(s.mp, s.mu, mi, loc=True)
        dc = _add(db, om.Department(org_id=oid, name="C")).id
        cu, _, cp = _emp(db, oid, "MgrC", dc, om.Role.DEPT_MANAGER, "EC0")
        c3 = binding.create_code(db, cp).code
        assert binding.bind(db, oid, "slack", "U3", "D3", "T:B", c3)
        _ho(db, s, dc, "SecretC", "x3", 70, cu)
        assert _drain(db, oid) == 1
        db.commit()
        reqs.clear()
        asyncio.run(_go())
        ci, cr = _alerts(db, oid, cu)[0], db.get(cm.CollabCommitment, s.c.id)
        assert cr is not None and cr.employee_id == eid
        chk(cp, cu, ci)
        d3 = [b["text"] for _, b in reqs if b.get("channel") == "D3"]
        assert len(d3) == 1 and "Alpha Goal" in d3[0] and str(g.id) in d3[0]
        wt.evaluate_collab_rt_feedback("not-a-uuid", "person_offboard")
        wt.evaluate_collab_rt_feedback(str(oid), "person_offboard", str(eid))
        assert "Invalid UUID" in caplog.text and len(_alerts(db, oid)) >= 4


def test_rt_feedback_noise_dedup_disabled_and_concurrent(db: Session) -> None:
    ev = rf.evaluate_rt_feedback_for_org
    b = rf.sc.WorkNode("b", "g", "B", "", date(2026, 12, 21), date(2026, 12, 27))
    sc, bf, c = _wg([(pid := UUID(int=1), 10)], "c", "a", b)
    op = sc.InjectRTFeedback("work_delay", None, "a", delay_days=1)
    diff = sc.diff_impact(bf, sc.apply_patch(bf, sc.GraphPatch((op,))))
    gi, wi = diff.goal_impacts[0], diff.work_impacts[0]
    h = rf._goal_hits(diff, "g", {"a", "b"}, [c], {"a": 1}, pid)
    assert (
        gi.delay_days == 0 and wi.cascade_delay_days == 1 and (h is None or h[0] == 0)
    )
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        oid, eid = s.oid, s.eid
        _cw(db, oid, eid, W2, 80, s.mu)
        ui = cs.UnavailabilityInput(employee_id=eid, start_date=W2, end_date=W2_E)
        ww.register_unavailability(s.ep, db, ui)
        ww.set_weeks(s.mp, db, _wi(eid, 15))
        assert _drain(db, oid) >= 1 and _alerts(db, oid) == []
        kw_l = _LK | {"employee_id": eid}
        assert ev(db, oid, **kw_l) == 2 and ev(db, oid, **kw_l) == 0
        kw_o = {"trigger_kind": "person_offboard", "employee_id": eid}
        assert ev(db, oid, payload={"require_inactive": True}, **kw_o) == 0
        assert _alerts(db, _seed(db, vis="open").oid) == []
        dis = _seed(db, en=False)
        r1.apply(db, dis.ap, r1.Offboard(employee_ids=[dis.eid]), commit=False)
        assert ev(db, dis.oid, **kw_o | {"employee_id": dis.eid}) == 0
        for pct in (25, 55):
            ww.set_weeks(s.mp, db, _wi(eid, pct))
        assert _drain(db, oid) == 2 and len(_alerts(db, oid)) == 4
        sp.rollback()
    with _committed(db, "open") as cs_:
        bar = threading.Barrier(2)

        def run_one(_: int) -> int:
            with Session(wt.engine) as st:
                bar.wait(timeout=5)
                n = ev(st, cs_.oid, employee_id=cs_.eid, **_LK)
                st.commit()
                return n

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(run_one, range(2))) == [0, 2]
        q_im = select(im_m.ImNotification).where(im_m.ImNotification.org_id == cs_.oid)
        assert len(_alerts(db, cs_.oid)) == 2 and len(db.exec(q_im).all()) == 1


def test_queue_config_failure_does_not_block_workload(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import procrastinate

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("synthetic queue configure failure")

    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        monkeypatch.setattr(procrastinate.App, "configure_task", fail)
        with caplog.at_level("WARNING"):
            workload_weeks.set_weeks(s.mp, db, _wi(s.eid, 50))
        cw = db.exec(
            select(cap.CapacityWeek).where(
                cap.CapacityWeek.org_id == s.oid,
                cap.CapacityWeek.employee_id == s.eid,
                cap.CapacityWeek.week_start == W1,
            )
        ).one()
        assert cw.other_percent == 50
        assert "RuntimeError" in caplog.text
        sp.rollback()


def _drain_results(db: Session, oid: UUID) -> list[int]:
    q = rf.text(
        "SELECT id, args FROM procrastinate_jobs WHERE status='todo' ORDER BY id"
    )
    u = rf.text("UPDATE procrastinate_jobs SET status='succeeded' WHERE id=:id")
    out: list[int] = []
    for jid, args in db.execute(q).all():
        d = json.loads(args) if isinstance(args, str) else args
        if d.get("org_id") == str(oid):
            eid = UUID(d["employee_id"]) if d.get("employee_id") else None
            kw = {"trigger_kind": d["trigger_kind"], "payload": d.get("payload")}
            out.append(rf.evaluate_rt_feedback_for_org(db, oid, employee_id=eid, **kw))
            db.execute(u, {"id": jid})
    return out


@pytest.mark.parametrize(
    (
        "commit_pct",
        "target_fc",
        "stale_pct",
        "alloc_pct",
        "expect_commit",
        "expect_revert",
    ),
    [
        (
            40,
            10,
            None,
            40,
            2,
            0,
        ),  # CB2-1: 10->40 + 40% = 80% > 70% alerts; revert 40->10 silent
        (40, 10, None, 20, 0, 0),  # CB2-2: 10->40 + 20% = 60% <= 70% zero alerts
        (
            10,
            None,
            40,
            40,
            0,
            2,
        ),  # CB2 revert upward: stale 40->10 silent; revert 10->40 alerts
    ],
)
def test_carry_over_and_revert_rt_feedback(
    db: Session,
    commit_pct: int,
    target_fc: int | None,
    stale_pct: int | None,
    alloc_pct: int,
    expect_commit: int,
    expect_revert: int,
) -> None:
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        for existing_cw in db.exec(
            select(cap.CapacityWeek).where(
                cap.CapacityWeek.org_id == s.oid,
                cap.CapacityWeek.employee_id == s.eid,
            )
        ).all():
            db.delete(existing_cw)
        db.flush()
        w0 = calendar.this_week(db, s.oid)
        w1 = w0 + timedelta(weeks=1)
        w1_e = w1 + timedelta(days=6)
        s.g.target_start, s.g.target_end = w1, w1_e
        s.w.window_start, s.w.window_end = w1, w1_e
        s.c.start_date, s.c.end_date, s.c.allocation_percent = w1, w1_e, alloc_pct
        for row in (s.g, s.w, s.c):
            _add(db, row)
        _cw(db, s.oid, s.eid, w0, commit_pct, s.mu)
        if target_fc is not None:
            fc = cap.CapacityWeekForecast(
                org_id=s.oid,
                employee_id=s.eid,
                week_start=w1,
                forecast_other_percent=target_fc,
                source=cap.ForecastSource.AGENT_AUTO,
                basis_summary="synthetic baseline",
            )
            _add(db, fc)
        if stale_pct is not None:
            stale = cap.CapacityWeek(
                org_id=s.oid,
                employee_id=s.eid,
                week_start=w1,
                other_percent=stale_pct,
                confirmed_by_user_id=s.mu,
                confirmed_at=datetime.now(UTC)
                - timedelta(days=calendar.FRESH_DAYS + 5),
            )
            _add(db, stale)
        it = cs.CarryOverCommitItem(
            employee_id=s.eid,
            week_start=w1,
            baseline_week_start=w0,
            other_percent=commit_pct,
        )
        batch = workload_carry_over.commit_carry_over(
            s.mp, db, cs.CarryOverCommitInput(items=[it])
        )
        res_commit = _drain_results(db, s.oid)
        assert res_commit == ([] if stale_pct is not None else [expect_commit])
        alerts_after_commit = _alerts(db, s.oid)
        assert len(alerts_after_commit) == expect_commit
        if expect_commit:
            assert {i.recipient_user_id for i in alerts_after_commit} == {s.ou, s.mu}
            assert all(
                "Alpha Goal" in i.message and "SecretBobB" not in i.message
                for i in alerts_after_commit
            )

        workload_carry_over.revert_carry_over(s.mp, db, batch_id=batch.id)
        res_revert = _drain_results(db, s.oid)
        assert res_revert == [expect_revert]
        assert len(_alerts(db, s.oid)) == expect_commit + expect_revert
        sp.rollback()


def test_late_rt_event_uses_live_world_graph(db: Session) -> None:
    # CB3-1: 10% -> 40% (E1) then reverted 40% -> 10% (E2) before worker consumes E1
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        s.c.allocation_percent = 40
        _add(db, s.c)
        ww.set_weeks(s.mp, db, _wi(s.eid, 40))
        ww.set_weeks(s.mp, db, _wi(s.eid, 10))
        assert _drain_results(db, s.oid) == [0]
        stale_aw_payload = {
            "before_weeks": {
                W1.isoformat(): {"other_percent": 10, "source": "confirmed"}
            },
            "after_weeks": {
                W1.isoformat(): {"other_percent": 40, "source": "confirmed"}
            },
        }
        assert (
            rf.evaluate_rt_feedback_for_org(
                db,
                s.oid,
                trigger_kind="load_change",
                employee_id=s.eid,
                payload=stale_aw_payload,
            )
            == 0
        )
        assert _alerts(db, s.oid) == []
        sp.rollback()

    # CB3-2: leave registered (E1) then deleted before worker consumes E1
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        leave = ww.register_unavailability(
            s.ep,
            db,
            cs.UnavailabilityInput(employee_id=s.eid, start_date=W1, end_date=D10),
        )
        ww.delete_unavailability(s.mp, db, leave.id)
        results = _drain_results(db, s.oid)
        assert results == [0, 0] and _alerts(db, s.oid) == []
        sp.rollback()

    # CB3-3: normal single raise (10% -> 40%) and consecutive raises (10% -> 40% -> 50%)
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        s.c.allocation_percent = 40
        _add(db, s.c)
        ww.set_weeks(s.mp, db, _wi(s.eid, 40))
        assert _drain_results(db, s.oid) == [2]
        assert len(_alerts(db, s.oid)) == 2
        sp.rollback()

    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        s.c.allocation_percent = 40
        _add(db, s.c)
        ww.set_weeks(s.mp, db, _wi(s.eid, 40))
        ww.set_weeks(s.mp, db, _wi(s.eid, 50))
        results = _drain_results(db, s.oid)
        assert results == [2, 0]
        assert {i.recipient_user_id for i in _alerts(db, s.oid)} == {s.ou, s.mu}
        sp.rollback()
