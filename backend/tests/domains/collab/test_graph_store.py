"""Spec-First tests (G1-G7) for read-only GraphStore and deterministic fingerprint."""

from __future__ import annotations

import ast
from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session

from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.change_request import models as crm
from app.domains.collab import graph_store
from app.domains.collab import models as cm
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.domains.scheduling_core import project_workload
from app.domains.scheduling_core.types import WorldGraph
from app.domains.work.models import Task, WorkEvent
from app.models import User

W1, W2, W3, W4 = (date(2026, 12, d) for d in (7, 14, 21, 28))
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4


@pytest.fixture
def tx_db(db: Session) -> Generator[Session]:
    with db.begin_nested() as sp:
        yield db
        sp.rollback()


class _Env:
    def __init__(self, db: Session, nm: str) -> None:
        self.db, self.oid, self.uid = db, u(), u()
        ml = f"{self.uid.hex[:8]}@t.local"
        db.add(om.Organization(id=self.oid, slug=f"gs-{self.oid.hex[:6]}", name=nm))
        db.add(User(id=self.uid, username=ml, email=ml, hashed_password="x"))
        db.flush()
        self.did = self.mk(om.Department, {"name": f"D-{nm}"}).id
        self.mk(om.OrgMembership, {"user_id": self.uid})

    def mk(self, cls: type[Any], d: dict[str, Any]) -> Any:
        row = cls(org_id=self.oid, **d)
        self.db.add(row)
        self.db.flush()
        return row

    def emp(self, nm: str, act: bool = True, dept: bool = True) -> UUID:
        st = om.EmploymentStatus.ACTIVE if act else om.EmploymentStatus.INACTIVE
        d = {"department_id": self.did if dept else None, "display_name": nm}
        return self.mk(om.Employee, d | {"employment_status": st}).id

    def gw(self, t: str, s: date = W1, e: date = W3) -> tuple[UUID, UUID]:
        dg = {"title": t, "target_start": s, "target_end": e, "owner_user_id": self.uid}
        g = self.mk(cm.CollabGoal, dg).id
        dw = {"goal_id": g, "title": f"W-{t}", "window_start": s, "window_end": e}
        return g, self.mk(cm.CollabWork, dw).id

    def cmt(
        self,
        g: UUID,
        w: UUID,
        e: UUID,
        p: int,
        a: bool = True,
        s: date = W1,
        ed: date = W1,
    ) -> Any:
        st = cm.CommitmentStatus.ACTIVE if a else cm.CommitmentStatus.CANCELLED
        d = {"goal_id": g, "work_id": w, "employee_id": e, "status": st}
        d |= {"allocation_percent": p, "start_date": s, "end_date": ed}
        return self.mk(cm.CollabCommitment, d)

    def pv(
        self, eid: UUID, sv: UUID, cd: UUID, r: int, lv: str, st: str, ev: list[UUID]
    ) -> None:
        cl: dict[str, Any] = {"id": str(u()), "capability_definition_id": str(cd)}
        cl |= {"level": lv, "assessment_status": st, "statement": "SECRET"}
        cl |= {"explanation": "SECRET"}
        cl["evidence"] = [{"id": str(e), "title": "SECRET"} for e in ev]
        d = {"subject_employee_id": eid, "revision": r, "schema_version_id": sv}
        d |= {"snapshot": {"claims": [cl]}, "published_at": NOW}
        self.mk(ProfileVersion, d | {"published_by": {"actor_type": "user"}})

    def patch(self, g: UUID, ops: list[dict[str, object]], exp: datetime) -> Any:
        d = {"goal_id": g, "proposed_by_user_id": self.uid, "ops": ops}
        d |= {"kind": cm.PatchKind.PROPOSE, "status": cm.PatchStatus.PENDING}
        return self.mk(cm.CollabPatch, d | {"hold_expires_at": exp})

    def load(self, s: date = W1, e: date = W3, **kw: Any) -> WorldGraph:
        fn = graph_store.load_world_graph
        return fn(self.db, self.oid, window_start=s, window_end=e, now=NOW, **kw)


def _up(
    c: object, p: UUID, w: object, pct: int, s: date, e: date | None = None
) -> dict[str, object]:
    d: dict[str, object] = {"commitment_id": str(c), "person_id": str(p)}
    d |= {"work_id": str(w), "allocation_percent": pct}
    d |= {"start_date": s.isoformat(), "end_date": (e or s).isoformat()}
    return {"op": "upsert_commitment", "commitment": d}


