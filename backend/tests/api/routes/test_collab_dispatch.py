"""Tests for Agent dispatch engine: C1-C5 counterexamples, invariants, and VisibilityPolicy."""

from __future__ import annotations

import concurrent.futures
from collections.abc import Generator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, func, select

from app.authz.principal import Principal
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capacity import models as cap
from app.domains.collab import dispatch_engine as de
from app.domains.collab import models as cm
from app.domains.inbox.models import InboxItem
from app.domains.org import models as om
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

_WK1 = date.today() + timedelta(days=7 - date.today().weekday())
D1, D2 = _WK1, _WK1 + timedelta(days=11)


@dataclass(frozen=True, slots=True)
class _Ref:
    uid: UUID
    eid: UUID
    name: str
    hdr: dict[str, str]


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid = uuid4(), uuid4()
        self.da, self.db_ = uuid4(), uuid4()
        self.refs: dict[str, _Ref] = {}
        self.pa, self.pb, self.pc, self.fproj = uuid4(), uuid4(), uuid4(), uuid4()
        self.w_wake, self.w_blk, self.w_ov, self.w_reb, self.w_c_wake = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )


def _u(
    db: Session,
    oid: UUID,
    did: UUID,
    nm: str,
    r: om.Role | None = None,
    rd: UUID | None = None,
) -> _Ref:
    uid, eid, ml = uuid4(), uuid4(), f"d-{uuid4().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
    db.flush()
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if r:
        db.add(om.RoleGrant(org_id=oid, membership_id=mem.id, role=r, department_id=rd))
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return _Ref(uid, eid, nm, {"Authorization": f"Bearer {tok}"})


