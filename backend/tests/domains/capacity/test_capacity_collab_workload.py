"""Spec-First & differential tests for capacity workload + collab (NERE-2026)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.base import utc_now
from app.domains.capability import models as capm
from app.domains.capacity import calendar, workload_views
from app.domains.capacity import models as cap
from app.domains.collab import graph_store
from app.domains.collab import models as cm
from app.domains.org import models as om
from app.models import User


@pytest.fixture
def tx_db(db: Session) -> Generator[Session]:
    with db.begin_nested() as sp:
        yield db
        sp.rollback()


class _E:
    def __init__(self, db: Session, nm: str, w1: date | None = None) -> None:
        self.db, self.oid = db, uuid4()
        s = f"cap-{self.oid.hex[:6]}"
        db.add(om.Organization(id=self.oid, slug=s, name=nm, timezone="Asia/Shanghai"))
        db.flush()
        self.w1 = w1 or calendar.this_week(db, self.oid)
        self.adm = self._u(f"adm-{s}@t.local")
        v = cap.VisibilityMode.DEPARTMENT_SCOPED
        self.st = self.mk(
            cap.CapacitySetting,
            enabled=True,
            visibility_mode=v,
            updated_by_user_id=self.adm,
        )
        self.da = self.mk(om.Department, name="Dept A")
        self.db_d = self.mk(om.Department, name="Dept B")

    def mk[T](self, cls: type[T], **kw: Any) -> T:
        row = cls(org_id=self.oid, **kw)  # type: ignore[call-arg]
        self.db.add(row)
        self.db.flush()
        return row

    def _u(self, mail: str, eid: UUID | None = None) -> UUID:
        uid = uuid4()
        self.db.add(User(id=uid, username=mail, email=mail, hashed_password="x"))
        self.db.flush()
        self.mk(om.OrgMembership, user_id=uid, employee_id=eid)
        return uid

    def p(self, nm: str, did: UUID | None, a: bool = False, m: bool = False) -> Any:
        kw = {"display_name": nm, "department_id": did}
        e = self.mk(om.Employee, **kw, employment_status=om.EmploymentStatus.ACTIVE)
        uid = self._u(f"{uuid4().hex}@t.local", e.id)
        md = frozenset({did}) if m and did else frozenset()
        return e, uid, Principal(ActorKind.USER, self.oid, uid, e.id, a, md)

    def gw(self, t: str, wt: str, u: UUID, did: UUID | None, *c: str) -> Any:
        e = self.w1 + timedelta(weeks=2)
        gd = {"title": t, "target_start": self.w1, "target_end": e}
        g = self.mk(cm.CollabGoal, **gd, owner_user_id=u, context_department_id=did)
        rq = [{"key": k, "minimum_level": "routine"} for k in c]
        wd = {"goal_id": g.id, "title": wt, "window_start": self.w1, "window_end": e}
        return g, self.mk(cm.CollabWork, **wd, required_capabilities=rq)

    def cmt(
        self, g: Any, w: Any, eid: UUID, pct: int, s: date, e: date, st: Any = None
    ) -> Any:
        kw = {"goal_id": g.id, "work_id": w.id, "employee_id": eid}
        kw |= {"allocation_percent": pct, "start_date": s, "end_date": e}
        return self.mk(
            cm.CollabCommitment, **kw, status=st or cm.CommitmentStatus.ACTIVE
        )

    def pt(
        self, g: Any, u: UUID, ops: Any, exp: datetime, st: Any = None, n: Any = None
    ) -> Any:
        kw = {"goal_id": g, "new_goal_payload": n, "kind": cm.PatchKind.PROPOSE}
        kw |= {"status": st or cm.PatchStatus.PENDING, "ops": ops}
        return self.mk(cm.CollabPatch, **kw, proposed_by_user_id=u, hold_expires_at=exp)

    def cw(self, eid: UUID, ws: date, pct: int, at: datetime) -> None:
        kw = {"employee_id": eid, "week_start": ws, "other_percent": pct}
        self.mk(cap.CapacityWeek, **kw, confirmed_by_user_id=self.adm, confirmed_at=at)


def _up(cid: UUID, eid: UUID, wid: UUID, pct: int, s: date, e: date) -> dict[str, Any]:
    c = {"commitment_id": str(cid), "person_id": str(eid), "work_id": str(wid)}
    c |= {"allocation_percent": pct, "start_date": str(s), "end_date": str(e)}
    return {"op": "upsert_commitment", "commitment": c | {"role_in_work": "execution"}}


def _or(db: Session, oid: UUID, eid: UUID, ws: date, we: date, now: datetime) -> Any:
    kw = {"window_start": ws, "window_end": we, "include_pending_holds": True}
    g = graph_store.load_world_graph(db, oid, **kw, now=now)
    sp = sc.ProjectionScope(None, frozenset({str(eid)}), ws, we)
    return {pw.week_start: pw for pw in sc.project_workload(g, sp).person_weeks}


def test_spec1_commitments_and_oracle(tx_db: Session) -> None:
    fx = _E(tx_db, "DiffOracle")
    sv = fx.mk(capm.CapabilitySchemaVersion, version=1, status=capm.SchemaStatus.ACTIVE)
    fx.mk(capm.CapabilityDefinition, schema_version_id=sv.id, key="b", name="Backend")
    emp, _, emp_p = fx.p("Alice", fx.da.id)
    _, mgr_u, mgr_p = fx.p("MgrA", fx.da.id, m=True)
    w1, now = fx.w1, utc_now()
    w2, w3 = w1 + timedelta(weeks=1), w1 + timedelta(weeks=2)
    g1, wk1 = fx.gw("Goal Alpha", "API Delivery", mgr_u, fx.da.id, "b")
    g2, wk2 = fx.gw("Goal Beta", "Data Sync", mgr_u, fx.da.id)
    c1 = fx.cmt(g1, wk1, emp.id, 30, w1, w2 + timedelta(days=4))
    c2 = fx.cmt(g2, wk2, emp.id, 40, w1, w1 + timedelta(days=4))
    fx.cw(emp.id, w1, 20, now)
    fx.cw(emp.id, w2, 10, now)
    uk = {"employee_id": emp.id, "start_date": w2, "end_date": w2}
    fx.mk(cap.CapacityUnavailability, **uk, created_by_user_id=mgr_u)
    tx_db.flush()

    ls = calendar.loads(tx_db, fx.oid, [emp.id], w1, 3, now=now)[emp.id]
    assert [w.platform_percent for w in ls] == [70, 30, 0]
    assert [w.hold_percent for w in ls] == [0, 0, 0]
    assert [w.capacity_percent for w in ls] == [100, 80, 100]
    assert calendar.shortfalls(ls, 20) == ([w3], [(w1, 10)])
    sw = _or(tx_db, fx.oid, emp.id, w1, w3 + timedelta(days=6), now)
    for wl in ls:
        pw = sw[wl.week_start]
        assert wl.platform_percent == pw.committed_work_percent
        assert wl.other_percent in {None, pw.total_load_percent - wl.platform_percent}

    r = workload_views.list_workloads(mgr_p, tx_db, from_week=w1, weeks=3).data[0]
    assert (r.base_percent, r.platform_percent, r.confirmed_percent) == (20, 70, 90)
    assert r.band == "full" and {a.id for a in r.assignments} == {c1.id, c2.id}
    s1 = next(a for a in r.assignments if a.id == c1.id)
    assert s1.title == "Goal Alpha · API Delivery"
    assert (s1.capability_name, s1.kind) == ("Backend", "committed")
    my = workload_views.get_my_workload(emp_p, tx_db, from_week=w1, weeks=3)
    assert (my.platform_percent, my.confirmed_percent, my.band) == (70, 90, "full")


@pytest.mark.parametrize("new_goal", [False, True])
def test_spec2_holds_and_expiry(tx_db: Session, new_goal: bool) -> None:
    w1, now = date(2027, 1, 4), datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
    w2, w3 = w1 + timedelta(weeks=1), w1 + timedelta(weeks=2)
    fx = _E(tx_db, "Holds", w1=w1)
    emp, _, _ = fx.p("Bob", fx.da.id)
    _, mgr_u, mgr_p = fx.p("MgrA", fx.da.id, m=True)
    goal, work = fx.gw("Goal H", "Design", mgr_u, fx.da.id)
    cf = fx.cmt(goal, work, emp.id, 20, w1, w1)
    fx.cw(emp.id, w1, 10, now)
    fx.cw(emp.id, w2, 10, now)
    ok_e, past_e = now + timedelta(hours=24), now - timedelta(seconds=1)
    w2e = w2 + timedelta(days=4)

    if new_goal:
        nwid = uuid4()
        aw = {"work_id": str(nwid), "goal_id": "g", "title": "DW", "deliverable": "D"}
        aw |= {"window_start": str(w1), "window_end": str(w2e)}
        ng = {"title": "Draft Goal", "target_start": str(w1), "target_end": str(w3)}
        ng["context_department_id"] = str(fx.da.id)
        ops = [{"op": "add_work", "work": aw}, _up(uuid4(), emp.id, nwid, 25, w1, w2e)]
        p_ok = fx.pt(None, mgr_u, ops, ok_e, n=ng)
        eh, ep = [25, 25, 0], [45, 25, 0]
    else:
        p_ok = fx.pt(goal.id, mgr_u, [_up(cf.id, emp.id, work.id, 45, w1, w2e)], ok_e)
        eh, ep = [25, 45, 0], [45, 45, 0]

    bad = [
        (30, past_e, cm.PatchStatus.PENDING),
        (25, now, cm.PatchStatus.PENDING),
        (20, ok_e, cm.PatchStatus.FAILED),
        (15, ok_e, cm.PatchStatus.WITHDRAWN),
        (10, ok_e, cm.PatchStatus.COMMITTED),
    ]
    for pct, exp, st in bad:
        fx.pt(goal.id, mgr_u, [_up(uuid4(), emp.id, work.id, pct, w1, w2)], exp, st)
    tx_db.flush()

    ls = calendar.loads(tx_db, fx.oid, [emp.id], w1, 3, now=now)[emp.id]
    assert ([w.hold_percent for w in ls], [w.platform_percent for w in ls]) == (eh, ep)
    sw = _or(tx_db, fx.oid, emp.id, w1, w3 + timedelta(days=6), now)
    for wl in ls:
        pw = sw[wl.week_start]
        assert wl.platform_percent + (wl.other_percent or 0) == pw.total_load_percent
        if not new_goal:
            assert wl.platform_percent == pw.committed_work_percent
    segs = workload_views.workload_segments(
        tx_db, mgr_p, {emp.id: emp}, w1, w3 + timedelta(days=7), now=now
    )[emp.id]
    assert all(h.proposal_id == p_ok.id for h in segs.holds)
    assert (
        sum(
            h.allocation_percent for h in segs.holds if h.start_date <= w1 <= h.end_date
        )
        == eh[0]
    )


def test_spec3_privacy_redaction_and_open_mode(tx_db: Session) -> None:
    fx = _E(tx_db, "Privacy")
    emp_a, _, emp_a_p = fx.p("EmpA", fx.da.id)
    _, mgr_a_u, mgr_a_p = fx.p("MgrA", fx.da.id, m=True)
    _, mgr_b_u, _ = fx.p("MgrB", fx.db_d.id, m=True)
    _, _, adm_p = fx.p("Admin", None, a=True)
    w1, now = fx.w1, utc_now()

    ga, wa = fx.gw("DeptA Goal", "DeptA Visible Work", mgr_a_u, fx.da.id)
    gb, wb = fx.gw("DeptB Secret Goal", "DeptB Classified Task", mgr_b_u, fx.db_d.id)
    gn, wn = fx.gw("DeptB Implicit Goal", "DeptB Hidden Task", mgr_b_u, None)
    for g, w, pct in ((ga, wa, 20), (gb, wb, 30), (gn, wn, 10)):
        fx.cmt(g, w, emp_a.id, pct, w1, w1)
    ok_e = now + timedelta(hours=24)
    fx.pt(ga.id, mgr_a_u, [_up(uuid4(), emp_a.id, wa.id, 10, w1, w1)], ok_e)
    p_b = fx.pt(gb.id, mgr_b_u, [_up(uuid4(), emp_a.id, wb.id, 15, w1, w1)], ok_e)
    ops_r = [_up(uuid4(), emp_a.id, wb.id, 25, w1, w1)]
    p_r = fx.pt(gb.id, mgr_b_u, ops_r, ok_e, cm.PatchStatus.FAILED)
    ar, ad = cm.ApprovalRole.SELF_CONSENT, cm.ApprovalDecision.REJECTED
    ak = {
        "patch_id": p_r.id,
        "approver_user_id": fx.adm,
        "subject_employee_id": emp_a.id,
    }
    fx.mk(
        cm.CollabPatchApproval,
        **ak,
        approval_role=ar,
        decision=ad,
        reason="SECRET_REASON",
    )
    fx.cw(emp_a.id, w1, 10, now)
    tx_db.flush()

    mv = workload_views.views(mgr_a_p, tx_db, [emp_a], w1, 2, include_segments=True)[0]
    assert (mv.platform_percent, mv.confirmed_percent, mv.weeks[0].hold_percent) == (
        85,
        95,
        25,
    )
    assert [a.title for a in mv.assignments] == ["DeptA Goal · DeptA Visible Work"]
    assert [h.title for h in mv.holds] == ["DeptA Goal · DeptA Visible Work"]
    dumped = mv.model_dump_json()
    for s in ("DeptB", "Classified", "Hidden Task", "SECRET_REASON", str(p_b.id)):
        assert s not in dumped

    for viewer in (emp_a_p, adm_p):
        vr = workload_views.views(viewer, tx_db, [emp_a], w1, 2, include_segments=True)[
            0
        ]
        assert (
            vr.platform_percent == 85
            and len(vr.assignments) == 3
            and len(vr.holds) == 2
        )
        assert any(
            a.kind == "borrow" and a.requesting_department_name == "Dept B"
            for a in vr.assignments
        )

    fx.st.visibility_mode = cap.VisibilityMode.OPEN
    tx_db.add(fx.st)
    tx_db.flush()
    ov = workload_views.views(mgr_a_p, tx_db, [emp_a], w1, 2, include_segments=True)[0]
    assert len(ov.assignments) == 3 and len(ov.holds) == 2


def test_spec4_unconfirmed_and_spec5_tenant_isolation(tx_db: Session) -> None:
    fx_a, fx_b = _E(tx_db, "TenantA"), _E(tx_db, "TenantB")
    emp_a, _, emp_a_p = fx_a.p("Carol", fx_a.da.id)
    _, mgr_a_u, mgr_a_p = fx_a.p("MgrA", fx_a.da.id, m=True)
    emp_b, mgr_b_u, _ = fx_b.p("EmpB", fx_b.db_d.id, m=True)
    w1, now = fx_a.w1, utc_now()
    w2 = w1 + timedelta(weeks=1)

    ga, wa = fx_a.gw("Goal A", "Work A", mgr_a_u, fx_a.da.id)
    gb, wb = fx_b.gw("Goal B", "Work B", mgr_b_u, fx_b.db_d.id)
    fx_a.cmt(ga, wa, emp_a.id, 40, w1, w1)
    fx_a.cmt(ga, wa, emp_a.id, 30, w2, w2, cm.CommitmentStatus.DONE)
    fx_a.cmt(ga, wa, emp_a.id, 25, w2, w2, cm.CommitmentStatus.CANCELLED)
    fx_b.cmt(gb, wb, emp_b.id, 50, w1, w2)
    ops_b = [_up(uuid4(), emp_b.id, wb.id, 20, w1, w2)]
    fx_b.pt(gb.id, mgr_b_u, ops_b, now + timedelta(hours=24))
    tx_db.flush()

    my = workload_views.get_my_workload(emp_a_p, tx_db, from_week=w1, weeks=2)
    assert (my.platform_percent, my.base_percent, my.confirmed_percent) == (
        40,
        None,
        None,
    )
    assert my.band == "unconfirmed" and [w.platform_percent for w in my.weeks] == [
        40,
        0,
    ]
    assert calendar.shortfalls(my.weeks, 30) == ([w1, w2], [])
    loads_a = calendar.loads(tx_db, fx_a.oid, [emp_a.id, emp_b.id], w1, 2, now=now)
    assert [w.platform_percent for w in loads_a[emp_b.id]] == [0, 0]
    mr = workload_views.views(mgr_a_p, tx_db, [emp_a], w1, 2, include_segments=True)[0]
    assert "Goal B" not in mr.model_dump_json()


@pytest.mark.parametrize("off", [0, 1])
def test_hold_expiry_single_snapshot(
    tx_db: Session, monkeypatch: pytest.MonkeyPatch, off: int
) -> None:
    fx = _E(tx_db, "ExpirySnapshot")
    emp, _, _ = fx.p("Emp", fx.da.id)
    _, uid, mgr = fx.p("Mgr", fx.da.id, m=True)
    w, now = fx.w1, utc_now()
    w2, exp = w + timedelta(weeks=1), now + timedelta(seconds=1)
    g, work = fx.gw("Goal", "Work", uid, fx.da.id)
    fx.cw(emp.id, w, 10, now)
    fx.cw(emp.id, w2, 10, now)
    fx.pt(g.id, uid, [_up(uuid4(), emp.id, work.id, 25, w, w2)], exp)
    monkeypatch.setattr(calendar, "this_week", lambda *_: w)
    monkeypatch.setattr(calendar, "utc_now", lambda: now if off == 0 else exp)
    ticks = iter([exp] if off == 0 else [now])
    monkeypatch.setattr(workload_views, "utc_now", lambda: next(ticks))
    row = workload_views.views(
        mgr, tx_db, [emp], w + timedelta(weeks=off), 1, include_segments=True
    )[0]
    held = sum(h.allocation_percent for h in row.holds)
    assert row.weeks[0].hold_percent == held
    assert row.platform_percent == held
    assert row.confirmed_percent == 10 + held
    assert held == (0 if off == 0 else 25)