def test_g1_g2_g3_g6_availability_caps_and_fingerprint(tx_db: Session) -> None:
    E, FS, CU = _Env(tx_db, "G1236"), cap.ForecastSource, cap.CapacityUnavailability
    CF, EV = cap.CapacityWeekForecast, em.Evidence
    eid, off_id = E.emp("Alice"), E.emp("Off", act=False, dept=False)
    ds = {"default_allocation_cap_percent": 75, "updated_by_user_id": E.uid}
    E.mk(cap.CapacitySetting, ds)
    cw_d = {"employee_id": eid, "week_start": W1, "other_percent": 30}
    cw = E.mk(cap.CapacityWeek, cw_d | {"confirmed_by_user_id": E.uid})
    fcs, uns = [], []
    MO, AA = FS.MANAGER_OVERRIDE, FS.AGENT_AUTO
    for w, p_, sr in ((W1, 50, MO), (W2, 40, AA), (W4, 55, MO)):
        df = {"employee_id": eid, "week_start": w, "forecast_other_percent": p_}
        fcs.append(E.mk(CF, df | {"source": sr, "basis_summary": "f"}))
    for d1, d2 in ((0, 1), (7, 13), (19, 20)):
        du = {"employee_id": eid, "start_date": W1 + timedelta(days=d1)}
        du |= {"end_date": W1 + timedelta(days=d2), "created_by_user_id": E.uid}
        uns.append(E.mk(CU, du))

    lvls = ("needs_support", "routine", "independent_complex")
    sv_d = {"version": 1, "status": capm.SchemaStatus.ACTIVE}
    sv = E.mk(capm.CapabilitySchemaVersion, sv_d)
    rb = {"levels": [{"key": k, "label": k, "description": k} for k in lvls]}
    cd_d = {"schema_version_id": sv.id, "key": "backend_api", "name": "B"}
    cd = E.mk(capm.CapabilityDefinition, cd_d | {"level_rubric": rb})
    dt = lambda dy: datetime(2026, 11, dy, 10, 0, tzinfo=UTC)  # noqa: E731
    t1, t2, ES, AF = dt(20), dt(25), em.EvidenceStatus, em.ASSIGNMENT_FEEDBACK_SOURCE
    be: dict[str, Any] = {"subject_employee_id": eid, "content": {"s": 1}}
    be |= {"kind": em.EvidenceKind.SELF_REPORT, "provenance": {}}
    be |= {"visibility": em.Visibility.RESTRICTED}
    evs = []
    for s_, r_, dt_, st_ in (
        ("chat", "c1", t1, ES.ACTIVE),
        (AF, "f1", t2, ES.ACTIVE),
        ("jira", "j1", t2, ES.RETRACTED),
    ):
        de = be | {"source": s_, "source_ref": r_, "title": r_, "occurred_at": dt_}
        evs.append(E.mk(EV, de | {"status": st_, "content_hash": r_}).id)
    E.pv(eid, sv.id, cd.id, 1, "needs_support", "tentative", [])
    E.pv(eid, sv.id, cd.id, 2, "routine", "confirmed", evs)
    rk = {"subject_employee_id": eid, "origin": crm.RequestOrigin.MANUAL}
    rk |= {"status": crm.RequestStatus.DRAFT, "author": {"actor_type": "user"}}
    rq = E.mk(crm.ProfileChangeRequest, rk)
    ik = {"request_id": rq.id, "position": 0, "op": crm.ChangeOp.ADD}
    ik |= {"capability_definition_id": cd.id, "after": {"level": "independent_complex"}}
    E.mk(crm.ChangeItem, ik)
    (gid, wid) = E.gw("G")
    cmt = E.cmt(gid, wid, eid, 15)
    patch = E.patch(gid, [_up(u(), eid, wid, 20, W2)], NOW + timedelta(hours=12))

    g = E.load(W1, W4)
    p, po = g.person(str(eid)), g.person(str(off_id))
    assert p and p.active and p.organization_meta == (("department_id", str(E.did)),)
    assert po and not po.active and po.organization_meta == ()
    a1, a2, a3, a4 = (g.availability_for_week(str(eid), w) for w in (W1, W2, W3, W4))
    assert a1 and (a1.effective_other(), a1.capacity_percent) == ((30, False), 60)
    assert (a1.regular_cap_percent, a1.elastic_cap_percent) == (75, 100)
    assert a1.effective_regular_cap() == 60
    assert a2 and (a2.effective_other(), a2.source) == ((40, True), "agent_auto")
    assert a4 and (a4.effective_other(), a4.source) == ((55, True), "manager_override")
    assert a3 and (a3.source, a3.effective_other()) == ("unconfirmed", (None, False))
    assert a3.other_percent is None and a3.forecast_other_percent is None
    assert a2.capacity_percent == 0 and a3.capacity_percent == 100
    assert g.capability_levels == lvls and len(p.capabilities) == 1
    c = p.capabilities[0]
    assert (c.key, c.level, c.status) == ("backend_api", "routine", "confirmed")
    assert c.evidence_count == 1 and c.latest_evidence_at == t1
    src = Path(graph_store.__file__).read_text(encoding="utf-8")
    fns = [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)]
    fn_lc = next(n for n in fns if n.name == "_load_caps")
    bad_f = {"content", "statement", "explanation", "title"}
    for n in ast.walk(fn_lc):
        if isinstance(n, ast.Attribute):
            assert n.attr not in bad_f
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            assert not any(b in n.value for b in bad_f)
        elif isinstance(n, ast.Call):
            if getattr(n.func, "id", "") in ("select", "sa_select"):
                assert [getattr(a, "id", None) for a in n.args] not in (["PV"], ["E"])
    assert "ProfileChangeRequest" not in src and "ChangeItem" not in src

    fp = graph_store.compute_graph_fingerprint
    fp0 = fp(g)
    wa_r = lambda x: tuple(reversed(x.weekly_availability))  # noqa: E731
    rp = tuple(replace(x, weekly_availability=wa_r(x)) for x in reversed(g.people))
    rg, rw, rr, rc = (
        g.goals[::-1],
        g.works[::-1],
        g.relations[::-1],
        g.commitments[::-1],
    )
    assert fp(WorldGraph(rp, rg, rw, rr, rc, lvls)) == fp0
    seen = {fp0}
    for obj, attr, val in (
        (cw, "other_percent", 35),
        (fcs[1], "forecast_other_percent", 45),
        (uns[0], "end_date", W1 + timedelta(days=2)),
        (cmt, "allocation_percent", 25),
        (patch, "hold_expires_at", NOW - timedelta(seconds=1)),
    ):
        setattr(obj, attr, val)
        tx_db.flush()
        nxt = fp(E.load(W1, W4))
        assert nxt not in seen
        seen.add(nxt)
    E.pv(eid, sv.id, cd.id, 3, "independent_complex", "confirmed", evs)
    assert fp(E.load(W1, W4)) not in seen


