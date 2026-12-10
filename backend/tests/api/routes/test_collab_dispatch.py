"""Tests for Agent dispatch engine: C1-C5 counterexamples, invariants, and VisibilityPolicy."""

from __future__ import annotations

import concurrent.futures
import re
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
from app.domains.inbox.models import InboxItem, InboxTargetType
from app.domains.org import models as om
from app.i18n import use_locale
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
    c: TestClient,
    env: _Env,
    r: str,
    m: str,
    p: str,
    oid: UUID | None = None,
    lang: str | None = None,
    **kw: Any,
) -> httpx.Response:
    hdr = {**env.refs[r].hdr, "Accept-Language": lang} if lang else env.refs[r].hdr
    return c.request(m, f"/api/v1/orgs/{oid or env.oid}/collab{p}", headers=hdr, **kw)


def _js(
    c: TestClient,
    env: _Env,
    r: str,
    m: str,
    p: str,
    lang: str | None = None,
    **kw: Any,
) -> Any:
    res = _req(c, env, r, m, p, lang=lang, **kw)
    assert res.status_code == 200
    return res.json()


def _st(c: TestClient, env: _Env, r: str, m: str, p: str, **kw: Any) -> int:
    return _req(c, env, r, m, p, **kw).status_code


def _ov(
    c: TestClient, env: _Env, r: str, pid: UUID, lang: str | None = None
) -> dict[str, Any]:
    return _js(c, env, r, "GET", f"/dispatch-overview?project_id={pid}", lang=lang)


def _act(
    c: TestClient, env: _Env, r: str, sid: str, op: str, lang: str | None = None
) -> httpx.Response:
    return _req(c, env, r, "POST", f"/dispatch-suggestions/{sid}/{op}", lang=lang)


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


_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def _strip_tokens(text: str, *tokens: str) -> str:
    cleaned = text
    for tok in tokens:
        cleaned = cleaned.replace(tok, "")
    return cleaned


_EN_3 = {
    "i18n": {
        "action_summary_en": "EN summary",
        "reason_en": "EN reason",
        "expected_benefit_en": "EN benefit",
    }
}
_SEC_3 = {
    "i18n": {
        "action_summary_en": "Secret EN summary",
        "reason_en": "Secret EN reason",
        "expected_benefit_en": "Secret EN benefit",
    }
}
_LEG = ("Legacy ZH summary", "Legacy ZH reason", "Legacy ZH benefit")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("payload", "redacted", "locale", "exp"),
    [
        ({}, False, "en", _LEG),
        ({"i18n": None}, False, "en", _LEG),
        ({"i18n": "bad"}, False, "en", _LEG),
        (
            {"i18n": {"action_summary_en": "", "reason_en": "EN reason"}},
            False,
            "en",
            ("Legacy ZH summary", "EN reason", "Legacy ZH benefit"),
        ),
        (_EN_3, False, "en", ("EN summary", "EN reason", "EN benefit")),
        (_EN_3, False, "zh-CN", _LEG),
        (
            _SEC_3,
            True,
            "en",
            (
                "Cross-department dispatch suggestion (redacted)",
                "Involves cross-department members; details hidden under current visibility policy",
                "",
            ),
        ),
        (
            _SEC_3,
            True,
            "zh-CN",
            (
                "跨部门协作调度建议（已脱敏）",
                "涉及跨部门成员，受当前可见范围限制暂不展示明细",
                "",
            ),
        ),
    ],
)
def test_localized_suggestion_copy_legacy_and_redaction_fallback(
    payload: dict[str, Any],
    redacted: bool,
    locale: str,
    exp: tuple[str, str, str],
) -> None:
    oid, gid, wid, hidden_eid, hidden_uid = [uuid4() for _ in range(5)]
    emp_hidden = om.Employee(
        org_id=oid, id=hidden_eid, department_id=uuid4(), display_name="跨部保密戊"
    )
    row = cm.CollabDispatchSuggestion(
        org_id=oid,
        project_id=gid,
        work_id=wid,
        suggestion_kind=cm.DispatchSuggestionKind.LOAD_REBALANCE,
        fingerprint="fp-legacy",
        action_summary=_LEG[0],
        reason=_LEG[1],
        expected_benefit=_LEG[2],
        affected_project_ids=[str(gid)],
        affected_employee_ids=[str(hidden_eid)] if redacted else [],
        action_payload=payload,
    )
    principal = Principal(
        ActorKind.USER, oid, uuid4(), uuid4(), False, frozenset({uuid4()})
    )
    av = de.planning._build_audit_vis(
        principal,
        de.cp.VisibilityMode.DEPARTMENT_SCOPED,
        {hidden_eid: emp_hidden} if redacted else {},
        {},
        False,
        "Redacted",
    )
    with use_locale("en" if locale == "en" else "zh-CN"):
        out = de._sug_out(
            row,
            principal,
            de.cp.VisibilityMode.DEPARTMENT_SCOPED,
            {hidden_uid: emp_hidden},
            False,
            {gid: "Proj"},
            av,
            frozenset({wid}),
        )
    assert out.has_redacted_cross_department is redacted
    assert (out.action_summary, out.reason, out.expected_benefit) == exp
    if redacted:
        assert "跨部保密戊" not in out.model_dump_json()
        assert "Secret EN" not in out.model_dump_json()