def _wk(
    db: Session,
    oid: UUID,
    gid: UUID,
    wid: UUID,
    title: str,
    st: cm.WorkStatus,
    ws: date = D1,
    we: date = D2,
) -> None:
    db.add(
        cm.CollabWork(
            id=wid,
            org_id=oid,
            goal_id=gid,
            title=title,
            window_start=ws,
            window_end=we,
            status=st,
        )
    )


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_u = set(db.exec(select(User.id)).all())
        for oid, sl, nm in ((e.oid, "dp", "DispatchOrg"), (e.foid, "df", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D, CS = om.Department, cap.CapacitySetting
        df = D(org_id=e.foid, name="FD")
        db.add_all(
            [
                D(org_id=e.oid, id=e.da, name="A"),
                D(org_id=e.oid, id=e.db_, name="B"),
                df,
            ]
        )
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        for k, oid, did, nm, r, rd in (
            ("admin", e.oid, e.da, "管理员甲", A, None),
            ("mgr", e.oid, e.da, "部门A经理", M, e.da),
            ("mgr_b", e.oid, e.db_, "部门B经理", M, e.db_),
            ("ea", e.oid, e.da, "同部员工丙", None, None),
            ("ea2", e.oid, e.da, "同部员工己", None, None),
            ("eb", e.oid, e.db_, "跨部员工丁", None, None),
            ("for", e.foid, df.id, "外租户戊", A, None),
        ):
            e.refs[k] = _u(db, oid, did, nm, r, rd)
        for oid, rk in ((e.oid, "admin"), (e.foid, "for")):
            db.add(
                CS(
                    org_id=oid,
                    enabled=True,
                    visibility_mode=cap.VisibilityMode.OPEN,
                    updated_by_user_id=e.refs[rk].uid,
                )
            )
        db.flush()
        for rk in ("mgr", "ea", "ea2", "eb"):
            for i in range(5):
                db.add(
                    cap.CapacityWeek(
                        org_id=e.oid,
                        employee_id=e.refs[rk].eid,
                        week_start=_WK1 + timedelta(days=7 * i),
                        other_percent=0,
                        confirmed_by_user_id=e.refs["admin"].uid,
                    )
                )
        CG, GS, WS = cm.CollabGoal, cm.GoalStatus.ACTIVE, cm.WorkStatus
        for gid, oid, ttl, uid, did in (
            (e.pa, e.oid, "项目A", e.refs["mgr"].uid, e.da),
            (e.pb, e.oid, "项目B", e.refs["mgr_b"].uid, e.db_),
            (e.pc, e.oid, "项目C", e.refs["mgr"].uid, e.da),
            (e.fproj, e.foid, "外项目", e.refs["for"].uid, df.id),
        ):
            db.add(
                CG(
                    id=gid,
                    org_id=oid,
                    title=ttl,
                    target_start=D1,
                    target_end=D2,
                    status=GS,
                    owner_user_id=uid,
                    context_department_id=did,
                )
            )
        db.flush()
        w_done, w_prog, w_b, w_c_done = uuid4(), uuid4(), uuid4(), uuid4()
        d_mid, d_end = D1 + timedelta(days=2), D1 + timedelta(days=5)
        for gid, wid, ttl, st, ws, we in (
            (e.pa, w_done, "上游已完成", WS.DONE, D1, d_mid),
            (e.pa, w_prog, "上游进行中", WS.IN_PROGRESS, D1, d_mid),
            (e.pa, e.w_wake, "可唤醒下游", WS.OPEN, D1 + timedelta(days=3), d_end),
            (e.pa, e.w_blk, "仍阻塞下游", WS.OPEN, D1 + timedelta(days=3), d_end),
            (e.pa, e.w_ov, "关键卡点工作", WS.IN_PROGRESS, D1, D2 + timedelta(days=4)),
            (e.pa, e.w_reb, "非关键分流工作", WS.IN_PROGRESS, D1, d_mid),
            (e.pb, w_b, "跨部空闲基线", WS.IN_PROGRESS, D1, D2),
            (e.pc, w_c_done, "C前置完成", WS.DONE, D1, d_mid),
            (e.pc, e.w_c_wake, "C下游待唤醒", WS.OPEN, D1 + timedelta(days=3), d_end),
        ):
            _wk(db, e.oid, gid, wid, ttl, st, ws, we)
        db.flush()
        for gid, src, dst in (
            (e.pa, w_done, e.w_wake),
            (e.pa, w_done, e.w_blk),
            (e.pa, w_prog, e.w_blk),
            (e.pc, w_c_done, e.w_c_wake),
        ):
            _rel(db, e.oid, gid, src, dst)
        for gid, wid, rk, pct, ws, we in (
            (e.pa, e.w_wake, "mgr", 20, D1 + timedelta(days=3), d_end),
            (e.pa, e.w_wake, "ea", 20, D1 + timedelta(days=3), d_end),
            (e.pa, e.w_ov, "ea", 40, D1, D2),
            (e.pa, e.w_reb, "ea", 25, D1, d_mid),
            (e.pb, w_b, "eb", 20, D1, D2),
        ):
            _cmt(db, e.oid, gid, wid, e.refs[rk].eid, pct, ws, we)
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
            cleanup_new_users(db, ex_u)
            db.commit()


def _req(
    c: TestClient, env: _Env, r: str, m: str, p: str, oid: UUID | None = None, **kw: Any
) -> httpx.Response:
    return c.request(
        m, f"/api/v1/orgs/{oid or env.oid}/collab{p}", headers=env.refs[r].hdr, **kw
    )


def _js(c: TestClient, env: _Env, r: str, m: str, p: str, **kw: Any) -> Any:
    res = _req(c, env, r, m, p, **kw)
    assert res.status_code == 200
    return res.json()


def _st(c: TestClient, env: _Env, r: str, m: str, p: str, **kw: Any) -> int:
    return _req(c, env, r, m, p, **kw).status_code


def _ov(c: TestClient, env: _Env, r: str, pid: UUID) -> dict[str, Any]:
    return _js(c, env, r, "GET", f"/dispatch-overview?project_id={pid}")


def _act(c: TestClient, env: _Env, r: str, sid: str, op: str) -> httpx.Response:
    return _req(c, env, r, "POST", f"/dispatch-suggestions/{sid}/{op}")


def _goal(
    db: Session,
    oid: UUID,
    gid: UUID,
    ttl: str,
    uid: UUID,
    ws: date,
    we: date,
    did: UUID | None = None,
    st: cm.GoalStatus = cm.GoalStatus.ACTIVE,
) -> None:
    db.add(
        cm.CollabGoal(
            id=gid,
            org_id=oid,
            title=ttl,
            target_start=ws,
            target_end=we,
            status=st,
            owner_user_id=uid,
            context_department_id=did,
        )
    )


def _patch_cmts(db: Session, sid: str) -> tuple[cm.CollabPatch, list[dict[str, Any]]]:
    sug = db.get(cm.CollabDispatchSuggestion, UUID(sid))
    assert sug is not None
    p = db.get(cm.CollabPatch, UUID(str(sug.action_payload["patch_id"])))
    assert p is not None
    return p, [
        op["commitment"]
        for op in p.ops
        if op.get("op") == "upsert_commitment"
        and isinstance(op.get("commitment"), dict)
    ]  # type: ignore[index,misc]


def _rel(db: Session, oid: UUID, gid: UUID, src: UUID, dst: UUID) -> None:
    db.add(
        cm.CollabRelation(
            org_id=oid,
            goal_id=gid,
            relation_kind=cm.RelationKind.WORK_DEPENDENCY,
            source_work_id=src,
            target_work_id=dst,
            dependency_kind=cm.DependencyKind.FINISH_TO_START,
        )
    )


def _cmt(
    db: Session,
    oid: UUID,
    gid: UUID,
    wid: UUID,
    eid: UUID,
    pct: int,
    ws: date,
    we: date,
    cid: UUID | None = None,
) -> None:
    db.add(
        cm.CollabCommitment(
            id=cid or uuid4(),
            org_id=oid,
            goal_id=gid,
            work_id=wid,
            employee_id=eid,
            allocation_percent=pct,
            start_date=ws,
            end_date=we,
        )
    )


def _inb(db: Session, oid: UUID, aid: UUID) -> list[InboxItem]:
    return list(
        db.exec(
            select(InboxItem).where(InboxItem.org_id == oid, InboxItem.target_id == aid)
        ).all()
    )


def _audits(c: TestClient, env: _Env, r: str, pid: UUID) -> list[dict[str, Any]]:
    return _js(c, env, r, "GET", f"/dispatch-audits?project_id={pid}")["items"]  # type: ignore[no-any-return]


def _vis(db: Session, oid: UUID, mode: cap.VisibilityMode) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.visibility_mode = mode
    db.add(row)
    db.commit()


@pytest.mark.unit
@pytest.mark.parametrize("kind", list(cm.DispatchSuggestionKind))
def test_dispatch_whitelist_and_clamp_invariants(
    kind: cm.DispatchSuggestionKind,
) -> None:
    assert (kind in de.AUTO_EXECUTE_WHITELIST) is (
        kind == cm.DispatchSuggestionKind.WAKE_DOWNSTREAM
    )
    assert len(de.AUTO_EXECUTE_WHITELIST) == 1
    proj = cm.CollabGoal(
        org_id=uuid4(),
        title="P",
        target_start=date(2026, 1, 5),
        target_end=date(2026, 1, 20),
        owner_user_id=uuid4(),
    )
    for ws, we in (
        (date(2026, 1, 1), date(2026, 1, 15)),
        (date(2026, 2, 1), date(2026, 2, 5)),
    ):
        s, e = de._clamp(ws, we, proj)
        assert s <= e


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caps", "unknown", "cancelled_od", "expected", "exp_free"),
    [
        ((20, 70), False, False, "full", 0),
        ((70, 70), True, False, "blocked", 0),
        ((70, 70), False, True, "free", 100),
    ],
)
def test_load_dot_weekly_cap(
    caps: tuple[int, int],
    unknown: bool,
    cancelled_od: bool,
    expected: str,
    exp_free: int,
) -> None:
    d, oid, uid, eid = date(2026, 1, 5), uuid4(), uuid4(), uuid4()
    end = d + timedelta(days=13)
    p = Principal(ActorKind.USER, oid, uid, eid, True, frozenset())
    g = cm.CollabGoal(
        org_id=oid, owner_user_id=uid, title="P", target_start=d, target_end=end
    )
    e = om.Employee(org_id=oid, id=eid, display_name="E")
    w = cm.CollabWork(
        org_id=oid,
        goal_id=g.id,
        title="W",
        window_start=d - timedelta(days=7) if cancelled_od else d,
        window_end=d - timedelta(days=1) if cancelled_od else end,
        status=cm.WorkStatus.CANCELLED if cancelled_od else cm.WorkStatus.IN_PROGRESS,
    )
    c = cm.CollabCommitment(
        org_id=oid,
        goal_id=g.id,
        work_id=w.id,
        employee_id=eid,
        allocation_percent=30,
        start_date=d,
        end_date=end,
    )
    rows = {
        (str(eid), d + timedelta(days=7 * i)): de.sc.PersonWeekLoad(
            str(eid),
            d + timedelta(days=7 * i),
            min(30, cap_),
            0,
            30,
            cap_,
            100,
            0 if unknown else max(0, cap_ - 30),
            30 > cap_,
            unknown,
            False,
            30,
            (),
        )
        for i, cap_ in enumerate(caps)
    }
    out = de._proj_loads(
        p,
        de.cp.VisibilityMode.OPEN,
        False,
        [g],
        {g.id: [w]},
        {},
        {g.id: [c]},
        {eid: e},
        {uid: e},
        rows,
        d,
    )[0]
    assert out.member_dots[0].status == expected and out.free_percent == exp_free


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lo", "hi", "exp"), [(7, 11, False), (-7, 4, False), (0, 4, True)]
)
def test_pending_transfer_requires_matching_source_window(
    lo: int, hi: int, exp: bool
) -> None:
    d = date(2026, 1, 12)
    oid, gid, wid, eid, src, cid = [uuid4() for _ in range(6)]
    c = de.sc.CommitmentEdge(
        str(cid), str(src), str(wid), 50, d + timedelta(days=lo), d + timedelta(days=hi)
    )
    row = cm.CollabDispatchSuggestion(
        org_id=oid,
        project_id=gid,
        work_id=wid,
        suggestion_kind=cm.DispatchSuggestionKind.LOAD_REBALANCE,
        fingerprint="p",
        action_summary="rebalance",
        action_payload={
            "candidate_employee_id": str(eid),
            "from_employee_id": str(src),
            "from_commitment_id": str(cid),
            "expected_from_alloc": 50,
            "allocation_percent": 20,
            "start_date": str(d),
            "end_date": str(d + timedelta(days=4)),
        },
    )
    ctx = de._Ctx(
        oid,
        {eid: om.Employee(org_id=oid, id=eid, display_name="E")},
        {},
        {eid: uuid4()},
        de.utc_now(),
    )
    rows = {
        (str(eid), d): de.sc.PersonWeekLoad(
            str(eid), d, 0, 0, 0, 70, 100, 70, False, False, False, 0, ()
        )
    }
    assert (
        de._pending_payload_still_valid(
            row, de.sc.WorldGraph(commitments=(c,)), rows, ctx
        )
        is exp
    )