def test_g4_g5_g7_holds_history_and_tenant_isolation(tx_db: Session) -> None:
    A, B = _Env(tx_db, "A"), _Env(tx_db, "B")
    ea, eb, ec, ed = (A.emp(n) for n in ("A", "B", "C", "D"))
    eb1, eb2 = B.emp("B1"), B.emp("B2")
    ta = A.mk(Task, {"source": "jira", "external_key": "OP-1", "title": "T1"}).id
    tb = B.mk(Task, {"source": "jira", "external_key": "B-1", "title": "TB"}).id
    (ga1, w1), (ga2, wa2), (gb, wb) = A.gw("G1"), A.gw("G2", W1, W2), B.gw("GB", W1, W2)
    dw2 = {"goal_id": ga1, "title": "W2", "window_start": W2, "window_end": W3}
    w2 = A.mk(cm.CollabWork, dw2).id
    wb_d = {"action": "d", "occurred_at": NOW, "source": "jira"}
    for i, (eid, tid) in enumerate(((ea, ta), (eb, ta), (ea, None), (ed, None))):
        A.mk(
            WorkEvent,
            wb_d | {"actor_employee_id": eid, "task_id": tid, "source_ref": f"e{i}"},
        )
    for i, eid in enumerate((eb1, eb2)):
        B.mk(
            WorkEvent,
            wb_d | {"actor_employee_id": eid, "task_id": tb, "source_ref": f"b{i}"},
        )
    c1 = A.cmt(ga1, w1, eb, 20)
    c2 = A.cmt(ga1, w2, ec, 20)
    A.cmt(ga1, w1, ed, 20, False)
    ca2, _ = A.cmt(ga2, wa2, ea, 30), B.cmt(gb, wb, eb1, 40)
    rk_w, dk = cm.RelationKind.WORK_DEPENDENCY, cm.DependencyKind.START_TO_START
    r1 = {"goal_id": ga1, "relation_kind": rk_w, "dependency_kind": dk}
    A.mk(cm.CollabRelation, r1 | {"source_work_id": w1, "target_work_id": w2})
    rk_p, ck = cm.RelationKind.PERSON_COLLABORATION, cm.CollaborationKind.CO_CREATE
    r2 = {"goal_id": gb, "work_id": wb, "relation_kind": rk_p, "collaboration_kind": ck}
    B.mk(cm.CollabRelation, r2 | {"source_employee_id": eb1, "target_employee_id": eb2})

    ch, cs, ce, sw = u(), u(), u(), u()
    sub = _up(cs, eb, sw, 15, W2)["commitment"]
    nws = [{"work_id": str(sw), "goal_id": str(ga1)}]
    spl = {"op": "split_work", "source_work_id": str(w1), "new_works": nws}
    spl["new_commitments"] = [sub]
    ops = [_up(c1.id, eb, w1, 20, W1), _up(ch, eb, w1, 30, W1), spl]
    p_ok = A.patch(ga1, ops, NOW + timedelta(hours=24))
    A.patch(ga1, [_up(ce, eb, w1, 40, W1)], NOW - timedelta(seconds=1))

    g1 = A.load(goal_ids=[ga1])
    assert {p.person_id for p in g1.people} == {str(ea), str(eb), str(ec), str(ed)}
    assert {g.goal_id for g in g1.goals} == {str(ga1)} and len(g1.relations) == 1
    assert {w.work_id for w in g1.works} == {str(w1), str(w2)}
    pa, pb, pc, pd = (g1.person(str(x)) for x in (ea, eb, ec, ed))
    assert pa and pb and pc and pd
    assert pa.weekly_availability[0].regular_cap_percent == 70
    assert [c.commitment_id for c in pa.active_commitments] == [str(ca2.id)]
    for px, ex in ((pa, {eb}), (pc, {eb}), (pb, {ea, ec}), (pd, set())):
        assert px.collaboration_history == frozenset(str(x) for x in ex)
    exp_pb = {str(c1.id), f"{cs}::hold::{p_ok.id}"}
    exp_c = {str(c1.id), str(c2.id), str(ca2.id)}
    assert {c.commitment_id for c in pb.active_commitments} == exp_pb
    for kw in ({"exclude_patch_id": p_ok.id}, {"include_pending_holds": False}):
        assert {c.commitment_id for c in A.load(**kw).all_commitments()} == exp_c