def test_bilingual_dispatch_suggestions_redaction_and_inbox(
    env: _Env, client: TestClient, db: Session
) -> None:
    d_b, d_e = _WK1 + timedelta(days=42), _WK1 + timedelta(days=45)
    e_a = _u(db, env.oid, env.da, "双语员工甲")
    e_a2 = _u(db, env.oid, env.da, "双语员工乙")
    e_b = _u(db, env.oid, env.db_, "跨部员工丙")
    db.flush()
    for emp_ref in (e_a, e_a2, e_b):
        db.add(
            cap.CapacityWeek(
                org_id=env.oid,
                employee_id=emp_ref.eid,
                week_start=d_b,
                other_percent=0,
                confirmed_by_user_id=env.refs["admin"].uid,
            )
        )
    pg, pg_src, pg_ov = uuid4(), uuid4(), uuid4()
    w_up, w_wake, w_crit, w_reb, w_src = [uuid4() for _ in range(5)]
    w_ov_crit, w_leg = uuid4(), uuid4()
    _goal(db, env.oid, pg, "双语项目Alpha", env.refs["mgr"].uid, d_b, d_e, did=env.da)
    _goal(
        db,
        env.oid,
        pg_src,
        "跨部基线ProjB",
        env.refs["mgr_b"].uid,
        d_b,
        d_e,
        did=env.db_,
    )
    _goal(db, env.oid, pg_ov, "双语超载Proj", env.refs["mgr"].uid, d_b, d_e, did=env.da)
    db.flush()
    _wk(db, env.oid, pg, w_up, "前置完成Up", cm.WorkStatus.DONE, d_b, d_b)
    _wk(
        db,
        env.oid,
        pg,
        w_wake,
        "下游任务Beta",
        cm.WorkStatus.OPEN,
        d_b + timedelta(days=1),
        d_e,
    )
    _wk(
        db,
        env.oid,
        pg,
        w_crit,
        "关键路径Gamma",
        cm.WorkStatus.IN_PROGRESS,
        d_b,
        d_e + timedelta(days=2),
    )
    _wk(
        db,
        env.oid,
        pg,
        w_reb,
        "分流任务Epsilon",
        cm.WorkStatus.IN_PROGRESS,
        d_b,
        d_b + timedelta(days=2),
    )
    _wk(db, env.oid, pg_src, w_src, "跨部基线Work", cm.WorkStatus.IN_PROGRESS, d_b, d_e)
    _wk(
        db,
        env.oid,
        pg_ov,
        w_ov_crit,
        "超载关键Work",
        cm.WorkStatus.IN_PROGRESS,
        d_b,
        d_e,
    )
    _wk(db, env.oid, pg_ov, w_leg, "历史兼容Work", cm.WorkStatus.OPEN, d_b, d_b)
    db.flush()
    _rel(db, env.oid, pg, w_up, w_wake)
    _cmt(db, env.oid, pg, w_crit, e_a.eid, 50, d_b, d_e)
    _cmt(db, env.oid, pg, w_reb, e_a.eid, 40, d_b, d_b + timedelta(days=2))
    _cmt(db, env.oid, pg_src, w_src, e_b.eid, 20, d_b, d_e)
    _cmt(db, env.oid, pg_ov, w_ov_crit, e_a2.eid, 80, d_b, d_e)
    db.commit()

    biz_tokens = (
        "下游任务Beta",
        "关键路径Gamma",
        "分流任务Epsilon",
        "超载关键Work",
        e_a.name,
        e_a2.name,
        e_b.name,
    )

    try:
        _vis(db, env.oid, cap.VisibilityMode.OPEN)

        # 1) Generate all 3 kinds under zh-CN, verify no internal finish-to-start leak.
        ov_zh = _ov(client, env, "admin", pg, lang="zh-CN")
        by_kind_zh = {s["suggestion_kind"]: s for s in ov_zh["suggestions"]}
        assert set(by_kind_zh) == {
            "wake_downstream",
            "critical_path_blocker",
            "load_rebalance",
        }
        assert "finish-to-start" not in by_kind_zh["wake_downstream"]["reason"]
        assert "上游依赖已全部完成" in by_kind_zh["wake_downstream"]["reason"]
        assert "超期风险" in by_kind_zh["critical_path_blocker"]["reason"]

        # Check critical_path_blocker overload reason variant on pg_ov.
        ov_ov_zh = _ov(client, env, "admin", pg_ov, lang="zh-CN")
        ov_ov_en = _ov(client, env, "admin", pg_ov, lang="en")
        crit_ov_zh = next(
            s
            for s in ov_ov_zh["suggestions"]
            if s["suggestion_kind"] == "critical_path_blocker"
        )
        crit_ov_en = next(
            s
            for s in ov_ov_en["suggestions"]
            if s["suggestion_kind"] == "critical_path_blocker"
        )
        assert "周负荷达 80%" in crit_ov_zh["reason"]
        assert "weekly load reached 80%" in crit_ov_en["reason"]
        for fld in ("action_summary", "reason", "expected_benefit"):
            assert not _HAN_RE.search(_strip_tokens(crit_ov_en[fld], *biz_tokens))

        # 2) Read all 3 kinds under Accept-Language: en (preserve business titles/names, zero system Han).
        ov_en = _ov(client, env, "admin", pg, lang="en")
        by_kind_en = {s["suggestion_kind"]: s for s in ov_en["suggestions"]}
        for kind, s in by_kind_en.items():
            for fld in ("action_summary", "reason", "expected_benefit"):
                assert s[fld], f"Empty {fld} for {kind}"
                assert not _HAN_RE.search(_strip_tokens(s[fld], *biz_tokens)), (
                    kind,
                    fld,
                    s[fld],
                )
        assert "下游任务Beta" in by_kind_en["wake_downstream"]["action_summary"]
        assert "关键路径Gamma" in by_kind_en["critical_path_blocker"]["action_summary"]
        assert "分流任务Epsilon" in by_kind_en["load_rebalance"]["action_summary"]
        assert e_a.name in by_kind_en["load_rebalance"]["action_summary"]
        assert e_b.name in by_kind_en["load_rebalance"]["action_summary"]

        # 3) Legacy row without action_payload["i18n"] + _sync_suggestions refresh on stale PENDING row.
        wake_id = UUID(by_kind_en["wake_downstream"]["id"])
        wake_db = db.get(cm.CollabDispatchSuggestion, wake_id)
        assert wake_db is not None
        wake_db.reason = "前置 1 项 finish-to-start 依赖已全部完成"
        wake_db.action_payload = {
            k: v for k, v in wake_db.action_payload.items() if k != "i18n"
        }
        db.add(wake_db)
        leg_row = cm.CollabDispatchSuggestion(
            org_id=env.oid,
            project_id=pg_ov,
            work_id=w_leg,
            suggestion_kind=cm.DispatchSuggestionKind.WAKE_DOWNSTREAM,
            fingerprint=f"legacy-no-i18n-{uuid4().hex[:8]}",
            action_summary="旧版无i18n建议",
            reason="旧版原因",
            expected_benefit="旧版收益",
            action_payload={"work_id": str(w_leg)},
        )
        db.add(leg_row)
        db.commit()

        ign_leg = _act(client, env, "admin", str(leg_row.id), "ignore", lang="en")
        assert ign_leg.status_code == 200
        assert ign_leg.json()["action_summary"] == "旧版无i18n建议"

        ov_refreshed = _ov(client, env, "admin", pg, lang="en")
        wake_ref = next(
            s for s in ov_refreshed["suggestions"] if s["id"] == str(wake_id)
        )
        assert "All 1 upstream dependencies are complete" in wake_ref["reason"]
        assert "finish-to-start" not in wake_ref["reason"]

        # 4) ignore / restore / adopt under Accept-Language: en + inbox bilingual checks.
        wake_aud_id: UUID | None = None
        for op, exp_st in (
            ("ignore", "ignored"),
            ("restore", "pending"),
            ("adopt", "adopted"),
        ):
            resp = _act(client, env, "admin", str(wake_id), op, lang="en")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == exp_st
            for fld in ("action_summary", "reason", "expected_benefit"):
                assert not _HAN_RE.search(_strip_tokens(body[fld], *biz_tokens))
            if op == "adopt":
                wake_aud_id = UUID(body["audit_event_id"])
        assert wake_aud_id is not None
        wake_inb = _inb(db, env.oid, wake_aud_id)
        assert wake_inb
        for item in wake_inb:
            assert item.message_en is not None
            assert "Dispatch suggestion adopted:" in item.message_en
            assert "moved to in progress" in item.message_en
            assert "in_progress" not in item.message_en
            assert "下游任务Beta" in item.message_en
            assert not _HAN_RE.search(_strip_tokens(item.message_en, *biz_tokens))

        reb_id = by_kind_en["load_rebalance"]["id"]
        reb_ad = _act(client, env, "admin", reb_id, "adopt", lang="en")
        assert reb_ad.status_code == 200, reb_ad.text
        reb_body = reb_ad.json()
        for fld in ("action_summary", "reason", "expected_benefit"):
            assert not _HAN_RE.search(_strip_tokens(reb_body[fld], *biz_tokens))
        reb_inb = _inb(db, env.oid, UUID(reb_body["audit_event_id"]))
        assert reb_inb
        for item in reb_inb:
            assert item.message_en is not None
            assert "Submitted staffing rebalance for" in item.message_en
            assert "分流任务Epsilon" in item.message_en
            assert not _HAN_RE.search(_strip_tokens(item.message_en, *biz_tokens))

        me_en = client.get(
            f"/api/v1/orgs/{env.oid}/me/inbox",
            headers={**env.refs["mgr"].hdr, "Accept-Language": "en"},
        )
        me_zh = client.get(
            f"/api/v1/orgs/{env.oid}/me/inbox",
            headers={**env.refs["mgr"].hdr, "Accept-Language": "zh-CN"},
        )
        assert me_en.status_code == 200 and me_zh.status_code == 200
        assert any(
            'Work item "下游任务Beta" moved to in progress' in r["message"]
            for r in me_en.json()["data"]
        )
        assert any(
            "工作项「下游任务Beta」已推进为进行中" in r["message"]
            for r in me_zh.json()["data"]
        )

        # 5) Cross-department redaction invariant in both zh-CN and en.
        _vis(db, env.oid, cap.VisibilityMode.DEPARTMENT_SCOPED)
        eb_nm, eb_id = e_b.name, str(e_b.eid)
        for lang, exp_sum, exp_rsn in (
            (
                "zh-CN",
                "跨部门协作调度建议（已脱敏）",
                "涉及跨部门成员，受当前可见范围限制暂不展示明细",
            ),
            (
                "en",
                "Cross-department dispatch suggestion (redacted)",
                "Involves cross-department members; details hidden under current visibility policy",
            ),
        ):
            ov_red = _ov(client, env, "mgr", pg, lang=lang)
            assert eb_nm not in str(ov_red) and eb_id not in str(ov_red)
            red_s = next(s for s in ov_red["suggestions"] if s["id"] == reb_id)
            assert red_s["has_redacted_cross_department"] is True
            assert red_s["action_summary"] == exp_sum
            assert red_s["reason"] == exp_rsn
            assert red_s["expected_benefit"] == ""
    finally:
        _vis(db, env.oid, cap.VisibilityMode.OPEN)
        db.rollback()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cand_alloc", "switch_cand", "exp_pct", "exp_member"),
    [
        (20, False, 20, "EmpA"),  # Identical spec upgrades legacy i18n/copy.
        (
            30,
            False,
            20,
            "EmpA",
        ),  # B1: diverged allocation keeps original copy + payload.
        (
            20,
            True,
            20,
            "EmpA",
        ),  # B2: diverged candidate keeps original copy + visibility.
    ],
)
def test_sync_suggestions_diverged_pending_consistency(
    cand_alloc: int, switch_cand: bool, exp_pct: int, exp_member: str
) -> None:
    d = date(2026, 12, 21)
    oid, pid, wid, eid_a, eid_b, uid = [uuid4() for _ in range(6)]
    emp_a = om.Employee(
        org_id=oid, id=eid_a, department_id=uuid4(), display_name="EmpA"
    )
    ctx = de._Ctx(oid, {eid_a: emp_a}, {uid: emp_a}, {eid_a: uid}, de.utc_now())
    cand_eid = eid_b if switch_cand else eid_a
    cand_name = "SecretEmpB" if switch_cand else "EmpA"
    s20_zh, _ = de.bilingual(
        "为关键路径工作项「{title}」增派协助成员 {member}（{alloc}%）",
        title="Task",
        member="EmpA",
        alloc=20,
    )
    sc_zh, sc_en = de.bilingual(
        "为关键路径工作项「{title}」增派协助成员 {member}（{alloc}%）",
        title="Task",
        member=cand_name,
        alloc=cand_alloc,
    )
    row = cm.CollabDispatchSuggestion(
        org_id=oid,
        project_id=pid,
        work_id=wid,
        suggestion_kind=cm.DispatchSuggestionKind.CRITICAL_PATH_BLOCKER,
        fingerprint="fp1",
        is_critical=True,
        action_summary=s20_zh,
        reason="关键路径工作项存在超期风险",
        expected_benefit="分担 20% 工作量并缓解关键路径延期风险",
        affected_project_ids=[str(pid)],
        affected_employee_ids=[str(eid_a)],
        before_snapshot={
            "commitments": [{"employee_id": str(eid_a), "allocation_percent": 0}]
        },
        after_snapshot={
            "commitments": [{"employee_id": str(eid_a), "allocation_percent": 20}]
        },
        action_payload={
            "work_id": str(wid),
            "candidate_employee_id": str(eid_a),
            "allocation_percent": 20,
            "start_date": d.isoformat(),
            "end_date": (d + timedelta(days=1)).isoformat(),
        },
    )
    cand = de._Cand(
        pid,
        wid,
        cm.DispatchSuggestionKind.CRITICAL_PATH_BLOCKER,
        "fp1",
        True,
        sc_zh,
        "关键路径工作项存在超期风险",
        f"分担 {cand_alloc}% 工作量并缓解关键路径延期风险",
        [str(pid)],
        [str(cand_eid)],
        {"commitments": [{"employee_id": str(cand_eid), "allocation_percent": 0}]},
        {
            "commitments": [
                {"employee_id": str(cand_eid), "allocation_percent": cand_alloc}
            ]
        },
        {
            "work_id": str(wid),
            "candidate_employee_id": str(cand_eid),
            "allocation_percent": cand_alloc,
            "start_date": d.isoformat(),
            "end_date": (d + timedelta(days=1)).isoformat(),
            "i18n": de._i18n_dict(
                sc_en,
                "Critical-path work item is at risk of missing its deadline",
                f"Share {cand_alloc}%",
            ),
        },
    )
    by_pw = {
        (str(eid_a), d): de.sc.PersonWeekLoad(
            str(eid_a), d, 0, 0, 0, 70, 100, 30, False, False, False, 0, ()
        )
    }

    class _Res:
        def all(self) -> list[cm.CollabDispatchSuggestion]:
            return [row]

    class _FakeDB:
        def exec(self, _q: Any) -> _Res:
            return _Res()

        def flush(self) -> None:
            pass

        def add(self, _x: Any) -> None:
            pass

        def delete(self, _x: Any) -> None:
            raise AssertionError("valid pending row should not be deleted")

    de._sync_suggestions(_FakeDB(), ctx, [pid], [cand], de.sc.WorldGraph(), by_pw)  # type: ignore[arg-type]
    assert f"{exp_pct}%" in row.action_summary and exp_member in row.action_summary
    assert row.action_payload["allocation_percent"] == exp_pct
    assert row.affected_employee_ids == [str(eid_a)]
    assert row.after_snapshot["commitments"][0]["allocation_percent"] == exp_pct  # type: ignore[index]
    if cand_alloc == 20 and not switch_cand:
        assert row.action_payload["i18n"]["action_summary_en"] == sc_en  # type: ignore[index]
    else:
        assert "i18n" not in row.action_payload