def _counts(db: Session, oid: UUID) -> tuple[int, int, int]:
    return (
        db.exec(
            select(func.count())
            .select_from(cm.CollabPatch)
            .where(cm.CollabPatch.org_id == oid)
        ).one(),
        db.exec(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.org_id == oid)
        ).one(),
        db.exec(
            select(func.count()).select_from(InboxItem).where(InboxItem.org_id == oid)
        ).one(),
    )


def test_rebalance_requires_other_project(env: _Env, db: Session) -> None:
    mgr = env.refs["mgr"]
    proj = db.get(cm.CollabGoal, env.pa)
    assert proj is not None
    emps, u_map = de.queries._people(db, env.oid)
    wbg, rbg, cbg = de._load_data(db, env.oid, [proj])
    ctx = de._Ctx(env.oid, emps, u_map, {mgr.eid: mgr.uid}, de.utc_now())
    cands, _, _ = de._build_candidates(db, ctx, [proj], wbg, rbg, cbg)
    assert not any(c.kind == cm.DispatchSuggestionKind.LOAD_REBALANCE for c in cands)


def test_c1_c2_auto_execute_whitelist_and_blocked_upstream(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, cap.VisibilityMode.DEPARTMENT_SCOPED)
    data = _ov(client, env, "mgr", env.pa)
    eb_nm, eb_id = env.refs["eb"].name, str(env.refs["eb"].eid)
    assert eb_nm not in str(data) and eb_id not in str(data)
    ld = data["project_loads"][0]
    assert ld["full_percent"] + ld["blocked_percent"] + ld["free_percent"] == 100
    sugs = data["suggestions"]
    assert not any(
        s["work_id"] == str(env.w_blk) and s["suggestion_kind"] == "wake_downstream"
        for s in sugs
    )
    assert any(
        s["work_id"] == str(env.w_wake) and s["suggestion_kind"] == "wake_downstream"
        for s in sugs
    )
    reb0 = next(s for s in sugs if s["suggestion_kind"] == "load_rebalance")
    assert (
        reb0["has_redacted_cross_department"] is True
        and eb_id not in reb0["fingerprint"]
    )
    assert any(
        s["suggestion_kind"] == "critical_path_blocker" and s["is_critical"]
        for s in sugs
    )
    reb_db = db.get(cm.CollabDispatchSuggestion, UUID(reb0["id"]))
    assert (
        reb_db is not None and reb_db.action_payload["candidate_employee_id"] == eb_id
    )
    pay0 = dict(reb_db.action_payload)

    tog = _js(
        client,
        env,
        "mgr",
        "PUT",
        f"/projects/{env.pa}/auto-execute",
        json={"enabled": True},
    )
    assert tog["auto_execute_enabled"] is True and tog["auto_executed_count"] == 1
    ov2 = _ov(client, env, "mgr", env.pa)
    assert eb_nm not in str(ov2) and eb_id not in str(ov2)
    wake_s = next(
        s
        for s in ov2["suggestions"]
        if s["work_id"] == str(env.w_wake) and s["suggestion_kind"] == "wake_downstream"
    )
    staff_s = [
        s
        for s in ov2["suggestions"]
        if s["suggestion_kind"] in ("critical_path_blocker", "load_rebalance")
    ]
    assert (
        wake_s["status"] == "auto_executed"
        and staff_s
        and all(s["status"] == "pending" for s in staff_s)
    )
    db.refresh(reb_db)
    assert reb_db.action_payload == pay0

    w_wake_db, w_blk_db = (
        db.get(cm.CollabWork, env.w_wake),
        db.get(cm.CollabWork, env.w_blk),
    )
    assert w_wake_db is not None and w_blk_db is not None
    db.refresh(w_wake_db)
    db.refresh(w_blk_db)
    assert (
        w_wake_db.status == cm.WorkStatus.IN_PROGRESS
        and w_blk_db.status == cm.WorkStatus.OPEN
    )

    aud = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == env.oid,
            AuditEvent.action == "collab.dispatch_auto_executed",
            AuditEvent.target_id == wake_s["id"],
        )
    ).one()
    req_keys = set(
        "action trigger actor affected_projects affected_people before after timestamp mode".split()
    )
    assert (
        aud.actor_type == ActorKind.AGENT
        and aud.details["actor"] == "agent-auto"
        and aud.details["mode"] == "auto"
    )
    assert req_keys <= set(aud.details)
    inb = _inb(db, env.oid, aud.id)
    assert {i.recipient_user_id for i in inb} == {
        env.refs["mgr"].uid,
        env.refs["ea"].uid,
    } and len(inb) == 2
    db.rollback()
    assert all(
        "[自动执行]" in i.message
        and str(aud.id) in i.message
        and i.message_en
        and "[Auto-executed]" in i.message_en
        for i in inb
    )

    items = _audits(client, env, "mgr", env.pa)
    auto_ev = next(
        x for x in items if x["event_action"] == "collab.dispatch_auto_executed"
    )
    tog_ev = next(
        x for x in items if x["event_action"] == "collab.dispatch_auto_toggled"
    )
    assert (
        auto_ev["actor"] == "agent-auto"
        and auto_ev["mode"] == "auto"
        and not auto_ev["has_redacted_cross_department"]
    )
    assert (
        tog_ev["trigger"] == "auto_execute_toggle"
        and not tog_ev["has_redacted_cross_department"]
    )