def test_week_window_keeps_existing_week_load(tx_db: Session) -> None:
    env = _Env(tx_db, "week-window")
    eid, (gid, wid) = env.emp("A"), env.gw("G", W1, W2)
    for w in (W1, W2):
        cw_d = {"employee_id": eid, "week_start": w, "other_percent": 0}
        env.mk(cap.CapacityWeek, cw_d | {"confirmed_by_user_id": env.uid})
    c, c_sp = env.cmt(gid, wid, eid, 40), env.cmt(gid, wid, eid, 20, True, W1, W2)
    env.patch(gid, [_up(u(), eid, wid, 10, W1, W2)], NOW + timedelta(hours=1))
    friday = W1 + timedelta(days=4)
    g_fri = env.load(friday, friday)
    assert sum(x.allocation_percent for x in g_fri.all_commitments(str(eid))) == 70
    assert g_fri.commitment(str(c.id)) and g_fri.commitment(str(c_sp.id))
    g_w2 = env.load(W2, W2)
    assert g_w2.availability_for_week(str(eid), W1) is not None
    assert g_w2.availability_for_week(str(eid), W2) is not None


def test_adjustment_hold_reserves_increment_and_migration(tx_db: Session) -> None:
    env = _Env(tx_db, "adjustment")
    ea, eb = env.emp("A"), env.emp("B")
    gid, wid = env.gw("G", W1, W2)
    c = env.cmt(gid, wid, ea, 20)
    p = env.patch(gid, [_up(c.id, ea, wid, 50, W1)], NOW + timedelta(hours=1))
    held, plain = env.load(W1, W2), env.load(W1, W2, exclude_patch_id=p.id)

    def _s(g: WorldGraph, pid: UUID) -> int:
        return sum(x.allocation_percent for x in g.all_commitments(str(pid)))

    assert _s(held, ea) == 50 and _s(plain, ea) == 20
    # NERE-2712: only pending-hold delta edges are flagged and projected as hold_percent
    assert sorted(x.is_hold for x in held.all_commitments(str(ea))) == [False, True]
    assert not any(x.is_hold for x in plain.all_commitments(str(ea)))
    rows = {(r.person_id, r.week_start): r for r in project_workload(held).person_weeks}
    assert (
        rows[(str(ea), W1)].hold_percent,
        rows[(str(ea), W1)].committed_work_percent,
    ) == (30, 50)
    assert all(r.hold_percent == 0 for r in project_workload(plain).person_weeks)
    fp = graph_store.compute_graph_fingerprint
    assert fp(held) != fp(plain)
    env.patch(gid, [_up(c.id, eb, wid, 35, W2)], NOW + timedelta(hours=1))
    moved = env.load(W1, W2, exclude_patch_id=p.id)
    assert _s(moved, ea) == 20 and _s(moved, eb) == 35