def test_pending_copy_matches_allocation(
    env: _Env, client: TestClient, db: Session
) -> None:
    d = _WK1 + timedelta(days=49)
    pg, wid = uuid4(), uuid4()
    eid = env.refs["ea2"].eid
    _goal(db, env.oid, pg, "P", env.refs["mgr"].uid, d, d + timedelta(days=1))
    db.flush()
    _wk(
        db,
        env.oid,
        pg,
        wid,
        "Task",
        cm.WorkStatus.IN_PROGRESS,
        d,
        d + timedelta(days=2),
    )
    cw = cap.CapacityWeek(
        org_id=env.oid,
        employee_id=eid,
        week_start=d,
        other_percent=50,
        confirmed_by_user_id=env.refs["admin"].uid,
    )
    db.add(cw)
    db.commit()

    def suggestion(lang: str) -> dict[str, Any]:
        return next(
            s
            for s in _ov(client, env, "admin", pg, lang=lang)["suggestions"]
            if s["suggestion_kind"] == "critical_path_blocker"
        )

    assert "20%" in suggestion("zh-CN")["action_summary"]
    cw.other_percent = 40
    db.add(cw)
    db.commit()
    for lang in ("zh-CN", "en"):
        s = suggestion(lang)
        db.expire_all()
        row = db.get(cm.CollabDispatchSuggestion, UUID(s["id"]))
        assert row is not None
        pct = row.action_payload["allocation_percent"]
        assert f"{pct}%" in s["action_summary"] and f"{pct}%" in s["expected_benefit"]
        assert s["after_snapshot"]["commitments"][0]["allocation_percent"] == pct


