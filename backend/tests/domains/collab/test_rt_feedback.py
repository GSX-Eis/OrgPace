"""Integration and adversarial tests for NERE-1849 RT Feedback closed loop."""

import asyncio
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.core.secrets import encrypt_secret
from app.domains.audit.models import ActorKind
from app.domains.capacity import models as cap
from app.domains.capacity import schemas, workload_requests, workload_weeks
from app.domains.collab import models as cm
from app.domains.collab import rt_feedback as rf
from app.domains.collab.tracking import refresh_tracking_for_org
from app.domains.im import binding, notifications
from app.domains.im import models as im_m
from app.domains.im.adapters.slack import Slack
from app.domains.inbox import models as imd
from app.domains.inbox import service as inbox_svc
from app.domains.org import models as om
from app.domains.org.roster import service, single
from app.domains.work.models import Task
from app.models import User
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


def _emp(db: Session, o: UUID, nm: str, d: UUID, r: Any = None, cd: str = "") -> Any:
    uid, eid, ml = uuid4(), uuid4(), f"{uuid4().hex[:8]}@example.com"
    _add(db, User(id=uid, username=ml, email=ml, hashed_password="x", full_name=nm))
    e = om.Employee(org_id=o, id=eid, department_id=d, display_name=nm)
    e.employee_code, e.work_email = cd or f"C-{eid.hex[:4]}", ml
    _add(db, e)
    m = _add(db, om.OrgMembership(org_id=o, user_id=uid, employee_id=eid))
    if r is not None:
        rg = om.RoleGrant(org_id=o, membership_id=m.id, role=r)
        rg.department_id = None if r == om.Role.ORG_ADMIN else d
        _add(db, rg)
    dps = frozenset({d}) if r == om.Role.DEPT_MANAGER else frozenset()
    return uid, eid, Principal(ActorKind.USER, o, uid, eid, r == om.Role.ORG_ADMIN, dps)


def _seed(db: Session, vis: str = "department_scoped", en: bool = True) -> Any:
    def mk(cls: Any, **kw: Any) -> Any:
        db.add(row := cls(org_id=oid, **kw))
        return row

    oid = uuid4()
    _add(db, om.Organization(id=oid, slug=f"rt-{oid.hex[:6]}", name="RT"))
    da, db_ = mk(om.Department, name="A").id, mk(om.Department, name="B").id
    db.flush()
    au, _, ap = _emp(db, oid, "Admin", da, om.Role.ORG_ADMIN, "E00")
    mk(cap.CapacitySetting, enabled=en, visibility_mode=vis, updated_by_user_id=au)
    ou, _, op = _emp(db, oid, "OwnerA", da, om.Role.DEPT_MANAGER, "EA1")
    mu, _, mp = _emp(db, oid, "MgrB", db_, om.Role.DEPT_MANAGER, "EB0")
    _, eid, ep = _emp(db, oid, "SecretBobB", db_, cd="SECRET-EMP-99")
    cw = mk(cap.CapacityWeek, employee_id=eid, week_start=W1, other_percent=10)
    cw.confirmed_by_user_id = mu
    t = mk(Task, source="jira", external_key="J-1", title="JT")
    t.attributes = {"status_category": "new"}
    g = mk(cm.CollabGoal, title="Alpha Goal", target_start=W1, target_end=W1_E)
    g.status, g.owner_user_id = cm.GoalStatus.ACTIVE, ou
    db.flush()
    w = mk(cm.CollabWork, goal_id=g.id, title="W1", window_start=W1, window_end=W1_E)
    db.flush()
    c = mk(cm.CollabCommitment, goal_id=g.id, work_id=w.id, employee_id=eid)
    c.allocation_percent, c.linked_task_id = 50, t.id
    c.start_date, c.end_date = W1, W1_E
    db.flush()
    ns = SimpleNamespace(oid=oid, da=da, db_=db_, ap=ap, ou=ou, op=op, mu=mu, mp=mp)
    ns.eid, ns.ep, ns.t, ns.g, ns.w, ns.c = eid, ep, t, g, w, c
    return ns


@contextmanager
def _committed(db: Session, vis: str = "department_scoped") -> Iterator[Any]:
    ex_u, s = set(db.exec(select(User.id)).all()), _seed(db, vis=vis)
    s.creds, s.enc = ({"app_token": "xapp-1-s", "bot_token": "xoxb-s"}, None)
    s.enc = encrypt_secret(json.dumps(s.creds))
    im_s = im_m.ImSetting(org_id=s.oid, platform="slack", enabled=True)
    im_s.bot_identity, im_s.credentials, im_s.updated_by_user_id = "T:B", s.enc, s.ou
    _add(db, im_s)
    db.commit()
    code = binding.create_code(db, s.op).code
    assert binding.bind(db, s.oid, "slack", "U1", "D1", "T:B", code)
    db.commit()
    try:
        yield s
    finally:
        db.rollback()
        delete_test_organization(db, s.oid)
        cleanup_new_users(db, ex_u)
        db.commit()