def test_c3_ignore_silence_restore_and_state_machine(
    env: _Env, client: TestClient
) -> None:
    ov = _ov(client, env, "mgr", env.pc)
    sid = next(
        s["id"]
        for s in ov["suggestions"]
        if s["work_id"] == str(env.w_c_wake)
        and s["suggestion_kind"] == "wake_downstream"
    )
    assert _act(client, env, "mgr", sid, "ignore").json()["status"] == "ignored"
    matches = [
        s
        for s in _ov(client, env, "mgr", env.pc)["suggestions"]
        if s["work_id"] == str(env.w_c_wake)
        and s["suggestion_kind"] == "wake_downstream"
    ]
    assert (
        len(matches) == 1
        and matches[0]["id"] == sid
        and matches[0]["status"] == "ignored"
    )
    assert _act(client, env, "mgr", sid, "adopt").status_code == 409
    assert _act(client, env, "mgr", sid, "restore").json()["status"] == "pending"
    assert _act(client, env, "mgr", sid, "adopt").json()["status"] == "adopted"
    assert _act(client, env, "mgr", sid, "ignore").status_code == 409
    assert _act(client, env, "mgr", sid, "restore").status_code == 409


def test_c4_adopt_staffing_double_adopt_and_dept_redaction(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, cap.VisibilityMode.OPEN)
    ov = _ov(client, env, "admin", env.pa)
    sid = next(
        s["id"]
        for s in ov["suggestions"]
        if s["work_id"] == str(env.w_reb)
        and s["status"] == "pending"
        and s["suggestion_kind"] == "load_rebalance"
    )
    ad = _act(client, env, "admin", sid, "adopt")
    assert ad.status_code == 200 and ad.json()["status"] == "adopted"
    aud_id = UUID(ad.json()["audit_event_id"])
    patch, cmt_ops = _patch_cmts(db, sid)
    assert (
        patch.goal_id == env.pa
        and patch.status == cm.PatchStatus.PENDING
        and len(cmt_ops) == 2
    )
    edges = {op["person_id"]: op["allocation_percent"] for op in cmt_ops}
    assert (
        edges.get(str(env.refs["eb"].eid)) == 20
        and edges.get(str(env.refs["ea"].eid)) == 5
    )
    meta = next(op for op in patch.ops if op.get("op") == "patch_meta")
    assert env.refs["ea"].name not in str(meta.get("note", "")) and env.refs[
        "eb"
    ].name not in str(meta.get("note", ""))

    aud = db.get(AuditEvent, aud_id)
    assert (
        aud is not None
        and aud.action == "collab.dispatch_adopted"
        and aud.actor_type == ActorKind.USER
    )
    assert (
        aud.details["actor"] == env.refs["admin"].name
        and aud.details["mode"] == "suggest"
        and aud.details["trigger"] == "load_rebalance"
    )
    assert (
        set(aud.details["affected_projects"]) == {str(env.pa), str(env.pb)}
        and aud.details["after"]["status"] == "pending"
    )  # type: ignore[arg-type,index]
    assert (
        len(aud.details["before"]["commitments"]) == 2
        and len(aud.details["after"]["commitments"]) == 2
    )  # type: ignore[arg-type,index]

    cnts = _counts(db, env.oid)
    assert (
        _act(client, env, "admin", sid, "adopt").status_code == 409
        and _counts(db, env.oid) == cnts
    )

    inb = _inb(db, env.oid, aud_id)
    assert {i.recipient_user_id for i in inb} == {
        env.refs["mgr"].uid,
        env.refs["mgr_b"].uid,
        env.refs["ea"].uid,
        env.refs["eb"].uid,
    } and len(inb) == 4

    _vis(db, env.oid, cap.VisibilityMode.DEPARTMENT_SCOPED)
    eb_nm, eb_id = env.refs["eb"].name, str(env.refs["eb"].eid)
    s_m = next(
        x for x in _ov(client, env, "mgr", env.pa)["suggestions"] if x["id"] == sid
    )
    ev_m = next(
        x for x in _audits(client, env, "mgr", env.pa) if UUID(x["id"]) == aud_id
    )
    for rec in (s_m, ev_m):
        assert (
            rec["has_redacted_cross_department"] is True
            and eb_nm not in str(rec)
            and eb_id not in str(rec)
        )