@pytest.mark.unit
@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("", False),
        ("F:open", False),
        ("F:in_progress", False),
        ("F:cancelled", False),
        ("F:done", True),
        ("S:open", False),
        ("S:cancelled", False),
        ("S:in_progress", True),
        ("S:done", True),
        ("F:done,S:open", False),
        ("F:cancelled,S:in_progress", False),
        ("F:done,S:cancelled", False),
        ("F:done,S:in_progress", True),
        ("F:done,S:done", True),
    ],
)
def test_r1_predecessors_satisfied_truth_table(spec: str, expected: bool) -> None:
    oid, gid, target_id = uuid4(), uuid4(), uuid4()
    rels, status_map = [], {}
    for item in filter(None, spec.split(",")):
        kc, st = item.split(":")
        sid = uuid4()
        dk = (
            cm.DependencyKind.FINISH_TO_START
            if kc == "F"
            else cm.DependencyKind.START_TO_START
        )
        rels.append(
            cm.CollabRelation(
                org_id=oid,
                goal_id=gid,
                relation_kind=cm.RelationKind.WORK_DEPENDENCY,
                source_work_id=sid,
                target_work_id=target_id,
                dependency_kind=dk,
            )
        )
        status_map[sid] = cm.WorkStatus(st)
    assert de._predecessors_satisfied(target_id, rels, status_map) is expected


