"""Spec-First API & Postgres concurrency tests (C1-C6) for collab write & settings."""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Barrier
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.change_request.models import ProfileChangeRequest
from app.domains.collab import models as cm
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.main import app
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4
CS, CWk = cap.CapacitySetting, cap.CapacityWeek
CP, CC = cm.CollabPatch, cm.CollabCommitment
FB = "员工高质量完成跨部门协同交付与核心接口联调，按计划达成里程碑目标。"


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid, self.noid = u(), u(), u()
        self.da, self.db_ = u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.h: dict[str, dict[str, str]] = {}
        self.eid: dict[str, UUID] = {}
        self.uid: dict[str, UUID] = {}
        self.gm, self.gr, self.gr2 = u(), u(), u()
        self.w1, self.w2, self.wr, self.wr2 = u(), u(), u(), u()
        self.ca, self.cd = u(), u()


def _emp(db: Session, oid: UUID, did: UUID, nm: str, rg: Any) -> tuple[UUID, UUID, str]:
    uid, eid, ml = u(), u(), f"cw-{u().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    db.flush()
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if rg:
        r_r, r_d = rg
        db.add(
            om.RoleGrant(org_id=oid, membership_id=mem.id, role=r_r, department_id=r_d)
        )
    return uid, eid, create_access_token(uid, expires_delta=timedelta(minutes=30))


def _op(eid: UUID, wid: UUID, pct: int) -> dict[str, Any]:
    cm_d = {
        "commitment_id": str(u()),
        "person_id": str(eid),
        "work_id": str(wid),
        "allocation_percent": pct,
        "start_date": W2.isoformat(),
        "end_date": W2_E.isoformat(),
    }
    return {"op": "upsert_commitment", "commitment": cm_d}


def _q[T](db: Session, cls: type[T], **flt: Any) -> list[T]:
    m = cast(Any, cls)
    q = select(m)
    for k, v in flt.items():
        q = q.where(getattr(m, k) == v)
    return list(db.exec(q).all())


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, sl, nm in (
            (e.oid, "cw", "W"),
            (e.foid, "cwf", "F"),
            (e.noid, "cwn", "N"),
        ):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D = om.Department
        for did, nm in ((e.da, "A"), (e.db_, "B")):
            db.add(D(org_id=e.oid, id=did, name=nm))
        db.add(df := D(org_id=e.foid, name="ForeignDept"))
        db.add(dn := D(org_id=e.noid, name="UnconfDept"))
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs: tuple[tuple[str, UUID, UUID, str, Any], ...] = (
            ("admin", e.oid, e.da, "管理员", (A, None)),
            ("owner", e.oid, e.da, "目标主", (M, e.da)),
            ("mgr_b", e.oid, e.db_, "B经理", (M, e.db_)),
            ("emp_a", e.oid, e.da, "A员工", None),
            ("emp_b1", e.oid, e.db_, "B员工1", None),
            ("emp_b2", e.oid, e.db_, "B员工2", None),
            ("emp_b3", e.oid, e.db_, "B员工3", None),
            ("foreign", e.foid, df.id, "外租户", (A, None)),
            ("n_adm", e.noid, dn.id, "未配管理员", (A, None)),
        )
        for k, oid, did, nm, rg in specs:
            uid, eid, tok = _emp(db, oid, did, nm, rg)
            e.uid[k], e.eid[k], e.h[k] = uid, eid, {"Authorization": f"Bearer {tok}"}
        u0 = e.uid["admin"]
        db.add(CS(org_id=e.oid, enabled=True, updated_by_user_id=u0))
        db.add(CS(org_id=e.foid, enabled=True, updated_by_user_id=e.uid["foreign"]))

        def m(cls: type[Any], cols: str, *vals: Any) -> Any:
            row = cls(org_id=e.oid, **dict(zip(cols.split(), vals, strict=True)))
            db.add(row)
            return row

        sv = m(
            capm.CapabilitySchemaVersion, "version status", 1, capm.SchemaStatus.ACTIVE
        )
        db.flush()
        lv = [{"key": "routine", "label": "routine", "description": "routine"}]
        cd_c = "schema_version_id key name level_rubric"
        m(capm.CapabilityDefinition, cd_c, sv.id, "backend", "B", {"levels": lv})
        gc = "id title target_start target_end status owner_user_id"
        m(cm.CollabGoal, gc, e.gm, "G1", W1, W2_E, cm.GoalStatus.ACTIVE, e.uid["owner"])
        m(cm.CollabGoal, gc, e.gr, "G2", W1, W2_E, cm.GoalStatus.ACTIVE, e.uid["mgr_b"])
        m(
            cm.CollabGoal,
            gc,
            e.gr2,
            "G3",
            W1,
            W2_E,
            cm.GoalStatus.ACTIVE,
            e.uid["mgr_b"],
        )
        db.flush()
        wc = "id goal_id title window_start window_end allocation_percent"
        m(cm.CollabWork, wc, e.w1, e.gm, "W1", W1, W1_E, 30)
        m(cm.CollabWork, wc, e.w2, e.gm, "W2", W2, W2_E, 40)
        m(cm.CollabWork, wc, e.wr, e.gr, "WR", W2, W2_E, 40)
        m(cm.CollabWork, wc, e.wr2, e.gr2, "WR2", W2, W2_E, 40)
        db.flush()
        cwc = "employee_id week_start other_percent confirmed_by_user_id"
        for k in ("emp_b1", "emp_b2", "emp_b3"):
            for ws in (W1, W2):
                m(CWk, cwc, e.eid[k], ws, 20, u0)
        cc = "id goal_id work_id employee_id allocation_percent start_date end_date status closed_at"
        b1 = e.eid["emp_b1"]
        m(CC, cc, e.ca, e.gm, e.w1, b1, 10, W1, W1_E, cm.CommitmentStatus.ACTIVE, None)
        m(CC, cc, e.cd, e.gm, e.w1, b1, 10, W1, W1_E, cm.CommitmentStatus.DONE, NOW)
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid, e.noid)
            cleanup_new_users(db, ex_uids)
            db.commit()