def _wsts(db: Session, oid: UUID) -> dict[UUID, cm.WorkStatus]:
    return {
        w.id: w.status
        for w in db.exec(select(cm.CollabWork).where(cm.CollabWork.org_id == oid)).all()
    }


@pytest.mark.parametrize(
    ("role", "method", "suffix", "body", "use_foreign_org", "expected"),
    [
        ("ea", "PUT", "/projects/{pa}/auto-execute", {"enabled": True}, False, 403),
        ("mgr_b", "PUT", "/projects/{pa}/auto-execute", {"enabled": True}, False, 403),
        ("ea", "POST", "/dispatch-suggestions/{sid}/adopt", None, False, 403),
        ("ea", "POST", "/dispatch-suggestions/{sid}/ignore", None, False, 403),
        ("ea", "POST", "/dispatch-suggestions/{sid}/restore", None, False, 403),
        ("mgr_b", "POST", "/dispatch-suggestions/{sid}/adopt", None, False, 403),
        ("for", "POST", "/dispatch-suggestions/{sid}/adopt", None, False, 404),
        ("for", "POST", "/dispatch-suggestions/{sid}/adopt", None, True, 404),
        ("for", "PUT", "/projects/{pa}/auto-execute", {"enabled": True}, True, 404),
    ],
)
def test_c5_permissions_and_cross_tenant_adversarial(
    env: _Env,
    client: TestClient,
    db: Session,
    role: str,
    method: str,
    suffix: str,
    body: dict[str, Any] | None,
    use_foreign_org: bool,
    expected: int,
) -> None:
    q = select(cm.CollabDispatchSuggestion).where(
        cm.CollabDispatchSuggestion.org_id == env.oid
    )
    if (sug := db.exec(q).first()) is None:
        assert (
            _st(client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pa}")
            == 200
        )
        sug = db.exec(q).first()
    proj = db.get(cm.CollabGoal, env.pa)
    assert sug is not None and proj is not None
    before_st, before_auto, w_sts = (
        sug.status,
        proj.auto_execute_enabled,
        _wsts(db, env.oid),
    )
    cnts_o, cnts_f = _counts(db, env.oid), _counts(db, env.foid)
    assert (
        _st(
            client,
            env,
            role,
            method,
            suffix.format(pa=env.pa, sid=sug.id),
            oid=env.foid if use_foreign_org else env.oid,
            json=body,
        )
        == expected
    )
    db.expire_all()
    sug2, proj2 = (
        db.get(cm.CollabDispatchSuggestion, sug.id),
        db.get(cm.CollabGoal, env.pa),
    )
    assert (
        sug2 is not None
        and sug2.status == before_st
        and proj2 is not None
        and proj2.auto_execute_enabled == before_auto
        and _wsts(db, env.oid) == w_sts
    )
    assert _counts(db, env.oid) == cnts_o and _counts(db, env.foid) == cnts_f


def test_duplicate_fs_wake_and_terminal_project(
    env: _Env, client: TestClient, db: Session
) -> None:
    up, down, term_g = uuid4(), uuid4(), uuid4()
    _wk(db, env.oid, env.pc, up, "up", cm.WorkStatus.DONE, D1, D1)
    _wk(
        db,
        env.oid,
        env.pc,
        down,
        "down",
        cm.WorkStatus.OPEN,
        D1 + timedelta(days=1),
        D2,
    )
    db.flush()
    _rel(db, env.oid, env.pc, up, down)
    _rel(db, env.oid, env.pc, up, down)
    _goal(
        db,
        env.oid,
        term_g,
        "Closed",
        env.refs["mgr"].uid,
        D1,
        D2,
        st=cm.GoalStatus.COMPLETED,
    )
    db.commit()
    ov = _ov(client, env, "mgr", env.pc)
    sid = next(s["id"] for s in ov["suggestions"] if s["work_id"] == str(down))
    assert _act(client, env, "mgr", sid, "adopt").status_code == 200
    assert (
        _st(
            client,
            env,
            "mgr",
            "PUT",
            f"/projects/{term_g}/auto-execute",
            json={"enabled": True},
        )
        == 409
    )