def _alerts(db: Session, oid: UUID, uid: UUID | None = None) -> list[imd.InboxItem]:
    II = imd.InboxItem
    q = select(II).where(II.org_id == oid, II.target_type == rf.RT_FEEDBACK_TARGET_TYPE)
    return list(db.exec(q if uid is None else q.where(II.recipient_user_id == uid)))


def _drain(db: Session, oid: UUID) -> int:
    sql, ran = "SELECT id, args FROM procrastinate_jobs WHERE status='todo'", 0
    up = "UPDATE procrastinate_jobs SET status='succeeded' WHERE id=:id"
    for jid, args in db.execute(rf.text(f"{sql} ORDER BY id")).all():
        d = json.loads(args) if isinstance(args, str) else args
        if d.get("org_id") == str(oid):
            eid = UUID(d["employee_id"]) if d.get("employee_id") else None
            kw = {"trigger_kind": d["trigger_kind"], "payload": d.get("payload")}
            rf.evaluate_rt_feedback_for_org(db, oid, employee_id=eid, **kw)
            db.execute(rf.text(up), {"id": jid})
            ran += 1
    return ran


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
        dec = cs.WorkloadDecisionInput(approve=True)
        return wr.decide_workload_request(s.mp, db, _add(db, rq).id, dec)
    if kind == "roster_batch":
        r = "工号,姓名,部门,职位,上级工号,邮箱\nE00,Admin,A,,,a@e.co\nEA1,OwnerA,A,,,o@e.co\nEB0,MgrB,B,,,m@e.co\n"
        imp = rs.create_import(db, s.ap, r.encode(), "r.csv", commit=False)
        kw_i = {"base_revision": imp.base_revision, "confirm_mass_deactivation": True}
        return rs.apply_import(db, s.ap, imp.id, rs.ApplyImport(**kw_i), commit=False)
    if kind == "roster_single":
        return r1.apply(db, s.ap, r1.Offboard(employee_ids=[eid]), commit=False)
    if kind == "overdue":
        assert rt(db, oid, now=datetime(2026, 12, 15, tzinfo=UTC)) == 1
        return None
    _, o2, _ = _emp(db, oid, "Other", s.db_, cd="EB3")
    cw2 = cap.CapacityWeek(org_id=oid, employee_id=o2, week_start=W1, other_percent=40)
    cw2.confirmed_by_user_id = s.mu
    _add(db, cw2)
    ei = om.ExternalIdentity(org_id=oid, source="jira", external_id="x2")
    ei.employee_id = o2
    _add(db, ei)
    s.t.attributes = {"status_category": "indeterminate", "people": [{"id": "x2"}]}
    s.t.attributes["people"][0]["role"] = "assignee"
    _add(db, s.t)
    assert rt(db, oid, now=datetime(2026, 12, 8, tzinfo=UTC)) == 1


def test_rt_feedback_triggers_and_zero_mutation(db: Session) -> None:
    ks = "leave set_weeks_up workload_req roster_batch roster_single overdue handed"
    for kind in ks.split():
        with db.begin_nested() as sp:
            s = _seed(db, vis="open")
            g, w, c = s.g, s.w, s.c
            snap = (g.target_end, w.window_end, c.allocation_percent, c.end_date)
            res = _trig(db, s, kind)
            assert _drain(db, s.oid) >= 1
            items = _alerts(db, s.oid)
            assert {i.recipient_user_id for i in items} == {s.ou, s.mu}
            pfx = f"{LNK}{g.id}&rt_event="
            assert all(i.target_id == g.id and pfx in i.message for i in items)
            assert kind != "handed" or all("顺延" not in i.message for i in items)
            db.expire_all()
            s2 = (g.target_end, w.window_end, c.allocation_percent, c.end_date)
            assert s2 == snap and c.status == cm.CommitmentStatus.ACTIVE
            if kind == "leave":
                ww.delete_unavailability(s.mp, db, res.id)
                assert _drain(db, s.oid) >= 1 and len(_alerts(db, s.oid)) == len(items)
            sp.rollback()


def test_two_queued_load_changes_and_local_delay(db: Session) -> None:
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        for pct in (15, 50):
            ww.set_weeks(s.mp, db, _wi(s.eid, pct))
        assert _drain(db, s.oid) == 2 and len(_alerts(db, s.oid)) == 2
        sp.rollback()
    sc, pid = rf.sc, UUID(int=1)
    wa = sc.WeeklyAvailability(W1, 100, other_percent=10, source="confirmed")
    c = sc.CommitmentEdge("c", str(pid), "a", 50, W1, W1_E)
    p = sc.PersonNode(str(pid), weekly_availability=(wa,))
    g = sc.GoalNode("g", "G", W1, date(2026, 12, 31))
    a = sc.WorkNode("a", "g", "A", "", W1, W1_E)
    b = sc.WorkNode("b", "g", "B", "", date(2026, 12, 21), date(2026, 12, 27))
    bf = sc.WorldGraph((p,), (g,), (a, b), (), (c,))
    op = sc.InjectRTFeedback("work_delay", None, "a", delay_days=1)
    diff = sc.diff_impact(bf, sc.apply_patch(bf, sc.GraphPatch((op,))))
    gi, wi = diff.goal_impacts[0], diff.work_impacts[0]
    assert gi.delay_days == 0 and wi.cascade_delay_days == 1
    hit = rf._goal_hits(diff, "g", {"a", "b"}, [c], {"a": 1}, pid)
    assert hit is None or hit[0] == 0