def test_pending_hold_rejects_foreign_person_or_wrong_goal_work(tx_db: Session) -> None:
    A, B = _Env(tx_db, "HA"), _Env(tx_db, "HB")
    ea, eb, nw_bad = A.emp("A"), B.emp("B"), u()
    (ga1, wa1), (ga2, wa2), (_, wb) = A.gw("G1"), A.gw("G2"), B.gw("GB")
    c_g2, c_g2_x = A.cmt(ga2, wa2, ea, 20), A.cmt(ga2, wa2, ea, 10, False)
    nw_d = {"work_id": str(nw_bad), "goal_id": str(ga2)}
    spoof_w = {"work_id": str(wa2), "goal_id": str(ga1)}
    pts = ((eb, wa1), (ea, wb), (ea, wa2), (ea, u()), (ea, nw_bad))
    bad_ops: list[dict[str, object]] = [
        {"op": "add_work", "work": nw_d},
        {"op": "add_work", "work": spoof_w},
        _up(c_g2.id, ea, wa1, 50, W1),
        _up(c_g2_x.id, ea, wa1, 30, W1),
    ]
    bad_ops.extend(_up(u(), p, w, 25, W1) for p, w in pts)
    p_bad = A.patch(ga1, bad_ops, NOW + timedelta(hours=1))
    g_held, g_plain = A.load(), A.load(exclude_patch_id=p_bad.id)
    assert [c.commitment_id for c in g_held.all_commitments()] == [str(c_g2.id)]
    assert g_held.all_commitments()[0].allocation_percent == 20
    fp = graph_store.compute_graph_fingerprint
    assert fp(g_held) == fp(g_plain)


def test_compatible_rubrics_and_cycle_conflict(tx_db: Session) -> None:
    env = _Env(tx_db, "rubric-order")
    sv_d = {"version": 1, "status": capm.SchemaStatus.ACTIVE}
    sv = env.mk(capm.CapabilitySchemaVersion, sv_d)
    for pos, keys in enumerate((("low", "high"), ("low", "mid", "high"))):
        cd = {"schema_version_id": sv.id, "key": f"c{pos}", "name": f"c{pos}"}
        rb = {"levels": [{"key": k} for k in keys]}
        env.mk(capm.CapabilityDefinition, cd | {"position": pos, "level_rubric": rb})
    be = env.emp("Bad")
    pv_d = {"subject_employee_id": be, "revision": 1, "schema_version_id": sv.id}
    pv_d |= {"snapshot": {"claims": "bad"}, "published_at": NOW}
    env.mk(ProfileVersion, pv_d | {"published_by": {"actor_type": "user"}})
    g = env.load()
    assert g.capability_rank("low") < g.capability_rank("mid")
    assert g.capability_rank("mid") < g.capability_rank("high")
    cyc = {"schema_version_id": sv.id, "key": "cyc", "name": "C", "position": 2}
    cyc_rb = {"levels": [{"key": "high"}, {"key": "low"}]}
    env.mk(capm.CapabilityDefinition, cyc | {"level_rubric": cyc_rb})
    with pytest.raises(ValueError, match="Incompatible capability level rubrics"):
        env.load()