def _mode(db: Session, oid: UUID, app_m: str = "manager_routed") -> None:
    r = _q(db, CS, org_id=oid)[0]
    r.visibility_mode = cap.VisibilityMode.DEPARTMENT_SCOPED
    r.approval_mode = cap.ApprovalMode(app_m)
    db.add(r)
    db.commit()


def _call(
    c: TestClient, env: _Env, r: str, m: str, p: str, js: Any = None
) -> httpx.Response:
    kw: dict[str, Any] = {"headers": env.h[r]} | (
        {"json": js} if js is not None else {}
    )
    return cast(httpx.Response, getattr(c, m)(f"{env.url}{p}", **kw))


def test_c1_c2_self_approval_and_rejection_isolation(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1 = env.eid["emp_b1"]

    def post(r: str, p: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, "post", p, js)

    _mode(db, env.oid, "direct_consent")
    try:
        assert (
            post(
                "owner", "/patches", {"goal_id": str(env.gm), "ops": [{"op": "bad"}]}
            ).status_code
            == 422
        )
        assert (
            post(
                "owner", "/patches", {"goal_id": str(u()), "ops": [_op(b1, env.w2, 20)]}
            ).status_code
            == 404
        )
        res = post(
            "owner",
            "/patches",
            {"goal_id": str(env.gm), "ops": [_op(b1, env.w2, 20)], "note": "C1C2"},
        )
        assert res.status_code == 201 and res.json()["status"] == "pending"
        pid = res.json()["id"]

        for dec in ("approved", "rejected"):
            assert (
                post("owner", f"/patches/{pid}/decide", {"decision": dec}).status_code
                == 403
            )
        assert (
            pr := db.get(CP, UUID(pid))
        ) is not None and pr.status == cm.PatchStatus.PENDING

        tbls = (em.Evidence, ProfileChangeRequest, ProfileVersion)
        before = tuple(len(_q(db, m, org_id=env.oid)) for m in tbls)
        sec = "个人健康及家庭原因不便加班"
        rj = post(
            "emp_b1", f"/patches/{pid}/decide", {"decision": "rejected", "reason": sec}
        )
        assert rj.status_code == 200 and rj.json()["status"] == "failed"
        a0 = rj.json()["approvals"][0]
        assert (
            a0["decision"] == "rejected"
            and a0["reason"] == sec
            and not a0["is_redacted"]
        )

        db.expire_all()
        assert tuple(len(_q(db, m, org_id=env.oid)) for m in tbls) == before
        for role in ("owner", "mgr_b", "admin"):
            rv = _call(client, env, role, "get", f"/patches/{pid}")
            assert (
                rv.status_code == 200
                and sec not in rv.text
                and "rejected" not in rv.text
            )
            jv = rv.json()
            assert jv["fail_reason"] == "not_reached"
            assert jv["approvals"][0]["decision"] == "not_reached"
            assert (
                jv["approvals"][0]["reason"] is None
                and jv["approvals"][0]["is_redacted"]
            )
    finally:
        _mode(db, env.oid)


def test_c3_concurrent_quota_race_and_commit_failure(
    env: _Env, client: TestClient, db: Session
) -> None:
    b2, b3, bar = env.eid["emp_b2"], env.eid["emp_b3"], Barrier(2)

    def _race(gid: UUID, wid: UUID) -> int:
        with TestClient(app) as c:
            bar.wait(timeout=10)
            p = {"goal_id": str(gid), "ops": [_op(b3, wid, 40)]}
            return _call(c, env, "mgr_b", "post", "/patches", p).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_race, env.gr2, env.wr2)
        f2 = pool.submit(_race, env.gr, env.wr)
        assert sorted((f1.result(timeout=15), f2.result(timeout=15))) == [201, 409]
    db.expire_all()
    cmts = _q(db, CC, org_id=env.oid, employee_id=b3)
    assert len(cmts) == 1 and cmts[0].allocation_percent == 40

    def post(r: str, p: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, "post", p, js)

    r1 = post(
        "owner", "/patches", {"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 40)]}
    )
    assert r1.status_code == 201 and (p_id := r1.json()["id"])
    assert (
        post(
            "owner", "/patches", {"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 20)]}
        ).status_code
        == 409
    )
    assert (
        post(
            "mgr_b", f"/patches/{p_id}/decide", {"decision": "approved", "reason": " "}
        ).status_code
        == 200
    )
    wk = _q(db, CWk, org_id=env.oid, employee_id=b2, week_start=W2)[0]
    wk.other_percent = 50
    db.add(wk)
    db.commit()
    try:
        assert (
            post(
                "emp_b2", f"/patches/{p_id}/decide", {"decision": "approved"}
            ).status_code
            == 409
        )
        db.expire_all()
        assert (
            pr := db.get(CP, UUID(p_id))
        ) is not None and pr.status == cm.PatchStatus.FAILED
    finally:
        wk.other_percent = 20
        db.add(wk)
        db.commit()


def test_c4_completion_feedback_guards_and_evidence(
    env: _Env, client: TestClient, db: Session
) -> None:
    js = {"text": FB, "capability_keys": ["backend"]}

    def fb(r: str, cid: UUID) -> int:
        return _call(
            client, env, r, "post", f"/commitments/{cid}/feedback", js
        ).status_code

    assert fb("mgr_b", env.ca) == 409
    assert fb("emp_b1", env.cd) == 403
    assert fb("owner", env.cd) == 403
    assert fb("mgr_b", env.cd) == 201
    db.expire_all()
    evs = _q(db, em.Evidence, org_id=env.oid, source_ref=str(env.cd))
    assert len(evs) == 1 and evs[0].source == em.ASSIGNMENT_FEEDBACK_SOURCE
    assert fb("mgr_b", env.cd) == 409


def test_c5_collab_settings_permissions_and_isolation(
    env: _Env, client: TestClient, db: Session
) -> None:
    nb, nh = f"/api/v1/orgs/{env.noid}/collab", env.h["n_adm"]
    rd = client.get(f"{nb}/settings", headers=nh)
    exp = {
        "enabled": False,
        "visibility_mode": "department_scoped",
        "approval_mode": "manager_routed",
    }
    assert rd.status_code == 200 and rd.json() == exp
    assert (
        client.post(
            f"{nb}/patches", headers=nh, json={"goal_id": str(u()), "ops": []}
        ).status_code
        == 404
    )
    assert (
        client.put(
            f"{nb}/settings",
            headers=nh,
            json={"visibility_mode": "open", "approval_mode": "manager_routed"},
        ).status_code
        == 200
    )

    upd = {"visibility_mode": "open", "approval_mode": "direct_consent"}
    for role in ("emp_a", "mgr_b"):
        assert _call(client, env, role, "put", "/settings", upd).status_code == 403
    cs = _q(db, CS, org_id=env.oid)[0]
    cs.requester_policy, cs.default_allocation_cap_percent = (
        cap.RequesterPolicy.MANAGERS,
        80,
    )
    db.add(cs)
    db.commit()
    try:
        rk = _call(client, env, "admin", "put", "/settings", upd)
        assert rk.status_code == 200 and rk.json() == {"enabled": True, **upd}
        db.expire_all()
        cs2 = _q(db, CS, org_id=env.oid)[0]
        assert cs2.enabled and cs2.requester_policy == cap.RequesterPolicy.MANAGERS
        assert cs2.default_allocation_cap_percent == 80
        assert (
            len(_q(db, AuditEvent, org_id=env.oid, action="collab.settings_updated"))
            == 1
        )
    finally:
        cs = _q(db, CS, org_id=env.oid)[0]
        cs.requester_policy, cs.default_allocation_cap_percent = (
            cap.RequesterPolicy.EVERYONE,
            70,
        )
        db.add(cs)
        db.commit()
        _mode(db, env.oid)


def test_c6_withdraw_releases_hold_and_blocks_non_proposer(
    env: _Env, client: TestClient, db: Session
) -> None:
    def post(r: str, p: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, "post", p, js)

    p_js = {"goal_id": str(env.gm), "ops": [_op(env.eid["emp_b2"], env.w2, 40)]}
    r1 = post("owner", "/patches", p_js)
    assert r1.status_code == 201 and (pid := r1.json()["id"])
    for role in ("emp_a", "mgr_b"):
        assert post(role, f"/patches/{pid}/withdraw").status_code == 403
    assert (
        pr := db.get(CP, UUID(pid))
    ) is not None and pr.status == cm.PatchStatus.PENDING

    wd = post("owner", f"/patches/{pid}/withdraw")
    assert wd.status_code == 200 and wd.json()["status"] == "withdrawn"
    assert wd.json()["hold_expires_at"] is None
    assert (
        len(
            _q(
                db,
                AuditEvent,
                org_id=env.oid,
                action="collab.patch_withdrawn",
                target_id=pid,
            )
        )
        == 1
    )
    assert post("owner", f"/patches/{pid}/withdraw").status_code == 409

    r2 = post("owner", "/patches", p_js)
    assert r2.status_code == 201
    assert post("admin", f"/patches/{r2.json()['id']}/withdraw").status_code == 200
    assert (
        post("foreign", "/patches", {"goal_id": str(env.gm), "ops": []}).status_code
        == 404
    )


def test_b1_authz_precedes_expiry_mutation_and_system_audit(
    env: _Env, client: TestClient, db: Session
) -> None:
    def post(r: str, p: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, "post", p, js)

    p_js = {"goal_id": str(env.gm), "ops": [_op(env.eid["emp_b2"], env.w2, 40)]}
    r1 = post("owner", "/patches", p_js)
    assert r1.status_code == 201 and (pid := r1.json()["id"])
    pr = db.get(CP, UUID(pid))
    assert pr is not None
    pr.hold_expires_at = datetime(2020, 1, 1, tzinfo=UTC)
    db.add(pr)
    db.commit()

    # Unauthorized callers on expired patch must get 403 without mutating state or audit.
    assert (
        post("owner", f"/patches/{pid}/decide", {"decision": "approved"}).status_code
        == 403
    )
    assert (
        post("emp_a", f"/patches/{pid}/decide", {"decision": "approved"}).status_code
        == 403
    )
    assert post("emp_a", f"/patches/{pid}/withdraw").status_code == 403
    db.expire_all()
    assert (
        pr2 := db.get(CP, UUID(pid))
    ) is not None and pr2.status == cm.PatchStatus.PENDING
    assert not _q(
        db, AuditEvent, org_id=env.oid, action="collab.patch_failed", target_id=pid
    )

    # Authorized caller triggers expiry -> 409 + persisted failed + SYSTEM_WORKER audit.
    assert (
        post("emp_b2", f"/patches/{pid}/decide", {"decision": "approved"}).status_code
        == 409
    )
    db.expire_all()
    assert (
        pr3 := db.get(CP, UUID(pid))
    ) is not None and pr3.status == cm.PatchStatus.FAILED
    assert pr3.fail_reason == "expired"
    evs = _q(
        db, AuditEvent, org_id=env.oid, action="collab.patch_failed", target_id=pid
    )
    assert (
        len(evs) == 1
        and evs[0].actor_type == ActorKind.SYSTEM_WORKER
        and evs[0].actor_id is None
    )