def test_staffing_conflict_rollback_and_concurrency(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vis(db, env.oid, cap.VisibilityMode.OPEN)
    d3, d4 = _WK1 + timedelta(days=14), _WK1 + timedelta(days=18)
    pg, w1, w_hold, w_up, w_dn = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    _goal(db, env.oid, pg, "Iso", env.refs["mgr"].uid, d3, d4, did=env.da)
    db.flush()
    _wk(db, env.oid, pg, w1, "IsoReb", cm.WorkStatus.IN_PROGRESS, d3, d4)
    _wk(db, env.oid, pg, w_hold, "IsoHold", cm.WorkStatus.IN_PROGRESS, d3, d4)
    _wk(db, env.oid, pg, w_up, "IsoUp", cm.WorkStatus.DONE, d3, d3)
    _wk(db, env.oid, pg, w_dn, "IsoDn", cm.WorkStatus.OPEN, d3 + timedelta(days=1), d4)
    db.flush()
    _rel(db, env.oid, pg, w_up, w_dn)
    cid = uuid4()
    _cmt(db, env.oid, pg, w1, env.refs["ea"].eid, 50, d3, d4, cid=cid)
    _cmt(db, env.oid, pg, w_hold, env.refs["ea"].eid, 40, d3, d4)
    db.commit()

    mgr_ref = env.refs["mgr"]
    p_mgr = Principal(
        ActorKind.USER, env.oid, mgr_ref.uid, mgr_ref.eid, False, frozenset({env.da})
    )

    def _refresh() -> set[UUID]:
        with Session(engine) as s2:
            out = de.get_dispatch_overview(p_mgr, s2, project_id=pg)
            s2.commit()
            return {s.id for s in out.suggestions}

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        res_sets = [f.result() for f in [pool.submit(_refresh) for _ in range(2)]]
        assert len(res_sets[0]) >= 2 and res_sets[0] == res_sets[1]
    ov = _ov(client, env, "admin", pg)
    reb_sid = next(
        s["id"]
        for s in ov["suggestions"]
        if s["work_id"] == str(w1)
        and s["suggestion_kind"] in ("load_rebalance", "critical_path_blocker")
    )
    wake_sid = next(
        s["id"]
        for s in ov["suggestions"]
        if s["work_id"] == str(w_dn) and s["suggestion_kind"] == "wake_downstream"
    )
    cmt = db.get(cm.CollabCommitment, cid)
    assert cmt is not None
    cmt.start_date, cmt.end_date = d3 + timedelta(days=1), d4 + timedelta(days=1)
    db.add(cmt)
    db.commit()
    cnts0 = _counts(db, env.oid)
    assert (
        _act(client, env, "admin", reb_sid, "adopt").status_code == 409
        and _counts(db, env.oid) == cnts0
    )
    cmt.allocation_percent = 20
    db.add(cmt)
    db.commit()

    d5, d5_s = _WK1 + timedelta(days=21), _WK1 + timedelta(days=22)
    d6, d6_e = _WK1 + timedelta(days=28), _WK1 + timedelta(days=32)
    pg2, w_cr, w2, w2_h, w_ea3 = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    _goal(db, env.oid, pg2, "Wider", env.refs["mgr"].uid, d6, d6_e, did=env.da)
    db.flush()
    _wk(db, env.oid, env.pc, w_ea3, "EaHoldW34", cm.WorkStatus.IN_PROGRESS, d5_s, d6_e)
    _wk(db, env.oid, pg2, w_cr, "WiderCrit", cm.WorkStatus.IN_PROGRESS, d5, d6_e)
    _wk(db, env.oid, pg2, w2, "WiderReb", cm.WorkStatus.IN_PROGRESS, d5_s, d6_e)
    _wk(db, env.oid, pg2, w2_h, "WiderHold", cm.WorkStatus.IN_PROGRESS, d6, d6_e)
    db.flush()
    _cmt(db, env.oid, env.pc, w_ea3, env.refs["ea"].eid, 30, d5_s, d6_e)
    _cmt(db, env.oid, env.pc, w_ea3, env.refs["mgr"].eid, 30, d5_s, d6_e)
    _cmt(db, env.oid, pg2, w2, env.refs["ea2"].eid, 50, d5_s, d6_e)
    _cmt(db, env.oid, pg2, w2_h, env.refs["ea2"].eid, 40, d6, d6_e)
    db.commit()
    sid2w = next(
        s["id"]
        for s in _ov(client, env, "admin", pg2)["suggestions"]
        if s["work_id"] == str(w2) and s["suggestion_kind"] == "load_rebalance"
    )
    ad2w = _act(client, env, "admin", sid2w, "adopt")
    assert ad2w.status_code == 200, ad2w.text
    _, ops2w = _patch_cmts(db, sid2w)
    d5_i, d6_i = d5_s.isoformat(), d6_e.isoformat()
    assert len(ops2w) == 2 and all(
        op["start_date"] == d5_i and op["end_date"] == d6_i for op in ops2w
    )
    assert {op["person_id"]: op["allocation_percent"] for op in ops2w} == {
        str(env.refs["ea2"].eid): 30,
        str(env.refs["eb"].eid): 20,
    }
    aud2w = db.get(AuditEvent, UUID(ad2w.json()["audit_event_id"]))
    assert aud2w is not None and all(
        c["start_date"] == d5_i and c["end_date"] == d6_i
        for c in aud2w.details["after"]["commitments"]
    )  # type: ignore[index]
    assert aud2w.details["before"]["commitments"][0]["start_date"] == d5_i  # type: ignore[index]
    cnts0 = _counts(db, env.oid)

    monkeypatch.setattr(
        de, "add_item", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    with pytest.raises(RuntimeError, match="boom"):
        _act(client, env, "mgr", wake_sid, "adopt")
    with pytest.raises(RuntimeError, match="boom"):
        _st(
            client,
            env,
            "mgr",
            "PUT",
            f"/projects/{pg}/auto-execute",
            json={"enabled": True},
        )
    db.expire_all()
    w_dn_db, s_dn_db, pg_db = (
        db.get(cm.CollabWork, w_dn),
        db.get(cm.CollabDispatchSuggestion, UUID(wake_sid)),
        db.get(cm.CollabGoal, pg),
    )
    assert w_dn_db is not None and w_dn_db.status == cm.WorkStatus.OPEN
    assert s_dn_db is not None and s_dn_db.status == cm.DispatchSuggestionStatus.PENDING
    assert (
        pg_db is not None
        and pg_db.auto_execute_enabled is False
        and _counts(db, env.oid) == cnts0
    )


@pytest.mark.parametrize(
    "term_st",
    [cm.GoalStatus.COMPLETED, cm.GoalStatus.CANCELLED],
)
def test_complete_work_auth_tenant_state_and_non_human(
    env: _Env, client: TestClient, db: Session, term_st: cm.GoalStatus
) -> None:
    pg_act, pg_term = uuid4(), uuid4()
    w_open, w_done, w_canc, w_term = uuid4(), uuid4(), uuid4(), uuid4()
    _goal(db, env.oid, pg_act, "CWAct", env.refs["mgr"].uid, D1, D2, did=env.da)
    _goal(
        db,
        env.oid,
        pg_term,
        "CWTerm",
        env.refs["mgr"].uid,
        D1,
        D2,
        did=env.da,
        st=term_st,
    )
    db.flush()
    for gid, wid, st in (
        (pg_act, w_open, cm.WorkStatus.OPEN),
        (pg_act, w_done, cm.WorkStatus.DONE),
        (pg_act, w_canc, cm.WorkStatus.CANCELLED),
        (pg_term, w_term, cm.WorkStatus.OPEN),
    ):
        _wk(db, env.oid, gid, wid, f"cw-{wid.hex[:4]}", st, D1, D2)
    db.commit()

    cnts_o, cnts_f, w_sts = (
        _counts(db, env.oid),
        _counts(db, env.foid),
        _wsts(db, env.oid),
    )
    for role, wid, use_foreign_org, expected in (
        ("for", w_open, False, 404),
        ("for", w_open, True, 404),
        ("ea", w_open, False, 403),
        ("mgr_b", w_open, False, 403),
        ("mgr", w_done, False, 409),
        ("mgr", w_canc, False, 409),
        ("mgr", w_term, False, 409),
    ):
        assert (
            _st(
                client,
                env,
                role,
                "POST",
                f"/works/{wid}/complete",
                oid=env.foid if use_foreign_org else env.oid,
            )
            == expected
        )
    with Session(engine) as s:
        for p_bad, exc in (
            (Principal.system_worker(env.oid), de.cp.CollabForbidden),
            (
                Principal(
                    ActorKind.USER,
                    env.foid,
                    env.refs["for"].uid,
                    env.refs["for"].eid,
                    True,
                    frozenset(),
                ),
                de.commit_gate.CollabNotFound,
            ),
        ):
            with pytest.raises(exc):
                de.complete_work(p_bad, s, w_open)
            s.rollback()
        agent_p = Principal.__new__(Principal)
        for k, v in (
            ("actor_type", ActorKind.AGENT),
            ("org_id", env.oid),
            ("user_id", None),
            ("employee_id", None),
            ("is_org_admin", True),
            ("managed_department_ids", frozenset()),
        ):
            object.__setattr__(agent_p, k, v)
        with pytest.raises(de.cp.CollabForbidden):
            de.complete_work(agent_p, s, w_open)
        s.rollback()
    db.expire_all()
    assert (
        _wsts(db, env.oid) == w_sts
        and _counts(db, env.oid) == cnts_o
        and _counts(db, env.foid) == cnts_f
    )
    db.rollback()


@pytest.mark.parametrize("init_st", [cm.WorkStatus.OPEN, cm.WorkStatus.IN_PROGRESS])
def test_complete_work_manual_updates_progress_and_queues_wake(
    env: _Env, client: TestClient, db: Session, init_st: cm.WorkStatus
) -> None:
    pg_id, g_id, w_up, w_dn = uuid4(), uuid4(), uuid4(), uuid4()
    db.add(
        cm.CollabPlanGoal(
            id=pg_id,
            org_id=env.oid,
            kind=cm.PlanGoalKind.OBJECTIVE,
            quarter="2026 Q4",
            title=f"Plan-{init_st.value}",
            owner_user_id=env.refs["mgr"].uid,
        )
    )
    db.flush()
    db.add(
        cm.CollabGoal(
            id=g_id,
            org_id=env.oid,
            title=f"Proj-{init_st.value}",
            target_start=D1,
            target_end=D2,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=env.refs["mgr"].uid,
            context_department_id=env.da,
            plan_goal_id=pg_id,
            auto_execute_enabled=False,
        )
    )
    db.flush()
    _wk(db, env.oid, g_id, w_up, "ManualUp", init_st, D1, D1 + timedelta(days=2))
    _wk(
        db,
        env.oid,
        g_id,
        w_dn,
        "ManualDn",
        cm.WorkStatus.OPEN,
        D1 + timedelta(days=3),
        D2,
    )
    db.flush()
    _rel(db, env.oid, g_id, w_up, w_dn)
    db.commit()

    assert (
        _js(client, env, "mgr", "GET", f"/plan-goals/{pg_id}")["progress_percent"] == 0
    )
    res = _js(client, env, "mgr", "POST", f"/works/{w_up}/complete")
    assert res["id"] == str(w_up) and res["status"] == "done"
    assert (
        db.exec(
            select(cm.CollabDispatchSuggestion).where(
                cm.CollabDispatchSuggestion.org_id == env.oid,
                cm.CollabDispatchSuggestion.project_id == g_id,
            )
        ).all()
        == []
    )

    aud = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == env.oid,
            AuditEvent.action == "collab.work_completed",
            AuditEvent.target_id == str(w_up),
        )
    ).one()
    assert aud.target_type == "collab_work" and aud.details == {
        "goal_id": str(g_id),
        "work_id": str(w_up),
        "previous_status": init_st.value,
        "status": "done",
    }
    assert (
        _js(client, env, "mgr", "GET", f"/plan-goals/{pg_id}")["progress_percent"] == 50
    )
    ov = _ov(client, env, "mgr", g_id)
    assert any(
        s["work_id"] == str(w_dn)
        and s["suggestion_kind"] == "wake_downstream"
        and s["status"] == "pending"
        for s in ov["suggestions"]
    )
    dn_db = db.get(cm.CollabWork, w_dn)
    assert dn_db is not None and dn_db.status == cm.WorkStatus.OPEN
    cnts_before = _counts(db, env.oid)
    assert _st(client, env, "mgr", "POST", f"/works/{w_up}/complete") == 409
    assert _counts(db, env.oid) == cnts_before
    db.rollback()


