"""Tests for Agent dispatch engine: C1-C5 counterexamples, invariants, and VisibilityPolicy."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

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
        for rk in ("mgr", "ea", "eb"):
            for i in range(3):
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
        RK, DK = cm.RelationKind.WORK_DEPENDENCY, cm.DependencyKind.FINISH_TO_START
        for gid, src, dst in (
            (e.pa, w_done, e.w_wake),
            (e.pa, w_done, e.w_blk),
            (e.pa, w_prog, e.w_blk),
            (e.pc, w_c_done, e.w_c_wake),
        ):
            db.add(
                cm.CollabRelation(
                    org_id=e.oid,
                    goal_id=gid,
                    relation_kind=RK,
                    source_work_id=src,
                    target_work_id=dst,
                    dependency_kind=DK,
                )
            )
        CC = cm.CollabCommitment
        for gid, wid, rk, pct, ws, we in (
            (e.pa, e.w_wake, "mgr", 20, D1 + timedelta(days=3), d_end),
            (e.pa, e.w_wake, "ea", 20, D1 + timedelta(days=3), d_end),
            (e.pa, e.w_ov, "ea", 40, D1, D2),
            (e.pa, e.w_reb, "ea", 25, D1, d_mid),
            (e.pb, w_b, "eb", 20, D1, D2),
        ):
            db.add(
                CC(
                    org_id=e.oid,
                    goal_id=gid,
                    work_id=wid,
                    employee_id=e.refs[rk].eid,
                    allocation_percent=pct,
                    start_date=ws,
                    end_date=we,
                )
            )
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


def test_c1_c2_auto_execute_whitelist_and_blocked_upstream(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, cap.VisibilityMode.DEPARTMENT_SCOPED)
    ov = _req(client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pa}")
    assert ov.status_code == 200
    data = ov.json()
    assert env.refs["eb"].name not in str(data) and str(env.refs["eb"].eid) not in str(
        data
    )
    ld = data["project_loads"][0]
    assert ld["full_percent"] + ld["blocked_percent"] + ld["free_percent"] == 100
    sugs = data["suggestions"]
    # C2: w_blk has done + in_progress upstream -> never generates wake_downstream.
    assert not any(
        s["work_id"] == str(env.w_blk) and s["suggestion_kind"] == "wake_downstream"
        for s in sugs
    )
    assert any(
        s["work_id"] == str(env.w_wake) and s["suggestion_kind"] == "wake_downstream"
        for s in sugs
    )
    assert any(
        s["suggestion_kind"] == "critical_path_blocker" and s["is_critical"]
        for s in sugs
    )
    assert any(s["suggestion_kind"] == "load_rebalance" for s in sugs)

    # C1: enable auto_execute -> only wake_downstream auto-executes; staffing stays pending.
    tog = _req(
        client,
        env,
        "mgr",
        "PUT",
        f"/projects/{env.pa}/auto-execute",
        json={"enabled": True},
    )
    assert (
        tog.status_code == 200
        and tog.json()["auto_execute_enabled"] is True
        and tog.json()["auto_executed_count"] == 1
    )
    ov2 = _req(
        client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pa}"
    ).json()
    wake_s = next(s for s in ov2["suggestions"] if s["work_id"] == str(env.w_wake))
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

    w_wake_db, w_blk_db = (
        db.get(cm.CollabWork, env.w_wake),
        db.get(cm.CollabWork, env.w_blk),
    )
    db.refresh(w_wake_db)
    db.refresh(w_blk_db)
    assert w_wake_db is not None and w_wake_db.status == cm.WorkStatus.IN_PROGRESS
    assert w_blk_db is not None and w_blk_db.status == cm.WorkStatus.OPEN

    aud = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == env.oid,
            AuditEvent.action == "collab.dispatch_auto_executed",
            AuditEvent.target_id == wake_s["id"],
        )
    ).one()
    assert (
        aud.actor_type == ActorKind.AGENT
        and aud.details["actor"] == "agent-auto"
        and aud.details["mode"] == "auto"
    )
    for k in (
        "action",
        "trigger",
        "actor",
        "affected_projects",
        "affected_people",
        "before",
        "after",
        "timestamp",
        "mode",
    ):
        assert k in aud.details
    inb = list(
        db.exec(
            select(InboxItem).where(
                InboxItem.org_id == env.oid, InboxItem.target_id == aud.id
            )
        ).all()
    )
    assert {i.recipient_user_id for i in inb} == {
        env.refs["mgr"].uid,
        env.refs["ea"].uid,
    } and len(inb) == 2
    assert all(
        "[自动执行]" in i.message
        and str(aud.id) in i.message
        and i.message_en
        and "[Auto-executed]" in i.message_en
        for i in inb
    )

    # Read-write integration check via NERE-2363 /dispatch-audits under department_scoped.
    items = _req(
        client, env, "mgr", "GET", f"/dispatch-audits?project_id={env.pa}"
    ).json()["items"]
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
    ov = _req(
        client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pc}"
    ).json()
    sid = next(s["id"] for s in ov["suggestions"] if s["work_id"] == str(env.w_c_wake))
    assert (
        _req(client, env, "mgr", "POST", f"/dispatch-suggestions/{sid}/ignore").json()[
            "status"
        ]
        == "ignored"
    )
    ov2 = _req(
        client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pc}"
    ).json()
    matches = [s for s in ov2["suggestions"] if s["work_id"] == str(env.w_c_wake)]
    assert (
        len(matches) == 1
        and matches[0]["id"] == sid
        and matches[0]["status"] == "ignored"
    )
    assert (
        _req(
            client, env, "mgr", "POST", f"/dispatch-suggestions/{sid}/adopt"
        ).status_code
        == 409
    )
    assert (
        _req(client, env, "mgr", "POST", f"/dispatch-suggestions/{sid}/restore").json()[
            "status"
        ]
        == "pending"
    )
    assert (
        _req(client, env, "mgr", "POST", f"/dispatch-suggestions/{sid}/adopt").json()[
            "status"
        ]
        == "adopted"
    )
    assert (
        _req(
            client, env, "mgr", "POST", f"/dispatch-suggestions/{sid}/ignore"
        ).status_code
        == 409
    )
    assert (
        _req(
            client, env, "mgr", "POST", f"/dispatch-suggestions/{sid}/restore"
        ).status_code
        == 409
    )


def test_c4_adopt_staffing_double_adopt_and_dept_redaction(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, cap.VisibilityMode.OPEN)
    ov = _req(
        client, env, "admin", "GET", f"/dispatch-overview?project_id={env.pa}"
    ).json()
    reb = next(
        s
        for s in ov["suggestions"]
        if s["status"] == "pending" and s["suggestion_kind"] == "load_rebalance"
    )
    sid = reb["id"]
    ad = _req(client, env, "admin", "POST", f"/dispatch-suggestions/{sid}/adopt")
    assert ad.status_code == 200 and ad.json()["status"] == "adopted"
    aud_id = UUID(ad.json()["audit_event_id"])
    assert db.exec(select(cm.CollabPatch).where(cm.CollabPatch.org_id == env.oid)).all()

    n_aud = len(db.exec(select(AuditEvent).where(AuditEvent.org_id == env.oid)).all())
    n_inb = len(db.exec(select(InboxItem).where(InboxItem.org_id == env.oid)).all())
    # C4: second adopt -> 409 with zero extra AuditEvent or InboxItem.
    assert (
        _req(
            client, env, "admin", "POST", f"/dispatch-suggestions/{sid}/adopt"
        ).status_code
        == 409
    )
    assert (
        len(db.exec(select(AuditEvent).where(AuditEvent.org_id == env.oid)).all())
        == n_aud
    )
    assert (
        len(db.exec(select(InboxItem).where(InboxItem.org_id == env.oid)).all())
        == n_inb
    )

    inb_uids = {
        i.recipient_user_id
        for i in db.exec(
            select(InboxItem).where(
                InboxItem.org_id == env.oid, InboxItem.target_id == aud_id
            )
        ).all()
    }
    assert {env.refs["mgr"].uid, env.refs["eb"].uid}.issubset(inb_uids)

    # Read-write VisibilityPolicy check under DEPARTMENT_SCOPED: mgr must not see Dept B eb.
    _vis(db, env.oid, cap.VisibilityMode.DEPARTMENT_SCOPED)
    eb_nm, eb_id = env.refs["eb"].name, str(env.refs["eb"].eid)
    s_m = next(
        x
        for x in _req(
            client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pa}"
        ).json()["suggestions"]
        if x["id"] == sid
    )
    ev_m = next(
        x
        for x in _req(
            client, env, "mgr", "GET", f"/dispatch-audits?project_id={env.pa}"
        ).json()["items"]
        if UUID(x["id"]) == aud_id
    )
    for rec in (s_m, ev_m):
        assert rec["has_redacted_cross_department"] is True
        assert eb_nm not in str(rec) and eb_id not in str(rec)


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
            _req(
                client, env, "mgr", "GET", f"/dispatch-overview?project_id={env.pa}"
            ).status_code
            == 200
        )
        sug = db.exec(q).first()
    assert sug is not None
    before_st = sug.status
    res = _req(
        client,
        env,
        role,
        method,
        suffix.format(pa=env.pa, sid=sug.id),
        oid=env.foid if use_foreign_org else env.oid,
        json=body,
    )
    assert res.status_code == expected
    db.refresh(sug)
    assert sug.status == before_st
