"""Spec-First API & domain tests (C2, C3, C5, C6) for Goal queries & creation."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capacity import models as cap
from app.domains.collab import commit_gate, queries
from app.domains.collab import models as cm
from app.domains.collab.policy import CollabForbidden
from app.domains.org import models as om
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
u = uuid4


@dataclass(frozen=True, slots=True)
class _Ref:
    uid: UUID
    eid: UUID
    name: str
    hdr: dict[str, str]


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid = u(), u()
        self.da, self.da_s, self.db_ = u(), u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.refs: dict[str, _Ref] = {}
        self.gid, self.w1, self.w2 = u(), u(), u()


def _emp(
    db: Session,
    oid: UUID,
    did: UUID,
    nm: str,
    role: om.Role | None = None,
    rdid: UUID | None = None,
) -> _Ref:
    uid, eid, ml = u(), u(), f"g-{u().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="unused"))
    db.flush()
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if role:
        db.add(
            om.RoleGrant(
                org_id=oid, membership_id=mem.id, role=role, department_id=rdid
            )
        )
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return _Ref(uid, eid, nm, {"Authorization": f"Bearer {tok}"})


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, sl, nm in ((e.oid, "cg", "CollabGoal"), (e.foid, "cf", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D, CS = om.Department, cap.CapacitySetting
        df = D(org_id=e.foid, name="ForeignDept")
        for r in (
            D(org_id=e.oid, id=e.da, name="A"),
            D(org_id=e.oid, id=e.da_s, name="AS", parent_department_id=e.da),
            D(org_id=e.oid, id=e.db_, name="B"),
            df,
        ):
            db.add(r)
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs = (
            ("admin", e.oid, e.da, "管理员甲", A, None),
            ("owner", e.oid, e.da, "目标负责人乙", M, e.da),
            ("emp_a", e.oid, e.da, "同部员工丁", None, None),
            ("emp_asub", e.oid, e.da_s, "下级员工戊", None, None),
            ("emp_b1", e.oid, e.db_, "跨部员工己", None, None),
            ("emp_b2", e.oid, e.db_, "跨部员工庚", None, None),
            ("foreign", e.foid, df.id, "外租户辛", A, None),
        )
        for k, oid, did, nm, role, rdid in specs:
            e.refs[k] = _emp(db, oid, did, nm, role, rdid)
        u0, uf = e.refs["admin"].uid, e.refs["foreign"].uid
        db.add(CS(org_id=e.oid, enabled=True, updated_by_user_id=u0))
        db.add(CS(org_id=e.foid, enabled=True, updated_by_user_id=uf))

        def m(cls: type[Any], kw: dict[str, Any]) -> None:
            db.add(cls(org_id=e.oid, **kw))

        CG, CW, CR, CC = (
            cm.CollabGoal,
            cm.CollabWork,
            cm.CollabRelation,
            cm.CollabCommitment,
        )
        m(
            CG,
            {
                "id": e.gid,
                "title": "跨部门联调",
                "target_start": W1,
                "target_end": W2_E,
                "status": cm.GoalStatus.ACTIVE,
                "owner_user_id": e.refs["owner"].uid,
            },
        )
        db.flush()
        for wid, ttl, s, ed, pct in (
            (e.w1, "底座", W1, W1_E, 30),
            (e.w2, "联调", W2, W2_E, 40),
        ):
            m(
                CW,
                {
                    "id": wid,
                    "goal_id": e.gid,
                    "title": ttl,
                    "window_start": s,
                    "window_end": ed,
                    "allocation_percent": pct,
                },
            )
        db.flush()
        m(
            CR,
            {
                "goal_id": e.gid,
                "relation_kind": cm.RelationKind.WORK_DEPENDENCY,
                "source_work_id": e.w1,
                "target_work_id": e.w2,
                "dependency_kind": cm.DependencyKind.FINISH_TO_START,
            },
        )
        for wid, sk, tk, ck in (
            (e.w1, "emp_a", "emp_b1", cm.CollaborationKind.HANDOFF),
            (e.w1, "emp_a", "emp_b2", cm.CollaborationKind.HANDOFF),
            (e.w2, "emp_b1", "emp_b2", cm.CollaborationKind.CO_CREATE),
        ):
            m(
                CR,
                {
                    "goal_id": e.gid,
                    "relation_kind": cm.RelationKind.PERSON_COLLABORATION,
                    "work_id": wid,
                    "source_employee_id": e.refs[sk].eid,
                    "target_employee_id": e.refs[tk].eid,
                    "collaboration_kind": ck,
                },
            )
        for wid, rk, pct, s, ed in (
            (e.w1, "emp_a", 30, W1, W1_E),
            (e.w2, "emp_b1", 40, W2, W2_E),
            (e.w2, "emp_b2", 35, W2, W2_E),
        ):
            m(
                CC,
                {
                    "goal_id": e.gid,
                    "work_id": wid,
                    "employee_id": e.refs[rk].eid,
                    "allocation_percent": pct,
                    "start_date": s,
                    "end_date": ed,
                },
            )
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
            cleanup_new_users(db, ex_uids)
            db.commit()


def _set_mode(
    db: Session, oid: UUID, *, enabled: bool = True, vis: str = "department_scoped"
) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.enabled, row.visibility_mode = enabled, cap.VisibilityMode(vis)
    db.add(row)
    db.commit()


def _get(
    c: TestClient, env: _Env, role: str, path: str, **params: Any
) -> httpx.Response:
    return c.get(f"{env.url}{path}", headers=env.refs[role].hdr, params=params or None)


def _post(c: TestClient, env: _Env, role: str, path: str, json: Any) -> httpx.Response:
    return c.post(f"{env.url}{path}", headers=env.refs[role].hdr, json=json)


def test_c2_create_goal_without_department(
    env: _Env, client: TestClient, db: Session
) -> None:
    body = {
        "title": "无部门目标",
        "target_start": W1.isoformat(),
        "target_end": W2_E.isoformat(),
        "context_department_id": None,
    }
    created_ids: list[UUID] = []
    try:
        for did in (None, str(env.da)):
            res = _post(
                client, env, "emp_a", "/goals", {**body, "context_department_id": did}
            )
            assert res.status_code == 201
            created = res.json()
            gid = UUID(created["id"])
            created_ids.append(gid)
            assert created["context_department_id"] == did
            assert created["revision"] == 1 and created["status"] == "draft"
            assert created["is_owner"]
            q = select(AuditEvent).where(
                AuditEvent.org_id == env.oid,
                AuditEvent.action == "collab.goal_created",
                AuditEvent.target_id == str(gid),
            )
            assert db.exec(q).one().target_type == "collab_goal"
        listed = _get(client, env, "emp_a", "/goals", status="draft")
        assert listed.status_code == 200 and {str(x) for x in created_ids} <= {
            x["id"] for x in listed.json()
        }
    finally:
        for gid in created_ids:
            db.exec(
                AuditEvent.__table__.delete().where(
                    AuditEvent.org_id == env.oid, AuditEvent.target_id == str(gid)
                )
            )  # type: ignore[attr-defined]
            db.exec(
                cm.CollabGoal.__table__.delete().where(col(cm.CollabGoal.id) == gid)
            )  # type: ignore[attr-defined]
        db.commit()
    for bad, code in (
        ({**body, "target_start": W2.isoformat(), "target_end": W1.isoformat()}, 422),
        ({**body, "title": "   "}, 422),
        ({**body, "context_department_id": str(u())}, 404),
    ):
        assert _post(client, env, "emp_a", "/goals", bad).status_code == code


def test_c3_department_scoped_redaction_and_open_mode(
    env: _Env, client: TestClient, db: Session
) -> None:
    rb = _get(client, env, "emp_b1", "/goals")
    assert rb.status_code == 200
    g_b = next(x for x in rb.json() if x["id"] == str(env.gid))
    assert g_b["owner_user_id"] is None and g_b["owner_name"] is None
    assert (
        env.refs["owner"].name not in rb.text
        and str(env.refs["owner"].uid) not in rb.text
    )

    rg = _get(client, env, "emp_a", f"/goals/{env.gid}")
    assert rg.status_code == 200 and rg.json()["has_redacted_cross_department"]
    for k in ("emp_asub", "emp_b1", "emp_b2"):
        assert str(env.refs[k].eid) not in rg.text and env.refs[k].name not in rg.text
    cmts, rels = rg.json()["commitments"], rg.json()["relations"]
    assert len([c for c in cmts if c["employee_id"] == str(env.refs["emp_a"].eid)]) == 1
    red_c = [c for c in cmts if c["person_redacted"]]
    assert len(red_c) == 1 and red_c[0]["employee_id"] is None
    assert red_c[0]["allocation_percent"] is None
    w1_collab = [
        r
        for r in rels
        if r["relation_kind"] == "person_collaboration" and r["work_id"] == str(env.w1)
    ]
    assert len(w1_collab) == 1 and w1_collab[0]["person_redacted"]

    _set_mode(db, env.oid, enabled=True, vis="open")
    try:
        ro = _get(client, env, "emp_a", f"/goals/{env.gid}")
        assert ro.status_code == 200 and not ro.json()["has_redacted_cross_department"]
        assert env.refs["emp_b1"].name in ro.text and env.refs["emp_b2"].name in ro.text
    finally:
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")


def test_c5_c6_cross_tenant_and_disabled_gate(
    env: _Env, client: TestClient, db: Session
) -> None:
    hdr, g_in = (
        env.refs["foreign"].hdr,
        {"title": "X", "target_start": W1.isoformat(), "target_end": W1_E.isoformat()},
    )
    calls = (
        ("get", "/goals", None),
        ("post", "/goals", g_in),
        ("get", f"/goals/{env.gid}", None),
    )
    for bo in (env.oid, u()):
        for mth, pth, js in calls:
            kw: dict[str, Any] = {"headers": hdr, **({"json": js} if js else {})}
            assert (
                getattr(client, mth)(f"/api/v1/orgs/{bo}/collab{pth}", **kw).status_code
                == 404
            )

    fp = Principal(
        ActorKind.USER,
        env.foid,
        env.refs["foreign"].uid,
        env.refs["foreign"].eid,
        True,
        frozenset(),
    )
    gi = queries.GoalCreateInput(title="X", target_start=W1, target_end=W1_E)
    for call in (
        lambda: queries.list_goals(fp, db, org_id=env.oid),
        lambda: queries.get_goal_detail(fp, db, env.gid, org_id=env.oid),
        lambda: queries.create_goal(fp, db, gi, org_id=env.oid),
    ):
        with pytest.raises(CollabForbidden) as exc:
            call()
        assert exc.value.status_code == 403
    sys_p = Principal(ActorKind.SYSTEM_WORKER, env.oid, None, None, False, frozenset())
    with pytest.raises(CollabForbidden) as exc:
        queries.create_goal(sys_p, db, gi)
    assert exc.value.status_code == 403

    assert _get(client, env, "admin", f"/goals/{u()}").status_code == 404
    with pytest.raises(commit_gate.CollabNotFound):
        queries.get_goal_detail(fp, db, u())

    _set_mode(db, env.oid, enabled=False)
    try:
        for mth, pth, js in calls:
            kw = {"headers": env.refs["admin"].hdr, **({"json": js} if js else {})}
            assert getattr(client, mth)(f"{env.url}{pth}", **kw).status_code == 404
    finally:
        _set_mode(db, env.oid, enabled=True)