def test_rt_feedback_redaction_im_inbox_and_worker(
    db: Session, slack_server: dict, caplog: pytest.LogCaptureFixture
) -> None:
    with _committed(db, "department_scoped") as s:
        oid, g, eid = s.oid, s.g, s.eid
        _trig(db, s, "leave")
        assert _drain(db, oid) == 1
        db.commit()
        oi, mi = _alerts(db, oid, s.ou)[0], _alerts(db, oid, s.mu)[0]
        sec = ("SecretBobB", "SECRET-EMP-99", str(eid), "80%", "10%", "WorldGraph")
        txt = oi.message + (oi.message_en or "") + mi.message + (mi.message_en or "")
        assert "Alpha Goal" in oi.message and "Alpha Goal" in mi.message
        assert all(x not in txt for x in sec)

        async def send() -> None:
            ad = Slack(oid, s.creds)
            try:
                await notifications.send_pending(engine, {(oid, "slack"): (s.enc, ad)})
            finally:
                await ad.close()

        asyncio.run(send())
        reqs = slack_server["requests"]
        posts = [b["text"] for m, b in reqs if m == "chat.postMessage"]
        pfx = f"{settings.FRONTEND_HOST.rstrip('/')}{LNK}{g.id}&rt_event="
        assert len(posts) == 1 and pfx.replace("&", "&amp;") in posts[0]
        assert "SecretBobB" not in posts[0] and "SECRET-EMP-99" not in posts[0]
        assert mi.id in {i.id for i in inbox_svc.my_inbox(s.mp, db).data}
        ds = frozenset({s.da})
        bmp = Principal(ActorKind.USER, oid, s.mu, s.mp.employee_id, False, ds)
        with notifications.use_locale("en"):
            red = [i for i in inbox_svc.my_inbox(bmp, db).data if i.id == mi.id][0]
            assert red.target_type == imd.InboxTargetType.CAPACITY
            assert red.target_id is None and "Alpha Goal" not in red.message
            assert notifications.collab_rt_feedback_notice(db, mi, bmp) is None
        db.commit()
        wt.evaluate_collab_rt_feedback("not-a-uuid", "person_offboard")
        wkw = {"org_id": str(oid), "employee_id": str(eid)}
        wt.evaluate_collab_rt_feedback(trigger_kind="person_offboard", **wkw)
        assert "Invalid UUID" in caplog.text and len(_alerts(db, oid)) == 4


def test_rt_feedback_noise_disabled_concurrent_dedup_and_isolation(db: Session) -> None:
    Cw, ev = cap.CapacityWeek, rf.evaluate_rt_feedback_for_org
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        oid, eid = s.oid, s.eid
        cw = Cw(org_id=oid, employee_id=eid, week_start=W2, other_percent=80)
        cw.confirmed_by_user_id = s.mu
        _add(db, cw)
        ui = cs.UnavailabilityInput(employee_id=eid, start_date=W2, end_date=W2_E)
        ww.register_unavailability(s.ep, db, ui)
        ww.set_weeks(s.mp, db, _wi(eid, 15))
        assert _drain(db, oid) >= 1 and _alerts(db, oid) == []
        assert ev(db, oid, employee_id=eid, **_LK) == 2
        assert ev(db, oid, employee_id=eid, **_LK) == 0
        kw_o = {"trigger_kind": "person_offboard", "employee_id": eid}
        assert ev(db, oid, payload={"require_inactive": True}, **kw_o) == 0
        assert _alerts(db, _seed(db, vis="open").oid) == []
        dis = _seed(db, en=False)
        r1.apply(db, dis.ap, r1.Offboard(employee_ids=[dis.eid]), commit=False)
        assert ev(db, dis.oid, trigger_kind="person_offboard", employee_id=dis.eid) == 0
        sp.rollback()
    with _committed(db, "open") as cs_:
        bar = threading.Barrier(2)

        def run_one(_: int) -> int:
            with Session(engine) as st:
                bar.wait(timeout=5)
                n = ev(st, cs_.oid, employee_id=cs_.eid, **_LK)
                st.commit()
                return n

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(run_one, range(2))) == [0, 2]
        q_im = select(im_m.ImNotification).where(im_m.ImNotification.org_id == cs_.oid)
        assert len(_alerts(db, cs_.oid)) == 2 and len(db.exec(q_im).all()) == 1