def test_r1_r2_mixed_dependencies_and_collab_dispatch_inbox_target(
    env: _Env, client: TestClient, db: Session
) -> None:
    d, pg, wa, wb, wc = _WK1 + timedelta(days=56), uuid4(), uuid4(), uuid4(), uuid4()
    _goal(
        db, env.oid, pg, "R1Mix", env.refs["mgr"].uid, d, d + timedelta(days=4), env.da
    )
    db.flush()
    db.get_one(cm.CollabGoal, pg).auto_execute_enabled = True
    for wid, ttl, st, s0, e0 in (
        (wa, "PredFS", cm.WorkStatus.DONE, d, d + timedelta(days=1)),
        (wb, "PredSS", cm.WorkStatus.OPEN, d, d + timedelta(days=1)),
        (wc, "DownC", cm.WorkStatus.OPEN, d + timedelta(days=2), d + timedelta(days=4)),
    ):
        _wk(db, env.oid, pg, wid, ttl, st, s0, e0)
    db.flush()
    RK, DK, sa, sb = (
        cm.RelationKind.WORK_DEPENDENCY,
        cm.DependencyKind,
        uuid4(),
        uuid4(),
    )
    for src, dk in ((wa, DK.FINISH_TO_START), (wb, DK.START_TO_START)):
        db.add(
            cm.CollabRelation(
                org_id=env.oid,
                goal_id=pg,
                relation_kind=RK,
                source_work_id=src,
                target_work_id=wc,
                dependency_kind=dk,
            )
        )
    _cmt(
        db,
        env.oid,
        pg,
        wc,
        env.refs["ea"].eid,
        20,
        d + timedelta(days=2),
        d + timedelta(days=4),
    )
    for sid in (sa,):
        db.add(
            cm.CollabDispatchSuggestion(
                id=sid,
                org_id=env.oid,
                project_id=pg,
                work_id=wc,
                suggestion_kind=cm.DispatchSuggestionKind.WAKE_DOWNSTREAM,
                fingerprint=f"s-{sid.hex[:8]}",
                action_summary="Stale",
            )
        )
    db.commit()

    # R1(a): A=done, B=open -> 409 on adopt, no wake, member blocked
    assert _act(client, env, "mgr", str(sa), "adopt").status_code == 409
    ov_a = _ov(client, env, "mgr", pg)
    assert not any(
        s["work_id"] == str(wc) and s["suggestion_kind"] == "wake_downstream"
        for s in ov_a["suggestions"]
    )
    assert ov_a["project_loads"][0]["member_dots"][0]["status"] == "blocked"
    assert db.get_one(cm.CollabWork, wc).status == cm.WorkStatus.OPEN

    # R1(b): A=cancelled, B=in_progress -> 409 on adopt, no wake
    db.get_one(cm.CollabWork, wa).status = cm.WorkStatus.CANCELLED
    db.get_one(cm.CollabWork, wb).status = cm.WorkStatus.IN_PROGRESS
    db.add(
        cm.CollabDispatchSuggestion(
            id=sb,
            org_id=env.oid,
            project_id=pg,
            work_id=wc,
            suggestion_kind=cm.DispatchSuggestionKind.WAKE_DOWNSTREAM,
            fingerprint=f"s-{sb.hex[:8]}",
            action_summary="Stale B",
        )
    )
    db.commit()
    assert _act(client, env, "mgr", str(sb), "adopt").status_code == 409
    assert not any(
        s["work_id"] == str(wc) and s["suggestion_kind"] == "wake_downstream"
        for s in _ov(client, env, "mgr", pg)["suggestions"]
    )

    # R1(c): A=done, B=in_progress -> auto-executed & R2 InboxItem target_type == collab_dispatch
    db.get_one(cm.CollabWork, wa).status = cm.WorkStatus.DONE
    db.commit()
    w_sugs = [
        s
        for s in _ov(client, env, "mgr", pg)["suggestions"]
        if s["work_id"] == str(wc) and s["suggestion_kind"] == "wake_downstream"
    ]
    assert len(w_sugs) == 1 and w_sugs[0]["status"] == "auto_executed"
    audit_id = UUID(w_sugs[0]["audit_event_id"])
    db.expire_all()
    assert db.get_one(cm.CollabWork, wc).status == cm.WorkStatus.IN_PROGRESS
    inbox_rows = list(
        db.exec(
            select(InboxItem).where(
                InboxItem.org_id == env.oid, InboxItem.target_id == audit_id
            )
        ).all()
    )
    assert inbox_rows and all(
        it.target_type == InboxTargetType.COLLAB_DISPATCH for it in inbox_rows
    )
    hit = next(
        it
        for it in client.get(
            f"/api/v1/orgs/{env.oid}/me/inbox", headers=env.refs["ea"].hdr
        ).json()["data"]
        if it.get("target_id") == str(audit_id)
    )
    assert hit["target_type"] == "collab_dispatch"