def test_complete_work_auto_execute_wakes_downstream_only(
    env: _Env, client: TestClient, db: Session
) -> None:
    d_w, d_we = _WK1 + timedelta(days=35), _WK1 + timedelta(days=39)
    for rk in ("mgr", "ea", "ea2", "eb"):
        db.add(
            cap.CapacityWeek(
                org_id=env.oid,
                employee_id=env.refs[rk].eid,
                week_start=d_w,
                other_percent=0,
                confirmed_by_user_id=env.refs["admin"].uid,
            )
        )
    g_id, w_up, w_dn, w_reb, w_hold = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    db.add(
        cm.CollabGoal(
            id=g_id,
            org_id=env.oid,
            title="AutoCompleteProj",
            target_start=d_w,
            target_end=d_we,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=env.refs["mgr"].uid,
            context_department_id=env.da,
            auto_execute_enabled=True,
        )
    )
    db.flush()
    _wk(
        db,
        env.oid,
        g_id,
        w_up,
        "AutoUp",
        cm.WorkStatus.IN_PROGRESS,
        d_w,
        d_w + timedelta(days=1),
    )
    _wk(
        db,
        env.oid,
        g_id,
        w_dn,
        "AutoDn",
        cm.WorkStatus.OPEN,
        d_w + timedelta(days=2),
        d_we,
    )
    _wk(
        db,
        env.oid,
        g_id,
        w_reb,
        "AutoReb",
        cm.WorkStatus.IN_PROGRESS,
        d_w,
        d_w + timedelta(days=1),
    )
    _wk(db, env.oid, g_id, w_hold, "AutoHold", cm.WorkStatus.IN_PROGRESS, d_w, d_we)
    db.flush()
    _rel(db, env.oid, g_id, w_up, w_dn)
    _cmt(db, env.oid, g_id, w_up, env.refs["mgr"].eid, 60, d_w, d_we)
    _cmt(db, env.oid, g_id, w_dn, env.refs["ea"].eid, 60, d_w, d_we)
    _cmt(db, env.oid, g_id, w_reb, env.refs["ea2"].eid, 50, d_w, d_we)
    _cmt(db, env.oid, g_id, w_hold, env.refs["ea2"].eid, 40, d_w, d_we)
    db.commit()

    res = _js(client, env, "mgr", "POST", f"/works/{w_up}/complete")
    assert res["status"] == "done"
    db.expire_all()
    dn_db = db.get(cm.CollabWork, w_dn)
    assert dn_db is not None and dn_db.status == cm.WorkStatus.IN_PROGRESS

    sugs = list(
        db.exec(
            select(cm.CollabDispatchSuggestion).where(
                cm.CollabDispatchSuggestion.org_id == env.oid,
                cm.CollabDispatchSuggestion.project_id == g_id,
            )
        ).all()
    )
    wake = next(
        s
        for s in sugs
        if s.suggestion_kind == cm.DispatchSuggestionKind.WAKE_DOWNSTREAM
    )
    staff = [
        s
        for s in sugs
        if s.suggestion_kind != cm.DispatchSuggestionKind.WAKE_DOWNSTREAM
    ]
    assert (
        wake.work_id == w_dn
        and wake.status == cm.DispatchSuggestionStatus.AUTO_EXECUTED
    )
    assert staff and all(s.status == cm.DispatchSuggestionStatus.PENDING for s in staff)
    reb = next(
        s
        for s in staff
        if s.work_id == w_reb
        and s.suggestion_kind == cm.DispatchSuggestionKind.LOAD_REBALANCE
    )
    assert reb.action_payload["source_project_id"] not in (None, str(g_id))
    assert reb.status == cm.DispatchSuggestionStatus.PENDING

    aud = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == env.oid,
            AuditEvent.action == "collab.dispatch_auto_executed",
            AuditEvent.target_id == str(wake.id),
        )
    ).one()
    assert aud.actor_type == ActorKind.AGENT and aud.details["actor"] == "agent-auto"
    assert aud.details["mode"] == "auto"
    inb = _inb(db, env.oid, aud.id)
    assert {i.recipient_user_id for i in inb} == {
        env.refs["mgr"].uid,
        env.refs["ea"].uid,
    } and len(inb) == 2
    db.rollback()