def test_cb3_pending_holds_shift_work_delay_and_cascading_removals(
    tx_db: Session,
) -> None:
    env = _Env(tx_db, "CB3")
    ea, eb = env.emp("Alice"), env.emp("Bob")
    gid, w1 = env.gw("G", W1, W4)
    w2 = env.mk(
        cm.CollabWork,
        {"goal_id": gid, "title": "W2", "window_start": W1, "window_end": W4},
    ).id
    c_f = env.cmt(gid, w1, ea, 20, s=W1, ed=W1)
    c_mw = env.cmt(gid, w2, eb, 25, s=W1, ed=W2 + timedelta(days=6))

    # Pure ShiftWorkWindow & work_delay on formal commitments add conservative holds on new weeks only
    p_sh = env.patch(
        gid,
        [{"op": "shift_work_window", "work_id": str(w1), "delta_days": 7}],
        NOW + timedelta(hours=12),
    )
    p_dl = env.patch(
        gid,
        [
            {
                "op": "inject_rt_feedback",
                "kind": "work_delay",
                "work_id": str(w2),
                "delay_days": 7,
            }
        ],
        NOW + timedelta(hours=12),
    )
    # shift_commitments=False produces no hold
    env.patch(
        gid,
        [
            {
                "op": "shift_work_window",
                "work_id": str(w1),
                "delta_days": 14,
                "shift_commitments": False,
            }
        ],
        NOW + timedelta(hours=12),
    )

    g = env.load(W1, W4)
    pa, pb = g.person(str(ea)), g.person(str(eb))
    assert pa and pb
    assert {
        (c.commitment_id, c.start_date, c.allocation_percent)
        for c in pa.active_commitments
    } == {
        (str(c_f.id), W1, 20),
        (f"{c_f.id}::hold::{p_sh.id}::{W2.isoformat()}", W2, 20),
    }
    assert {
        (c.commitment_id, c.start_date, c.allocation_percent)
        for c in pb.active_commitments
    } == {
        (str(c_mw.id), W1, 25),
        (f"{c_mw.id}::hold::{p_dl.id}::{W3.isoformat()}", W3, 25),
    }
    # Window-filtered load starting at W2 still surfaces the shifted hold landing in W2
    g_w2 = env.load(W2, W3)
    pa_w2 = g_w2.person(str(ea))
    assert pa_w2 and any(
        c.commitment_id == f"{c_f.id}::hold::{p_sh.id}::{W2.isoformat()}"
        for c in pa_w2.active_commitments
    )

    # Intra-patch Upsert+Shift uses shifted week only; Upsert+RemoveWork / MergeWorks / RemoveCommitment leave zero ghosts
    nw_id, m_id = u(), u()
    p_combo = env.patch(
        gid,
        [
            {
                "op": "add_work",
                "work": {
                    "work_id": str(nw_id),
                    "goal_id": str(gid),
                    "title": "NW",
                    "deliverable": "D",
                    "window_start": W1.isoformat(),
                    "window_end": W3.isoformat(),
                },
            },
            _up("tmp-shift", ea, nw_id, 15, W1),
            {"op": "shift_work_window", "work_id": str(nw_id), "delta_days": 14},
            _up("tmp-rmw", eb, w1, 30, W1),
            {"op": "remove_work", "work_id": str(w1)},
            _up("tmp-rmc", eb, w2, 30, W1),
            {"op": "remove_commitment", "commitment_id": "tmp-rmc"},
            {
                "op": "merge_works",
                "source_work_ids": [str(w2), str(nw_id)],
                "merged_work": {
                    "work_id": str(m_id),
                    "goal_id": str(gid),
                    "title": "M",
                    "deliverable": "D",
                    "window_start": W1.isoformat(),
                    "window_end": W4.isoformat(),
                },
                "new_commitments": [_up("tmp-keep", ea, m_id, 10, W4)["commitment"]],
            },
        ],
        NOW + timedelta(hours=12),
    )
    g_combo = env.load(W1, W4, exclude_patch_id=None)
    # p_combo dropped nw_id via merge_works -> tmp-shift is gone, only tmp-keep remains from p_combo
    combo_ids = {
        c.commitment_id
        for c in g_combo.all_commitments()
        if str(p_combo.id) in c.commitment_id
    }
    assert combo_ids == {f"tmp-keep::hold::{p_combo.id}"}

    # Upsert then ShiftWorkWindow without subsequent removal holds shifted week only
    p_up_sh = env.patch(
        gid,
        [
            _up("tmp-moved", ea, w2, 12, W1),
            {"op": "shift_work_window", "work_id": str(w2), "delta_days": 14},
        ],
        NOW + timedelta(hours=12),
    )
    g_up_sh = env.load(W1, W4, exclude_patch_id=p_combo.id)
    moved = [
        c
        for c in g_up_sh.all_commitments(str(ea))
        if c.commitment_id == f"tmp-moved::hold::{p_up_sh.id}"
    ]
    assert len(moved) == 1 and moved[0].start_date == W3 and moved[0].end_date == W3


