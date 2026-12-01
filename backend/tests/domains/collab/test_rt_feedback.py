"""Integration and adversarial tests for NERE-1849 RT Feedback closed loop."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.core.secrets import encrypt_secret
from app.domains.audit.models import ActorKind
from app.domains.capacity import (
    models as cap,
)
from app.domains.capacity import (
    schemas as cs,
)
from app.domains.capacity import (
    workload_requests as wr,
)
from app.domains.capacity import (
    workload_weeks as ww,
)
from app.domains.collab import models as cm
from app.domains.collab import rt_feedback as rf
from app.domains.collab.tracking import refresh_tracking_for_org
from app.domains.im import binding, notifications
from app.domains.im.adapters.slack import Slack
from app.domains.im.models import ImSetting
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org import models as om
from app.domains.org.roster import service as rs
from app.domains.org.roster import single as r1
from app.domains.org.roster.schemas import ApplyImport
from app.domains.work.models import Task
from app.models import User
from app.worker import tasks as wt
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 13)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 20)
D10, LNK = date(2026, 12, 10), "/assistant?collab_goal="


def _add[T](db: Session, row: T) -> T:
    db.add(row)
    db.flush()
    return row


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
    adm = r == om.Role.ORG_ADMIN
    depts = frozenset({d}) if r == om.Role.DEPT_MANAGER else frozenset()
    return uid, eid, Principal(ActorKind.USER, o, uid, eid, adm, depts)


def _seed(db: Session, vis: str = "department_scoped", en: bool = True) -> Any:
    def mk(cls: Any, **kw: Any) -> Any:
        row = cls(org_id=oid, **kw)
        db.add(row)
        return row

    oid = uuid4()
    _add(db, om.Organization(id=oid, slug=f"rt-{oid.hex[:6]}", name="RT"))
    da, db_ = mk(om.Department, name="Dept-A").id, mk(om.Department, name="Dept-B").id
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
    c.allocation_percent, c.start_date = 50, W1
    c.end_date, c.linked_task_id = W1_E, t.id
    db.flush()
    ns = SimpleNamespace(oid=oid, db_=db_, ap=ap, ou=ou, op=op, mu=mu, mp=mp)
    ns.eid, ns.ep, ns.t, ns.g, ns.w, ns.c = eid, ep, t, g, w, c
    return ns


@contextmanager
def _committed(db: Session, vis: str = "department_scoped") -> Iterator[Any]:
    ex_u, s = set(db.exec(select(User.id)).all()), _seed(db, vis=vis)
    try:
        yield s
    finally:
        db.rollback()
        delete_test_organization(db, s.oid)
        cleanup_new_users(db, ex_u)
        db.commit()


def _alerts(db: Session, oid: UUID, uid: UUID | None = None) -> list[InboxItem]:
    q = select(InboxItem).where(InboxItem.org_id == oid)
    q = q.where(InboxItem.target_type == rf.RT_FEEDBACK_TARGET_TYPE)
    if uid is not None:
        q = q.where(InboxItem.recipient_user_id == uid)
    return list(db.exec(q).all())


def _drain(db: Session, oid: UUID) -> int:
    sql = "SELECT id, args FROM procrastinate_jobs WHERE status='todo' ORDER BY id"
    ran, ev = 0, rf.evaluate_rt_feedback_for_org
    for jid, args in db.execute(text(sql)).all():
        d = json.loads(args) if isinstance(args, str) else args
        if d.get("org_id") == str(oid):
            eid = UUID(d["employee_id"]) if d.get("employee_id") else None
            k, pl = d["trigger_kind"], d.get("payload")
            ev(db, oid, trigger_kind=k, employee_id=eid, payload=pl)
            q = "UPDATE procrastinate_jobs SET status='succeeded' WHERE id=:id"
            db.execute(text(q), {"id": jid})
            ran += 1
    return ran


def _trig(db: Session, s: Any, kind: str) -> Any:
    oid, eid, rt = s.oid, s.eid, refresh_tracking_for_org
    if kind == "leave":
        inp = cs.UnavailabilityInput(employee_id=eid, start_date=W1, end_date=D10)
        return ww.register_unavailability(s.ep, db, inp)
    if kind == "set_weeks_up":
        it = cs.WorkloadWeekItem(employee_id=eid, other_percent=50)
        inp2 = cs.WorkloadWeeksInput(start_week=W1, end_week=W1, items=[it])
        return ww.set_weeks(s.mp, db, inp2)
    if kind == "workload_req":
        rq = cap.CapacityWorkloadRequest(org_id=oid, employee_id=eid)
        rq.requested_percent, rq.reason, rq.start_week, rq.end_week = 50, "s", W1, W1
        dec = cs.WorkloadDecisionInput(approve=True)
        return wr.decide_workload_request(s.mp, db, _add(db, rq).id, dec)
    if kind == "roster_batch":
        csv_b = "工号,姓名,部门,职位,上级工号,邮箱\nE00,Admin,Dept-A,,,e00@example.com\nEA1,OwnerA,Dept-A,,,ea1@example.com\nEB0,MgrB,Dept-B,,,eb0@example.com\n".encode()
        imp = rs.create_import(db, s.ap, csv_b, "r.csv", commit=False)
        bd = ApplyImport(
            base_revision=imp.base_revision, confirm_mass_deactivation=True
        )
        return rs.apply_import(db, s.ap, imp.id, bd, commit=False)
    if kind == "roster_single":
        return r1.apply(db, s.ap, r1.Offboard(employee_ids=[eid]), commit=False)
    if kind == "overdue":
        assert rt(db, oid, now=datetime(2026, 12, 15, tzinfo=UTC)) == 1
        return None
    _, o2, _ = _emp(db, oid, "Other", s.db_, cd="EB3")
    ei = om.ExternalIdentity(org_id=oid, source="jira", external_id="x2")
    ei.employee_id = o2
    _add(db, ei)
    ppl = [{"id": "x2", "role": "assignee"}]
    s.t.attributes = {"status_category": "indeterminate", "people": ppl}
    _add(db, s.t)
    assert rt(db, oid, now=datetime(2026, 12, 8, tzinfo=UTC)) == 1


def test_rt_feedback_triggers_and_zero_mutation(db: Session) -> None:
    trigs = "leave set_weeks_up workload_req roster_batch roster_single overdue handed"
    for kind in trigs.split():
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
            db.expire_all()
            s2 = (g.target_end, w.window_end, c.allocation_percent, c.end_date)
            assert s2 == snap and c.status == cm.CommitmentStatus.ACTIVE
            if kind == "leave":
                ww.delete_unavailability(s.mp, db, res.id)
                n0 = len(items)
                assert _drain(db, s.oid) >= 1 and len(_alerts(db, s.oid)) == n0
            sp.rollback()


def test_rt_feedback_redaction_im_and_worker(
    db: Session, slack_server: dict, caplog: pytest.LogCaptureFixture
) -> None:
    with _committed(db, "department_scoped") as s:
        oid, g, eid = s.oid, s.g, s.eid
        creds = {"app_token": "xapp-1-s", "bot_token": "xoxb-s"}
        enc = encrypt_secret(json.dumps(creds))
        im_s = ImSetting(org_id=oid, platform="slack", enabled=True, bot_identity="T:B")
        im_s.credentials, im_s.updated_by_user_id = enc, s.ou
        _add(db, im_s)
        db.commit()
        code = binding.create_code(db, s.op).code
        assert binding.bind(db, oid, "slack", "U1", "D1", "T:B", code)
        _trig(db, s, "leave")
        assert _drain(db, oid) == 1
        db.commit()
        oi, mi = _alerts(db, oid, s.ou)[0], _alerts(db, oid, s.mu)[0]
        sec = ("SecretBobB", "SECRET-EMP-99", str(eid), "80%", "10%", "WorldGraph")
        assert all(x not in oi.message and x not in (oi.message_en or "") for x in sec)
        assert "SecretBobB" in mi.message and "Alpha Goal" in oi.message

        async def send() -> None:
            ad = Slack(oid, creds)
            try:
                await notifications.send_pending(engine, {(oid, "slack"): (enc, ad)})
            finally:
                await ad.close()

        asyncio.run(send())
        reqs = slack_server["requests"]
        posts = [b["text"] for m, b in reqs if m == "chat.postMessage"]
        pfx = f"{settings.FRONTEND_HOST.rstrip('/')}{LNK}{g.id}&rt_event="
        assert len(posts) == 1 and pfx.replace("&", "&amp;") in posts[0]
        assert "SecretBobB" not in posts[0] and "SECRET-EMP-99" not in posts[0]
        lk = InboxItem(org_id=oid, recipient_user_id=s.ou, kind=InboxKind.CAPACITY)
        lk.target_type, lk.target_id = rf.RT_FEEDBACK_TARGET_TYPE, g.id
        lk.message = f"SecretBobB 请假\n{LNK}{g.id}&rt_event=leak"
        _add(db, lk)
        with notifications.use_locale("en"):
            safe = notifications.collab_rt_feedback_notice(db, lk, s.op)
            assert safe and "SecretBobB" not in safe and "Alpha Goal" in safe
            assert notifications.collab_rt_feedback_notice(db, lk, s.ep) is None
        db.commit()
        wt.evaluate_collab_rt_feedback("not-a-uuid", "person_offboard")
        wt.evaluate_collab_rt_feedback(str(oid), "person_offboard", str(eid))
        assert "Invalid UUID" in caplog.text and len(_alerts(db, oid)) == 5


def test_rt_feedback_noise_disabled_dedup_and_isolation(db: Session) -> None:
    with db.begin_nested() as sp:
        s = _seed(db, vis="open")
        oid, eid = s.oid, s.eid
        cw = cap.CapacityWeek(org_id=oid, employee_id=eid, week_start=W2)
        cw.other_percent, cw.confirmed_by_user_id = 80, s.mu
        _add(db, cw)
        ui = cs.UnavailabilityInput(employee_id=eid, start_date=W2, end_date=W2_E)
        ww.register_unavailability(s.ep, db, ui)
        it = cs.WorkloadWeekItem(employee_id=eid, other_percent=15)
        wi = cs.WorkloadWeeksInput(start_week=W1, end_week=W1, items=[it])
        ww.set_weeks(s.mp, db, wi)
        assert _drain(db, oid) >= 1 and _alerts(db, oid) == []
        other = _seed(db, vis="open")
        pm = {"week_start": W1.isoformat(), "capacity_deduction_percent": 60}
        ev = rf.evaluate_rt_feedback_for_org
        assert ev(db, oid, trigger_kind="leave", employee_id=eid, payload=pm) == 2
        assert ev(db, oid, trigger_kind="leave", employee_id=eid, payload=pm) == 0
        assert _alerts(db, other.oid) == []
        dis = _seed(db, en=False)
        r1.apply(db, dis.ap, r1.Offboard(employee_ids=[dis.eid]), commit=False)
        assert ev(db, dis.oid, trigger_kind="person_offboard", employee_id=dis.eid) == 0
        sp.rollback()