def test_cb4_cross_goal_temp_commitment_id_namespace_isolation(
    tx_db: Session,
) -> None:
    env = _Env(tx_db, "CB4")
    ea = env.emp("Alice")
    (ga1, w1), (ga2, w2) = env.gw("G1", W1, W3), env.gw("G2", W1, W3)
    p1 = env.patch(ga1, [_up("tmp-c1", ea, w1, 30, W1)], NOW + timedelta(hours=12))
    p2 = env.patch(ga2, [_up("tmp-c1", ea, w2, 25, W1)], NOW + timedelta(hours=12))
    p3 = env.patch(ga1, [_up("tmp-c1", ea, w1, 10, W1)], NOW + timedelta(hours=12))

    g_g1 = env.load(W1, W3, goal_ids=[ga1])
    pa = g_g1.person(str(ea))
    assert pa is not None
    assert {c.commitment_id for c in pa.active_commitments} == {
        f"tmp-c1::hold::{p1.id}",
        f"tmp-c1::hold::{p2.id}",
        f"tmp-c1::hold::{p3.id}",
    }
    assert "tmp-c1" not in {c.commitment_id for c in g_g1.all_commitments()}
    assert {c.commitment_id for c in g_g1.commitments} == {
        f"tmp-c1::hold::{p1.id}",
        f"tmp-c1::hold::{p3.id}",
    }
    assert sum(c.allocation_percent for c in pa.active_commitments) == 65


def test_cb4_uuid_draft_hold_has_patch_namespace(tx_db: Session) -> None:
    env = _Env(tx_db, "CB4-uuid")
    ea = env.emp("Alice")
    gid, wid = env.gw("G")
    cid = u()
    p = env.patch(gid, [_up(cid, ea, wid, 20, W1)], NOW + timedelta(hours=12))
    for kwargs in ({}, {"goal_ids": [gid]}):
        person = env.load(**kwargs).person(str(ea))
        assert person is not None
        assert {c.commitment_id for c in person.active_commitments} == {
            f"{cid}::hold::{p.id}"
        }


@pytest.mark.parametrize("kind", ["split_work", "merge_works"])
def test_scoped_holds_keep_nested_allocations(tx_db: Session, kind: str) -> None:
    env = _Env(tx_db, "nested-holds")
    employee = env.emp("Member")
    target, _ = env.gw("Target")
    external, source = env.gw("External")
    work = {
        "goal_id": external,
        "title": "Second",
        "window_start": W1,
        "window_end": W3,
    }
    other = env.mk(cm.CollabWork, work).id
    new_id = u()
    new_work = {
        "goal_id": str(external),
        "work_id": str(new_id),
        "title": "New",
        "deliverable": "",
        "window_start": W1.isoformat(),
        "window_end": W3.isoformat(),
    }
    if kind == "split_work":
        op = {"source_work_id": str(source), "new_works": [new_work]}
    else:
        op = {"source_work_ids": [str(source), str(other)], "merged_work": new_work}
    reserved = _up(u(), employee, new_id, 30, W1)["commitment"]
    env.patch(
        external,
        [{"op": kind, **op, "new_commitments": [reserved]}],
        NOW + timedelta(hours=1),
    )
    kw = {"valid_employee_ids": [employee], "goal_ids": [target], "now": NOW}
    full = graph_store.load_pending_holds(tx_db, env.oid, **kw)
    scoped = graph_store.load_pending_holds(tx_db, env.oid, scoped_only=True, **kw)
    assert [h.edge.allocation_percent for h in full] == [30]
    assert scoped == full
